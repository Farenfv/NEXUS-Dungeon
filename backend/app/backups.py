"""Local database backups: automatic, manual and safety snapshots, with
integrity checks and restore.

Backups are full copies of the SQLite database made with SQLite's online
backup API, which gives a consistent snapshot even while the app is writing
(WAL mode). They live in `<data>/backups/` as

    nexus-YYYYMMDD-HHMMSS-<kind>.db

kinds:
  auto            periodic; the oldest are pruned beyond `backup_keep`
  manual          "Back up now"; never pruned automatically
  pre-migration   taken before a schema upgrade; newest 5 kept
  pre-restore     the live database just before a restore; newest 5 kept

Image files are not inside the database. A restored database may reference
images deleted since the backup; those show as missing, nothing else breaks.
Per-adventure exports (.nexus.zip) include their images.
"""

import asyncio
import logging
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .db import DB_PATH, SCHEMA_VERSION, STORE_DIR

log = logging.getLogger("nexus.backups")

BACKUP_DIR = STORE_DIR / "backups"
KINDS = ("auto", "manual", "pre-migration", "pre-restore")
SAFETY_KEEP = 5
_NAME_RE = re.compile(r"^nexus-(\d{8})-(\d{6})(?:-(\d+))?-(auto|manual|pre-migration|pre-restore)\.db$")
REQUIRED_TABLES = {"adventures", "messages"}

_lock = asyncio.Lock()  # one backup/restore at a time


class BackupInfo(BaseModel):
    name: str
    kind: str
    created_at: str
    size_bytes: int
    schema_version: int | None = None
    adventures: int | None = None
    messages: int | None = None
    ok: bool | None = None  # None = not checked
    error: str = ""


# ---------------------------------------------------------------- helpers


def _path_for(name: str) -> Path:
    """Resolve a backup name to a path, refusing anything that isn't one of ours."""
    if not _NAME_RE.match(name):
        raise HTTPException(400, "Invalid backup name")
    p = (BACKUP_DIR / name).resolve()
    if p.parent != BACKUP_DIR.resolve():
        raise HTTPException(400, "Invalid backup name")
    return p


