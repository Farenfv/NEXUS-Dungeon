"""SQLite-serialized local turn acceptance/checkpoint/finalization.

An accepted ID is never dispatched again, including after a crash. This does
not claim exactly-once remote inference: a provider may continue after loss of
our connection, and a hard crash can lose text since the last checkpoint.
"""
import asyncio
import functools
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import OperationalError
from starlette.responses import StreamingResponse

from .db import SessionLocal
from .models import Adventure, Message, Turn

OWNER = f"{os.getpid()}:{uuid.uuid4()}"
log = logging.getLogger(__name__)


def _locked(error: OperationalError) -> bool:
    message = str(error.orig if getattr(error, "orig", None) is not None else error).lower()
    return "database is locked" in message or "database is busy" in message


def retry_locked(delays: tuple[float, ...], busy_detail: str | None = None):
    """Retry a whole short transaction when SQLite reports writer contention.

    Each attempt opens a fresh session, so a failed attempt has rolled back
    completely; claim() re-checks the request ID inside its transaction, so a
    retry can never create a second turn for the same submission.
    """
    def wrap(fn):
        @functools.wraps(fn)
        async def run(*args, **kwargs):
            for attempt, delay in enumerate((*delays, None), 1):
                try:
                    return await fn(*args, **kwargs)
                except OperationalError as error:
                    if not _locked(error):
                        raise
                    if delay is None:
                        log.warning("%s: database still locked after %d attempts", fn.__name__, attempt)
                        if busy_detail is None:
                            raise
                        raise HTTPException(503, busy_detail, headers={"Retry-After": "3"}) from None
                    log.info("%s: database locked (attempt %d), retrying in %.2f s", fn.__name__, attempt, delay)
                    await asyncio.sleep(delay)
        return run
    return wrap


BUSY = "The story database is busy with background work. Your text was kept; NEXUS will retry automatically."


def now():
    return datetime.now(timezone.utc)


def request_key(header: str | None, body: str | None = None) -> str | None:
    if header is not None and body is not None and header != body:
        raise HTTPException(422, "Idempotency-Key and request_id disagree")
    key = header if header is not None else body
    if key is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", key):
        raise HTTPException(422, "Invalid request ID (1–200 ASCII letters, digits, . _ : -)")
    return key


