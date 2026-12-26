import sqlite3

from sqlalchemy import create_engine, text

from app import backups, db
from app.db import SCHEMA_VERSION, Base


def _legacy_db(path):
    """A Phase 1 database: flat message list, no tree, no later columns."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE adventures (id VARCHAR PRIMARY KEY, title VARCHAR, mode VARCHAR, model_name VARCHAR,
                                 system_prompt TEXT, created_at DATETIME, updated_at DATETIME);
        CREATE TABLE messages (id VARCHAR PRIMARY KEY, adventure_id VARCHAR REFERENCES adventures(id) ON DELETE CASCADE,
                               role VARCHAR, action_type VARCHAR, content TEXT, seq INTEGER, created_at DATETIME);
        INSERT INTO adventures VALUES ('adv1', 'Old Tale', 'adventure', '', '', '2026-11-06 10:00:00', '2026-11-06 10:00:00');
        INSERT INTO messages VALUES ('m1', 'adv1', 'user', 'do', 'open the door', 0, '2026-11-06 10:00:01');
        INSERT INTO messages VALUES ('m2', 'adv1', 'ai', 'continue', 'It creaks open onto a lighthouse.', 1, '2026-11-06 10:00:02');
    """)
    conn.commit()
    conn.close()


def test_migrations_upgrade_legacy_db(tmp_path):
    path = tmp_path / "legacy.db"
    _legacy_db(path)
    eng = create_engine(f"sqlite:///{path}")
    with eng.begin() as conn:
        Base.metadata.create_all(conn)
        db._upgrade_sync(conn, 0)
    with eng.connect() as conn:
        assert conn.execute(text("PRAGMA user_version")).scalar() == SCHEMA_VERSION
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(characters)"))}
        assert {"first_message", "example_dialogue", "card_extra", "portrait_id"} <= cols
        assert conn.execute(text("SELECT parent_id FROM messages WHERE id='m2'")).scalar() == "m1"
        assert conn.execute(text("SELECT head_id FROM adventures WHERE id='adv1'")).scalar() == "m2"
        hits = conn.execute(text("SELECT message_id FROM messages_fts WHERE messages_fts MATCH 'lighthouse'")).all()
        assert [h[0] for h in hits] == ["m2"]
    # Running the upgrade again is harmless.
    with eng.begin() as conn:
        db._upgrade_sync(conn, 0)
    eng.dispose()


def test_manual_backup_list_verify_delete(client):
    client.post("/api/adventures", json={"title": "Backup me"})
    r = client.post("/api/backups")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["kind"] == "manual" and b["ok"] is True and b["adventures"] >= 1
    assert b["schema_version"] == SCHEMA_VERSION
    listing = client.get("/api/backups").json()
    assert listing["schema_version"] == SCHEMA_VERSION
    assert b["name"] in [x["name"] for x in listing["backups"]]
    v = client.post(f"/api/backups/{b['name']}/verify").json()
    assert v["ok"] is True
    assert client.delete(f"/api/backups/{b['name']}").status_code == 200
    assert client.post(f"/api/backups/{b['name']}/verify").status_code == 404


def test_backup_names_are_validated(client):
    for bad in ("..%2Fnexus.db", "nexus.db", "nexus-20200101-000000-manual.db.exe", "x"):
        r = client.post(f"/api/backups/{bad}/restore")
        assert r.status_code in (400, 404), bad


def test_restore_roundtrip_and_safety_copy(client):
    keep = client.post("/api/adventures", json={"title": "Before backup"}).json()
    b = client.post("/api/backups").json()
    gone = client.post("/api/adventures", json={"title": "After backup"}).json()

    r = client.post(f"/api/backups/{b['name']}/restore")
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["safety_backup"].endswith("-pre-restore.db")
    ids = {a["id"] for a in client.get("/api/adventures").json()}
    assert keep["id"] in ids and gone["id"] not in ids

    # The pre-restore copy holds the state we just replaced: restore it back.
    client.post(f"/api/backups/{res['safety_backup']}/restore")
    ids = {a["id"] for a in client.get("/api/adventures").json()}
    assert gone["id"] in ids


def test_restore_refuses_corrupt_and_migrates_old(client):
    backups.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    corrupt = backups.BACKUP_DIR / "nexus-20200101-000000-manual.db"
    corrupt.write_bytes(b"SQLite format 3\x00" + b"\x00" * 200)
    r = client.post(f"/api/backups/{corrupt.name}/restore")
    assert r.status_code == 400
    corrupt.unlink()

    legacy = backups.BACKUP_DIR / "nexus-20200102-000000-manual.db"
    _legacy_db(legacy)
    r = client.post(f"/api/backups/{legacy.name}/restore")
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["migrated"]["from"] == 0 and res["migrated"]["to"] == SCHEMA_VERSION
    assert res["migrated"]["backup"].endswith("-pre-migration.db")
    story = client.get("/api/adventures/adv1/story").json()
    assert [n["content"] for n in story["path"]] == ["open the door", "It creaks open onto a lighthouse."]
    # Put the test database back the way it was.
    client.post(f"/api/backups/{res['safety_backup']}/restore")
    legacy.unlink()


def test_prune_keeps_manual(client):
    for b in backups.list_backups_sync():
        (backups.BACKUP_DIR / b.name).unlink()
    for _ in range(4):
        backups.create_backup_sync("auto")
    manual = backups.create_backup_sync("manual")
    removed = backups.prune_sync(keep_auto=2)
    left = backups.list_backups_sync()
    assert len(removed) == 2
    assert sum(b.kind == "auto" for b in left) == 2
    assert manual["name"] in [b.name for b in left]


def test_backup_settings_validated(client):
    r = client.put("/api/settings", json={"backup_keep": 0})
    assert r.status_code == 422
    r = client.put("/api/settings", json={"backup_keep": 5, "backup_interval_hours": 2})
    assert r.json()["backup_keep"] == 5 and r.json()["backup_interval_hours"] == 2
