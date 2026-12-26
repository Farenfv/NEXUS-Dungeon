"""Character-specific recall at the actual inference boundary."""
from app.adapters.base import ChatEvent
from tests.test_story import new_adv, sse, story


def _turn(client, aid, fake, question, reply):
    fake.reply_text = reply
    sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "say", "content": question}))
    return story(client, aid)["head_id"]


def test_ask_retrieves_first_dialogue_with_named_character_on_selected_branch(client, fake, monkeypatch):
    aid = new_adv(client, opening="Ria waits by the garden gate.")
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    for name in ("Ria", "Captain Martinez"):
        assert client.post(f"/api/adventures/{aid}/characters", json={"name": name}).is_success
    _turn(client, aid, fake, "Where am I?", "Ria tells you to cross to the quay. Captain Martinez waits there alone.")
    wrong = _turn(client, aid, fake, "Did you lose the red bell?", "Martinez shakes her head. That never happened.")
    assert client.post(f"/api/adventures/{aid}/undo").is_success
    right = _turn(client, aid, fake, "Is the silver ferry still sailing?", "Martinez checks the tide and nods.")
    final = []

    async def capture(messages, model, **kwargs):
        final.append(messages[-1]["content"])
        yield ChatEvent(text="The ferry question.")
        yield ChatEvent(done=True, finish_reason="stop")

    monkeypatch.setattr(fake, "chat_events", capture)
    for head, expected, excluded in ((right, "Is the silver ferry still sailing?", "Did you lose the red bell?"),
                                      (wrong, "Did you lose the red bell?", "Is the silver ferry still sailing?")):
        sse(client.post(f"/api/adventures/{aid}/ask", json={"head_id": head,
            "question": "What was the first question I asked Martinez, word for word?"}))
        assert "Character-specific dialogue evidence" in final[-1]
        assert expected in final[-1] and excluded not in final[-1]
        assert "Where am I?" not in final[-1]  # earlier adventure-wide question to Ria
    assert story(client, aid)["head_id"] == right


def test_last_visit_retains_source_not_latest_mention(client, fake, monkeypatch):
    aid = new_adv(client, opening="You arrive at the Tidehouse at dawn and find the brass key under its mat.")
    root = f"/api/adventures/{aid}"
    client.patch(root, json={"track_state": False, "auto_summarize": False, "context_tokens": 4096})
    _turn(client, aid, fake, "I'll head to the observatory.", "You leave the Tidehouse and travel inland.")
    for i in range(12):
        _turn(client, aid, fake, f"Another check, number {i}.", "A long telescope survey. " * 85)
    _turn(client, aid, fake, "Have you heard of the Tidehouse?", "From the observatory, your companion mentions the Tidehouse and its blue shutters.")
    seen = []

    async def capture(messages, model, **kw):
        seen.append(messages[-1]["content"])
        yield ChatEvent(text="At dawn.")
        yield ChatEvent(done=True, finish_reason="stop")

    monkeypatch.setattr(fake, "chat_events", capture)
    sse(client.post(root + "/ask", json={"question": "When did I last visit the Tidehouse?"}))
    witness = "Most recent explicit arrival at the Tidehouse"
    assert witness in seen[0]
    assert "brass key under its mat" in seen[0].split(witness, 1)[1]