def payload_hash(adventure_id: str, operation: str, payload: dict) -> str:
    # Only original submitted values, never current head or resolved defaults.
    raw = json.dumps([adventure_id, operation, payload], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def anchor(message: Message, *, include_remember: bool = True) -> dict:
    values = [message.parent_id, message.role, message.action_type, message.content, message.seq]
    if message.canon:
        values.append(message.canon)  # empty anchors stay compatible with pre-v7 pending turns
    if include_remember:
        pins = [row for row in (message.observations or []) if isinstance(row, dict) and row.get("remember")]
        if pins:
            # A pin changes the inputs to preflight, not story prose. The
            # absent tag deliberately keeps old no-pin ledger hashes valid.
            values.append({"remember": pins})
    return {"id": message.id, "hash": sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()}


async def anchors_valid(session, adventure_id, anchors):
    for start in range(0, len(anchors), 500):
        batch = anchors[start:start + 500]
        rows = (await session.execute(select(Message).where(
            Message.adventure_id == adventure_id, Message.id.in_([saved["id"] for saved in batch])
        ))).scalars().all()
        current = {msg.id: anchor(msg) for msg in rows}
        if any(current.get(saved["id"]) != saved for saved in batch):
            return False
    return True


async def find(session, adventure_id, identifier, *, request_only=False):
    predicate = Turn.request_id == identifier if request_only else or_(Turn.id == identifier, Turn.request_id == identifier)
    return (await session.execute(select(Turn).where(Turn.adventure_id == adventure_id, predicate))).scalars().first()


async def existing(session, adventure_id, key, digest):
    turn = await find(session, adventure_id, key, request_only=True) if key is not None else None
    if turn is not None and turn.payload_hash != digest:
        raise HTTPException(409, "Request ID already accepted with a different payload or operation")
    return turn


@retry_locked((0.2, 0.5, 1.0, 2.0), BUSY)
async def claim(adventure_id, key, digest, operation, expected_head, anchors, parent_id, parent_seq, user=None):
    """Check+lease+optional user node+head commit in one IMMEDIATE transaction."""
    async with SessionLocal() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        adv = await session.get(Adventure, adventure_id)
        if adv is None:
            raise HTTPException(404, "Adventure not found")
        duplicate = await existing(session, adventure_id, key, digest)
        if duplicate is not None:
            return duplicate, False
        active = (await session.execute(select(Turn.id).where(Turn.active_slot == adventure_id))).first()
        if active:
            raise HTTPException(409, "Already generating for this adventure — stop it first.")
        if adv.head_id != expected_head or not await anchors_valid(session, adventure_id, anchors):
            raise HTTPException(409, "Story changed while preparing the turn; submit a new request ID")
        if user is not None:
            session.add(user)
            await session.flush()
            adv.head_id = user.id
            adv.updated_at = now()
            parent_id, parent_seq = user.id, user.seq
            anchors = anchors + [anchor(user)]
        turn = Turn(id=str(uuid.uuid4()), adventure_id=adventure_id, request_id=key,
                    payload_hash=digest, operation=operation, active_slot=adventure_id, owner=OWNER,
                    expected_head=adv.head_id, parent_id=parent_id, parent_seq=parent_seq,
                    anchors=anchors, user_message_id=user.id if user is not None else None)
        session.add(turn)
        await session.commit()
        return turn, True


async def checkpoint(turn_id, partial):
    """Best-effort durable draft; contention must never abort a live stream."""
    try:
        await _checkpoint(turn_id, partial)
    except OperationalError as error:
        if not _locked(error):
            raise
        log.warning("turn %s: draft checkpoint skipped (database locked)", turn_id)


@retry_locked((0.2, 0.5))
async def _checkpoint(turn_id, partial):
    async with SessionLocal() as session:
        await session.execute(update(Turn).where(Turn.id == turn_id, Turn.status == "active", Turn.owner == OWNER)
                              .values(partial_text=partial, updated_at=now()))
        await session.commit()


@retry_locked((0.2, 0.5, 1.0, 2.0, 4.0, 8.0))
async def finalize(turn_id, partial, result, status):
    """One terminal transaction; returns (result, newly_saved_message)."""
    async with SessionLocal() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        turn = await session.get(Turn, turn_id)
        if turn is None:
            return {**result, "message_id": None, "status": "deleted", "saved": False}, False
        if turn.status != "active":
            return turn.result, False
        adv = await session.get(Adventure, turn.adventure_id)
        valid = adv is not None and await anchors_valid(session, turn.adventure_id, turn.anchors)
        message_id = None
        if valid and adv is not None and partial.strip():
            inherited = []
            if turn.operation == "retry" and turn.expected_head and turn.expected_head != turn.parent_id:
                source = await session.get(Message, turn.expected_head)
                if source is not None and source.adventure_id == turn.adventure_id:
                    inherited = source.canon or []
            msg = Message(id=str(uuid.uuid4()), adventure_id=turn.adventure_id, parent_id=turn.parent_id,
                          role="ai", action_type="continue", content=partial, seq=turn.parent_seq + 1, canon=inherited)
            session.add(msg)
            await session.flush()
            message_id = msg.id
            # A later selected/created branch is never replaced by recovery.
            if adv.head_id == turn.expected_head:
                adv.head_id = msg.id
                adv.updated_at = now()
        turn.message_id = message_id
        turn.partial_text = partial
        turn.status = status if valid else "superseded"
        turn.active_slot = None
        turn.updated_at = now()
        turn.result = {**result, "message_id": message_id, "turn_id": turn.id, "request_id": turn.request_id,
                       "user_message_id": turn.user_message_id, "status": turn.status, "saved": bool(message_id)}
        await session.commit()
        return turn.result, bool(message_id)


def public(turn):
    return {key: getattr(turn, key) for key in ("id", "request_id", "adventure_id", "operation", "status",
            "user_message_id", "message_id", "partial_text", "result", "created_at", "updated_at")} | {"turn_id": turn.id}


def replay(turn):
    # No text reinsertion: canonical nodes may since have been edited/deleted.
    async def events():
        if turn.user_message_id:
            yield "data: " + json.dumps({"type": "user_message", "message_id": turn.user_message_id,
                                          "request_id": turn.request_id, "turn_id": turn.id, "replayed": True}) + "\n\n"
        done = turn.result or {"message_id": turn.message_id, "status": turn.status, "saved": False}
        if turn.status == "error" and isinstance(done.get("error_message"), str):
            yield "data: " + json.dumps({"type": "error", "message": done["error_message"]}) + "\n\n"
        yield "data: " + json.dumps({**done, "type": "done", "request_id": turn.request_id,
                                     "turn_id": turn.id, "replayed": True}) + "\n\n"
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def owner_is_alive(owner):
    """Conservative process check: uncertainty must not release a live lease."""
    try:
        pid = int(owner.split(":", 1)[0])
        if pid <= 0:
            return False
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return ctypes.get_last_error() != 87
            try:
                code = wintypes.DWORD()
                if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (ValueError, IndexError):
        return False
    except OSError:
        return True


async def reconcile_interrupted():
    """Startup-only: never retry inference, finalize the last durable snapshot.

    The application runs one backend service. Call before accepting requests,
    not periodically: a lease never expires into a duplicate provider dispatch.
    """
    async with SessionLocal() as session:
        rows = list((await session.execute(select(Turn).where(Turn.status == "active"))).scalars())
    recovered = 0
    from . import generation
    for turn in rows:
        if turn.owner == OWNER:
            if generation.is_busy(turn.adventure_id):
                continue
        elif owner_is_alive(turn.owner):
            continue
        await finalize(turn.id, turn.partial_text,
                       {"stopped": True, "finish_reason": "stream_interrupted",
                        "quality": generation.narration_quality(turn.partial_text, "stream_interrupted", interrupted=True),
                        "recovered": True}, "interrupted")
        recovered += 1
    return recovered