def _new_name(kind: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"nexus-{stamp}-{kind}.db"
    n = 1
    while (BACKUP_DIR / name).exists():
        n += 1
        name = f"nexus-{stamp}-{n}-{kind}.db"
    return name


def inspect_db(path: Path, full: bool = False) -> dict:
    """Open a database read-only and report version, counts and integrity.
    `full` runs integrity_check (reads every page); otherwise quick_check."""
    info: dict = {"ok": False, "error": "", "schema_version": None, "adventures": None, "messages": None}
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error as exc:
        info["error"] = f"Can't open: {exc}"
        return info
    try:
        check = conn.execute("PRAGMA integrity_check" if full else "PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            info["error"] = f"Integrity check failed: {check}"
            return info
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = REQUIRED_TABLES - tables
        if missing:
            info["error"] = f"Not a NEXUS Dungeon database (missing {', '.join(sorted(missing))})"
            return info
        info["schema_version"] = conn.execute("PRAGMA user_version").fetchone()[0]
        info["adventures"] = conn.execute("SELECT COUNT(*) FROM adventures").fetchone()[0]
        info["messages"] = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        if info["schema_version"] > SCHEMA_VERSION:
            info["error"] = f"Made by a newer version of NEXUS (schema v{info['schema_version']})"
            return info
        info["ok"] = True
    except sqlite3.DatabaseError as exc:
        info["error"] = f"Not a valid database: {exc}"
    finally:
        conn.close()
    return info


def _info(path: Path, check: bool = False) -> BackupInfo:
    m = _NAME_RE.match(path.name)
    assert m
    created = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").isoformat()
    bi = BackupInfo(name=path.name, kind=m.group(4), created_at=created, size_bytes=path.stat().st_size)
    if check:
        d = inspect_db(path)
        bi.ok, bi.error = d["ok"], d["error"]
        bi.schema_version, bi.adventures, bi.messages = d["schema_version"], d["adventures"], d["messages"]
    return bi


def list_backups_sync(check: bool = False) -> list[BackupInfo]:
    if not BACKUP_DIR.exists():
        return []
    items = [_info(p, check) for p in BACKUP_DIR.iterdir() if p.is_file() and _NAME_RE.match(p.name)]
    return sorted(items, key=lambda b: b.name, reverse=True)


def create_backup_sync(kind: str = "manual") -> dict:
    """Copy the live database to a new backup file and verify the copy."""
    if kind not in KINDS:
        raise ValueError(kind)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    name = _new_name(kind)
    dst_path = BACKUP_DIR / name
    tmp_path = dst_path.with_suffix(".partial")
    src = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        dst = sqlite3.connect(str(tmp_path))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # self-contained single file
        finally:
            dst.close()
    finally:
        src.close()
    check = inspect_db(tmp_path, full=True)
    if not check["ok"]:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"Backup verification failed: {check['error']}")
    tmp_path.replace(dst_path)
    log.info("backup created: %s", name)
    return {"name": name, **check}


def prune_sync(keep_auto: int) -> list[str]:
    """Delete the oldest automatic backups beyond `keep_auto`, and the oldest
    safety snapshots beyond SAFETY_KEEP. Manual backups are never pruned."""
    removed = []
    by_kind: dict[str, list[BackupInfo]] = {k: [] for k in KINDS}
    for b in list_backups_sync():
        by_kind[b.kind].append(b)  # newest first
    limits = {"auto": max(1, keep_auto), "pre-migration": SAFETY_KEEP, "pre-restore": SAFETY_KEEP}
    for kind, limit in limits.items():
        for b in by_kind[kind][limit:]:
            (BACKUP_DIR / b.name).unlink(missing_ok=True)
            removed.append(b.name)
    return removed


def _db_mtime() -> float:
    times = [p.stat().st_mtime for p in (DB_PATH, DB_PATH.with_name(DB_PATH.name + "-wal")) if p.exists()]
    return max(times) if times else 0.0


def _db_has_data() -> bool:
    if not DB_PATH.exists():
        return False
    try:
        conn = sqlite3.connect(str(DB_PATH), timeout=10)
        try:
            return bool(conn.execute("SELECT 1 FROM adventures LIMIT 1").fetchone())
        finally:
            conn.close()
    except sqlite3.Error:
        return False


# ---------------------------------------------------------------- async API


async def create_backup(kind: str = "manual") -> dict:
    async with _lock:
        result = await asyncio.to_thread(create_backup_sync, kind)
        from .settings import get_setting

        keep = int(await get_setting("backup_keep", 10))
        await asyncio.to_thread(prune_sync, keep)
        return result


async def restore_backup(name: str) -> dict:
    """Replace the live database with a backup. The current database is saved
    as a pre-restore backup first, and the restored copy is migrated forward
    if it's from an older schema."""
    from . import generation, images, memory
    from .db import engine, init_db

    path = _path_for(name)
    if not path.exists():
        raise HTTPException(404, "Backup not found")
    if generation.busy_any():
        raise HTTPException(409, "A story reply is being generated — stop it first.")
    if images.is_rendering():
        raise HTTPException(409, "An image is being generated — wait for it to finish.")

    async with _lock:
        check = await asyncio.to_thread(inspect_db, path, True)
        if not check["ok"]:
            raise HTTPException(400, f"That backup can't be restored: {check['error']}")
        await memory.wait_idle()
        safety = await asyncio.to_thread(create_backup_sync, "pre-restore")
        await engine.dispose()

        def _copy_into_live() -> None:
            src = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
            dst = sqlite3.connect(str(DB_PATH), timeout=30)
            try:
                src.backup(dst)
            finally:
                src.close()
                dst.close()

        await asyncio.to_thread(_copy_into_live)
        migrated = await init_db()
    log.info("restored %s (safety copy %s)", name, safety["name"])
    return {"restored": name, "safety_backup": safety["name"], "migrated": migrated,
            "adventures": check["adventures"], "messages": check["messages"]}


# ---------------------------------------------------------------- scheduler

_task: asyncio.Task | None = None
_last_auto: float = 0.0


async def _maybe_auto_backup(min_age_hours: float) -> None:
    global _last_auto
    from .settings import get_setting

    if not await get_setting("backups_enabled", True):
        return
    autos = [b for b in await asyncio.to_thread(list_backups_sync) if b.kind == "auto"]
    newest = datetime.fromisoformat(autos[0].created_at).timestamp() if autos else 0.0
    _last_auto = max(_last_auto, newest)
    if time.time() - _last_auto < min_age_hours * 3600:
        return
    if autos and _db_mtime() <= _last_auto:
        return  # nothing changed since the last automatic backup
    if not await asyncio.to_thread(_db_has_data):
        return
    await create_backup("auto")
    _last_auto = time.time()


async def _loop() -> None:
    from .settings import get_setting

    while True:
        try:
            hours = float(await get_setting("backup_interval_hours", 6))
            await _maybe_auto_backup(hours)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a failed backup must never take the app down
            log.exception("automatic backup failed")
        await asyncio.sleep(15 * 60)


async def start_scheduler() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_loop())


async def stop_scheduler() -> None:
    global _task
    if _task:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        _task = None


# ---------------------------------------------------------------- routes

router = APIRouter()


class BackupList(BaseModel):
    backups: list[BackupInfo]
    folder: str
    schema_version: int


class CreateBackup(BaseModel):
    kind: str = Field(default="manual", pattern="^manual$")


@router.get("/backups", response_model=BackupList)
async def list_backups(check: bool = False):
    items = await asyncio.to_thread(list_backups_sync, check)
    return BackupList(backups=items, folder=str(BACKUP_DIR), schema_version=SCHEMA_VERSION)


@router.post("/backups", response_model=BackupInfo)
async def backup_now():
    try:
        result = await create_backup("manual")
    except RuntimeError as exc:
        raise HTTPException(500, str(exc)) from exc
    return await asyncio.to_thread(_info, BACKUP_DIR / result["name"], True)


@router.post("/backups/{name}/verify", response_model=BackupInfo)
async def verify_backup(name: str):
    path = _path_for(name)
    if not path.exists():
        raise HTTPException(404, "Backup not found")
    info = await asyncio.to_thread(_info, path, False)
    d = await asyncio.to_thread(inspect_db, path, True)
    info.ok, info.error = d["ok"], d["error"]
    info.schema_version, info.adventures, info.messages = d["schema_version"], d["adventures"], d["messages"]
    return info


@router.post("/backups/{name}/restore")
async def restore(name: str):
    return await restore_backup(name)


@router.delete("/backups/{name}")
async def delete_backup(name: str):
    path = _path_for(name)
    if not path.exists():
        raise HTTPException(404, "Backup not found")
    path.unlink()
    return {"ok": True}