def test_observation_persists_without_turn_and_user_canon_wins(client, fake, monkeypatch):
    import json
    aid = new_adv(client, opening="An uncut cake sits on the table.")
    before = story(client, aid)
    head = before["head_id"]
    seen = []

    async def capture(messages, model, **kw):
        seen.append(messages[-1]["content"])
        yield ChatEvent(text='Pink frosting with a cherry.\nOBSERVATION: {"subject":"cake","trait":"frosting","scope":"scene","detail":"The cake has pink frosting with a cherry."}')
        yield ChatEvent(done=True, finish_reason="stop")

    monkeypatch.setattr(fake, "chat_events", capture)
    path = f"/api/adventures/{aid}"
    result = sse(client.post(path + "/ask", json={"question": "What color is the frosting?"}))[-1]
    assert result["answer"] == "Pink frosting with a cherry." and result["observation_saved"] is True
    assert "OBSERVATION:" in seen[-1]
    assert story(client, aid) == before
    assert len(client.get(path + "/export?format=json").json()["messages"][0]["observations"]) == 1
    assert sse(client.post(path + "/ask", json={"question": "What color is the frosting?"}))[-1]["observation_saved"] is True
    assert len(client.get(path + "/export?format=json").json()["messages"][0]["observations"]) == 1
    # A historical question may not save a detail even if the model emits a marker.
    assert "observation_saved" not in sse(client.post(path + "/ask", json={"question": "What color was the cake yesterday?"}))[-1]
    assert "OBSERVATION:" not in seen[-1]
    prompt = client.get(path + "/memory").json()["prompt"][-1]["content"]
    assert "The cake has pink frosting with a cherry." in prompt
    assert client.post(path + "/canon", json={"head_id": head, "passage_id": head, "text": "The frosting is yellow."}).is_success
    prompt = client.get(path + "/memory").json()["prompt"][-1]["content"]
    assert "Player corrections and explicit story changes override" in prompt
    assert "The frosting is yellow." in prompt
    # Branch IDs change in a native export/import, but provenance still matches.
    bundle = client.get(path + "/export?format=json").json()
    imported = client.post("/api/adventures/import", files={"file": ("cake.json", json.dumps(bundle), "application/json")})
    assert imported.is_success, imported.text
    assert "pink frosting with a cherry" in client.get(f"/api/adventures/{imported.json()['id']}/memory").text
    assert client.patch(path + f"/messages/{head}", json={"content": "A loaf of bread sits on the table."}).is_success
    assert "pink frosting with a cherry" not in client.get(path + "/memory").text


def test_v7_upgrade_preserves_passages_and_backs_up_before_adding_observations(client):
    import sqlite3
    from contextlib import closing

    from app import backups, db
    from sqlalchemy import text

    aid = new_adv(client, opening="Preserve this branch.")
    before = story(client, aid)

    async def upgrade():
        async with db.engine.begin() as conn:
            await conn.execute(text("ALTER TABLE messages DROP COLUMN observations"))
            for table, columns in (
                ("adventures", ("experience", "experience_base_mode", "recommended_experience")),
                ("scenarios", ("experience", "experience_base_mode")),
            ):
                for column in columns:
                    await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
            await conn.execute(text("PRAGMA user_version = 7"))
        result = await db.init_db()
        async with db.engine.connect() as conn:
            observed = await conn.scalar(text("SELECT observations FROM messages WHERE id = :id"), {"id": before["head_id"]})
        return result, observed

    result, observed = client.portal.call(upgrade)
    assert result["from"] == 7 and result["to"] == db.SCHEMA_VERSION and result["backup"]
    uri = (backups.BACKUP_DIR / result["backup"]).as_uri()
    with closing(sqlite3.connect(uri + '?mode=ro', uri=True)) as old:
        assert old.execute('PRAGMA user_version').fetchone() == (7,)
        assert old.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert 'observations' not in {row[1] for row in old.execute('PRAGMA table_info(messages)')}
        assert 'experience' not in {row[1] for row in old.execute('PRAGMA table_info(adventures)')}
        assert old.execute('SELECT content FROM messages WHERE id = ?', (before['head_id'],)).fetchone() == ('Preserve this branch.',)
    assert observed == '[]'
    assert story(client, aid) == before


def test_ask_cannot_save_after_head_changes_during_inference(client, fake, monkeypatch):
    from app.db import SessionLocal
    from app.models import Adventure
    aid = new_adv(client, opening="The cake sits on a table.")

    async def change_head(messages, model, **kw):
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.head_id = None
            await session.commit()
        yield ChatEvent(text='Green frosting.\nOBSERVATION: {"subject":"cake","trait":"frosting","scope":"scene","detail":"The cake has green frosting."}')
        yield ChatEvent(done=True, finish_reason="stop")

    monkeypatch.setattr(fake, "chat_events", change_head)
    answer = sse(client.post(f"/api/adventures/{aid}/ask", json={"question": "What color is the cake?"}))[-1]
    assert answer["answer"] == "Green frosting." and answer["observation_saved"] is False
