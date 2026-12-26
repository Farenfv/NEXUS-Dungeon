"""Read-only diagnostics tests: synthetic files only, no running services."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "backend/scripts/doctor.py"


def test_actual_doctor_offline_never_imports_app_or_uses_sockets(tmp_path):
    bootstrap = '''
import runpy, socket, sys
class NoApp:
    def find_spec(self, fullname, *args):
        if fullname == 'app' or fullname.startswith('app.'):
            raise AssertionError('doctor imported application')
sys.meta_path.insert(0, NoApp())
def denied(*a, **k):
    raise AssertionError('offline doctor used networking')
socket.socket = socket.create_connection = socket.getaddrinfo = denied
sys.argv = [sys.argv[1], '--offline', '--root', sys.argv[2]]
runpy.run_path(sys.argv[0], run_name='__main__')
'''
    result = subprocess.run([sys.executable, "-E", "-c", bootstrap, str(SCRIPT), str(tmp_path)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, result.stderr  # absent prerequisites are not success
    report = json.loads(result.stdout)
    assert report["read_only"] is True
    assert report["checks"]["database"]["status"] == "missing"
    assert report["checks"]["loopback"]["status"] == "not_checked"
    assert list(tmp_path.iterdir()) == []


def doctor():
    spec = importlib.util.spec_from_file_location("nexus_doctor_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_doctor_reads_header_and_allowlisted_config_without_side_effects(tmp_path, monkeypatch):
    doc = doctor()
    db = tmp_path / "backend/data/nexus.db"
    db.parent.mkdir(parents=True)
    secret = "PRIVATE-STORY-AND-PROMPT-MUST-NOT-BE-READ-OR-PRINTED"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value JSON)")
        connection.execute("CREATE TABLE stories (private_prompt TEXT)")
        connection.execute("INSERT INTO stories VALUES (?)", (secret,))
        connection.executemany("INSERT INTO app_settings VALUES (?, ?)", [
            ("default_model", json.dumps("installed-model")),
            ("comfy_url", json.dumps("http://127.0.0.1:8188")),
            ("image_steps", "25"), ("system_prompt", json.dumps(secret)), ("discover_adult_listings", "true"),
        ])
        connection.execute("PRAGMA user_version=7")
    binary = tmp_path / "backend/venv/Scripts/python.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"test-venv-sentinel")
    monkeypatch.setattr(doc.sys, "executable", str(binary))
    monkeypatch.setattr(doc, "installed_version", lambda name: "1.0")
    (tmp_path / "backend/requirements.txt").write_text("httpx==1.0\nfastapi==1.0\n")
    assets = tmp_path / "frontend/dist/assets"
    assets.mkdir(parents=True)
    (assets / "index.js").write_text("// built UI")
    (assets.parent / "index.html").write_text('<script src="/assets/index.js"></script>')
    before = {p.relative_to(tmp_path): (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob("*") if p.is_file()}
    calls = []

    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    def connect(address, timeout):
        calls.append((address, timeout))
        assert address[0] == "127.0.0.1" and timeout <= .5
        return Connection()

    monkeypatch.setattr(doc, "probe_connection", connect)
    report = doc.diagnose(tmp_path)
    assert report["ready"] is True
    assert report["checks"]["database"]["header_valid"] is True
    assert report["checks"]["database"]["schema_version"] == 7
    assert report["checks"]["config"]["settings"]["default_model"] == "valid"
    assert report["checks"]["config"]["settings"]["discover_adult_listings"] == "valid"
    assert report["checks"]["dependencies"]["status"] == "ok"
    assert report["checks"]["built_ui"]["status"] == "ok"
    assert {a[0][1] for a in calls} == {11434, 8420, 8188}
    assert secret not in json.dumps(report)
    assert "installed-model" not in json.dumps(report)
    after = {p.relative_to(tmp_path): (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after


def test_config_connection_is_closed_and_never_selects_private_fields(tmp_path, monkeypatch):
    doc = doctor()
    db = tmp_path / "fixture.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value JSON)")
        connection.execute("INSERT INTO app_settings VALUES ('default_model', '\"installed\"')")
    real_connect = sqlite3.connect
    closed = []
    statements = []

    class ReadConnection(sqlite3.Connection):
        def close(self):
            closed.append(True)
            return super().close()

    def connect(database_uri, **kwargs):
        assert "mode=ro&immutable=1" in database_uri
        c = real_connect(database_uri, factory=ReadConnection, **kwargs)
        c.set_trace_callback(statements.append)
        return c

    monkeypatch.setattr(doc.sqlite3, "connect", connect)
    db_health, config = doc.database_health(db)
    assert config["status"] == "ok"
    assert closed == [True]
    assert all("system_prompt" not in sql and "stories" not in sql for sql in statements)
    assert not Path(str(db) + "-wal").exists()
    assert not Path(str(db) + "-shm").exists()


def test_live_journal_or_bad_header_is_not_opened_or_repaired(tmp_path, monkeypatch):
    doc = doctor()
    db = tmp_path / "fixture.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value JSON)")
    wal = Path(str(db) + "-wal")
    wal.write_bytes(b"live-wal-sentinel")

    def denied(*a, **kw):
        raise AssertionError("DB should not be opened")

    monkeypatch.setattr(doc.sqlite3, "connect", denied)
    health, config = doc.database_health(db)
    assert health["status"] == "ok"
    assert config["status"] == "indeterminate"
    assert wal.read_bytes() == b"live-wal-sentinel"
    db.write_bytes(b"not a SQLite database")
    health, config = doc.database_health(db)
    assert health["status"] == "failed"
    assert config["status"] == "not_checked"


def test_missing_dependencies_broken_ui_and_unavailable_services_are_failures(tmp_path, monkeypatch):
    doc = doctor()
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend/requirements.txt").write_text("httpx==0.28.1\n")

    def missing(name):
        raise doc.PackageNotFoundError(name)

    def unavailable(address, timeout):
        assert address[0] == "127.0.0.1"
        raise ConnectionRefusedError("synthetic service unavailable")

    monkeypatch.setattr(doc, "installed_version", missing)
    monkeypatch.setattr(doc, "probe_connection", unavailable)
    report = doc.diagnose(tmp_path)
    assert report["ready"] is False
    assert report["checks"]["dependencies"]["packages"][0]["status"] == "missing"
    assert report["checks"]["built_ui"]["status"] == "missing"
    assert report["checks"]["loopback"]["status"] == "failed"
    assert set(report["checks"]["loopback"]["services"].values()) == {"unavailable"}
    dist = tmp_path / "frontend/dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text('<script src="/assets/missing.js"></script>')
    assert doc.built_ui_health(tmp_path)["status"] == "failed"


def test_invalid_configuration_reports_types_only_without_values(tmp_path):
    doc = doctor()
    db = tmp_path / "fixture.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value JSON)")
        connection.executemany("INSERT INTO app_settings VALUES (?, ?)", [
            ("default_model", "null"), ("image_steps", "true"),
            ("comfy_url", json.dumps("http://192.168.50.123:8188/private")),
            ("backups_enabled", json.dumps("yes")),
        ])
    header, config = doc.database_health(db)
    assert header["status"] == "ok"
    assert config["status"] == "failed"
    assert config["settings"]["image_steps"] == "invalid"
    assert config["settings"]["comfy_url"] == "invalid"
    assert "192.168.50.123" not in json.dumps(config)
