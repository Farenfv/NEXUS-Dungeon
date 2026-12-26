"""Read-only NEXUS readiness diagnostics; never installs, starts or writes config.

Any cwd: <repo>/backend/venv/Scripts/python.exe -E <repo>/backend/scripts/doctor.py
Use --offline to skip even the bounded literal-loopback TCP availability probes.
No application modules are imported. No story, character or prompt tables are read.
Database inspection reads the SQLite header and allowlisted settings only. A
live WAL/journal makes config health indeterminate; no recovery/checkpoint opens
are attempted. A valid header is NOT a complete SQLite integrity check.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import re
import sqlite3
from importlib.metadata import version as installed_version, PackageNotFoundError
from socket import create_connection as probe_connection
from urllib.parse import urlsplit
import ipaddress


def dependency_health(root):
    requirements = root / "backend/requirements.txt"
    if not requirements.is_file():
        return {"status": "missing", "reason": "backend requirements file is missing"}
    packages = []
    try:
        for line in requirements.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[[A-Za-z0-9_,.-]+\])?==([^\s;]+)", line.strip())
            if not match:
                return {"status": "failed", "reason": "Unsupported requirement; no install attempted"}
            name, expected = match.groups()
            try:
                actual = installed_version(name)
            except PackageNotFoundError:
                actual = None
            packages.append({"name": name, "expected": expected, "installed": actual,
                             "status": "ok" if actual == expected else "missing" if actual is None else "mismatch"})
    except OSError:
        return {"status": "failed", "reason": "Requirements could not be read"}
    return {"status": "ok" if packages and all(p["status"] == "ok" for p in packages) else "failed", "packages": packages,
            "note": "Distribution metadata only; does not execute package imports or install anything"}


def built_ui_health(root):
    dist = root / "frontend/dist"
    index = dist / "index.html"
    try:
        if not index.is_file():
            return {"status": "missing", "reason": "frontend/dist/index.html missing; no build attempted"}
        content = index.read_text(encoding="utf-8")
        assets = re.findall(r'(?:src|href)=[\"\'](/assets/[^\"\']+)[\"\']', content)
        valid = bool(assets) and all((dist / asset.lstrip("/")).is_file() and
                                     (dist / asset.lstrip("/")).resolve().is_relative_to(dist.resolve()) for asset in assets)
        return {"status": "ok" if valid else "failed", "asset_references": len(assets),
                "note": "Existence only, not browser execution or source/build freshness"}
    except (OSError, UnicodeError):
        return {"status": "failed", "reason": "Built UI could not be read"}


def _valid_setting(key, value):
    if key == "default_model":
        return isinstance(value, str) and bool(value.strip()) and len(value) <= 512
    if key == "comfy_url":
        try:
            parsed = urlsplit(value)
            host = parsed.hostname
            return (parsed.scheme == "http" and (host == "localhost" or ipaddress.ip_address(host).is_loopback)
                    and parsed.username is None and parsed.password is None and parsed.path in ("", "/")
                    and not parsed.query and not parsed.fragment and bool(parsed.port or 8188))
        except (ValueError, TypeError, AttributeError):
            return False
    if key == "image_steps":
        return isinstance(value, int) and not isinstance(value, bool) and 4 <= value <= 60
    return isinstance(value, bool)


def database_health(path):
    """No DB creation, WAL replay, private row reads, writes, backups or migrations."""
    path = Path(path)
    config = {"status": "not_checked", "settings": {}}
    try:
        if not path.is_file():
            return {"status": "missing", "header_valid": False}, config
        with path.open("rb") as stream:
            header = stream.read(100)
        if len(header) != 100 or header[:16] != b"SQLite format 3\0":
            return {"status": "failed", "header_valid": False, "reason": "Invalid SQLite header"}, config
        page_size = int.from_bytes(header[16:18], "big")
        page_size = 65536 if page_size == 1 else page_size
        valid = page_size in {512, 1024, 2048, 4096, 8192, 16384, 32768, 65536} and header[18] in (1, 2) and header[19] in (1, 2)
        db = {"status": "ok" if valid else "failed", "header_valid": valid,
              "schema_version": int.from_bytes(header[60:64], "big"), "page_size": page_size,
              "note": "Header validation only; not a full integrity check or migration compatibility guarantee"}
        if not valid:
            return db, config
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
            config.update(status="indeterminate", reason="WAL/journal exists; config may be live or newer than main DB; not opened")
            return db, config
        # immutable mode prevents read-side creation of -shm/-wal or recovery.
        # This intentionally does not present live WAL state as current config.
        uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        from contextlib import closing
        with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as connection:
            connection.execute("PRAGMA query_only=ON")
            # Bound work even for a malformed but valid-header fixture.
            import time
            stop = time.monotonic() + .5
            connection.set_progress_handler(lambda: int(time.monotonic() >= stop), 500)
            table = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone()
            if not table:
                config.update(status="missing", reason="app_settings table absent; no migration attempted")
                return db, config
            keys = ("default_model", "comfy_url", "image_steps", "backups_enabled", "discover_online", "discover_adult_listings")
            for key in keys:
                row = connection.execute("SELECT substr(value,1,4097) FROM app_settings WHERE key=? LIMIT 1", (key,)).fetchone()
                if row is None:
                    config["settings"][key] = "not_configured" if key == "default_model" else "default"
                    continue
                try:
                    value = json.loads(row[0]) if len(row[0]) <= 4096 else None
                except (ValueError, TypeError):
                    value = None
                config["settings"][key] = "valid" if _valid_setting(key, value) else "invalid"
        config["status"] = "ok" if all(v in ("valid", "default") for v in config["settings"].values()) else "failed"
        config["note"] = "Allowlisted setting validity only; values and private prompt fields are never printed"
        return db, config
    except (OSError, sqlite3.Error):
        return {"status": "failed", "reason": "Database could not be inspected read-only"}, config


def loopback_health(offline):
    if offline:
        return {"status": "not_checked", "reason": "offline mode"}
    services = {}
    for name, port in (("ollama", 11434), ("backend", 8420), ("comfyui", 8188)):
        try:
            with probe_connection(("127.0.0.1", port), timeout=.3):
                services[name] = "listening"
        except OSError:
            services[name] = "unavailable"
    return {"status": "ok" if services["ollama"] == services["backend"] == "listening" else "failed",
            "services": services, "note": "TCP availability only; not provider/model, HTTP or GPU health. ComfyUI is optional for narration."}


def diagnose(root, *, offline=False, database=None):
    root = Path(root)
    expected = root / "backend/venv/Scripts/python.exe"
    db, config = database_health(database or root / "backend/data/nexus.db")
    checks = {
        "venv": {"status": "ok" if expected.is_file() and Path(sys.executable).resolve() == expected.resolve()
                 and sys.version_info[:2] == (3, 12) and sys.flags.ignore_environment else "failed",
                 "python_version": sys.version.split()[0], "expected_python": "3.12", "environment_ignored": bool(sys.flags.ignore_environment)},
        "dependencies": dependency_health(root), "built_ui": built_ui_health(root),
        "database": db, "config": config, "loopback": loopback_health(offline),
    }
    return {"read_only": True, "ready": all(c["status"] == "ok" for c in checks.values()), "checks": checks}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--database", type=Path, help="Explicit copied/test SQLite DB for allowlisted config health; never app initialization")
    args = parser.parse_args(argv)
    report = diagnose(args.root, offline=args.offline, database=args.database)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
