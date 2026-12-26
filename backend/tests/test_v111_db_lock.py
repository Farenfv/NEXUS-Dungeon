"""v1.1.1: background memory must never hold SQLite's writer lock across a model call."""
import asyncio
import sqlite3
import threading

from sqlalchemy.exc import OperationalError

from app import db, generation, memory, turns
from app.gpu import gpu
from tests.test_memory import LONG, mem, play
from tests.test_story import new_adv, sse, story


def _writer_free() -> bool:
    """Can a separate connection take the writer lock right now (no waiting)?"""
    con = sqlite3.connect(str(db.DB_PATH), timeout=0)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        con.close()


def test_memory_model_calls_hold_no_write_lock(client, fake):
    fake.reply_text = LONG
    adv = new_adv(client, opening=LONG)
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 4096, "max_tokens": 200})
    seen: list[bool] = []
    original = fake.complete

    async def probing(*args, **kwargs):
        seen.append(await asyncio.to_thread(_writer_free))
        return await original(*args, **kwargs)

    fake.complete = probing
    play(client, adv, 10)
    m = mem(client, adv)
    assert m["state"]["location"] == "Old Mill" and m["summaries"], "memory work must still complete"
    assert len(seen) >= 3 and all(seen), seen  # before v1.1.1 every call after the first snapshot saw a locked DB


def test_action_during_slow_memory_job_succeeds(client, fake):
    """The reported bug: POST /actions -> claim -> BEGIN IMMEDIATE -> database is locked."""
    fake.reply_text = LONG
    adv = new_adv(client, opening=LONG)
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 4096, "max_tokens": 200})
    play(client, adv, 6)
    original = fake.complete
    entered, release = threading.Event(), threading.Event()

    async def slow(*args, **kwargs):
        if kwargs.get("json_mode"):  # state extraction: runs first, then its snapshot is written
            return await original(*args, **kwargs)
        entered.set()  # a summary call, after the snapshot write
        await asyncio.to_thread(release.wait, 10)  # longer than busy_timeout would allow
        return await original(*args, **kwargs)

    fake.complete = slow
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "wait"}))
    assert entered.wait(5)  # the turn's memory job is now inside a (blocked) model call
    try:
        import time
        started = time.monotonic()
        r = client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "open the door",
                                                                "request_id": "afk-1"})
        assert r.status_code == 200, r.text
        assert time.monotonic() - started < 3, "the action waited for the background memory job's lock"
        sse(r)
    finally:
        release.set()
        fake.complete = original
    client.wait_memory()
    path = story(client, adv)["path"]
    assert [m["content"] for m in path].count("open the door") == 1
    assert path[-1]["role"] == "ai"


def test_stale_branch_discards_memory_and_keeps_story(client, fake):
    adv = new_adv(client, opening="Start.")
    play(client, adv, 1)
    before = mem(client, adv)["state"]
    original = fake.complete

    async def editing(*args, **kwargs):
        # The player edits the story while memory runs: its result must be dropped.
        from datetime import datetime, timezone
        from app.models import Adventure
        async with db.SessionLocal() as s:
            a = await s.get(Adventure, adv)
            a.updated_at = datetime.now(timezone.utc)
            await s.commit()
        fake.state_reply = {"location": "Wrong Place"}
        return await original(*args, **kwargs)

    fake.complete = editing
    client.portal.call(memory.update_memory, adv)
    fake.complete = original
    assert mem(client, adv)["state"].get("location") == before.get("location")


def test_claim_retries_lock_and_replays_without_duplicates(client, fake, monkeypatch):
    adv = new_adv(client, opening="Start.")
    real = turns.claim.__wrapped__
    failures = {"left": 2}

    async def flaky(*args, **kwargs):
        if failures["left"]:
            failures["left"] -= 1
            raise OperationalError("BEGIN IMMEDIATE", {}, sqlite3.OperationalError("database is locked"))
        return await real(*args, **kwargs)

    monkeypatch.setattr(turns, "claim", turns.retry_locked((0.01, 0.01, 0.01))(flaky))
    body = {"action_type": "do", "content": "knock", "request_id": "same-1"}
    sse(client.post(f"/api/adventures/{adv}/actions", json=body))
    sse(client.post(f"/api/adventures/{adv}/actions", json=body))  # a resend replays, never a second turn
    assert [m["content"] for m in story(client, adv)["path"]].count("knock") == 1


def test_persistent_lock_is_an_actionable_503(client, fake, monkeypatch):
    adv = new_adv(client, opening="Start.")

    async def locked(*args, **kwargs):
        raise OperationalError("BEGIN IMMEDIATE", {}, sqlite3.OperationalError("database is locked"))

    monkeypatch.setattr(turns, "claim", turns.retry_locked((0.01,), turns.BUSY)(locked))
    r = client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "x", "request_id": "busy-1"})
    assert r.status_code == 503 and r.headers.get("retry-after") == "3"
    assert "kept" in r.json()["detail"]


def test_background_memory_waits_for_interactive_work():
    async def scenario():
        order = []
        async with gpu.interactive():
            waiter = asyncio.create_task(gpu.wait_interactive_idle(5))
            await asyncio.sleep(0.05)
            order.append(("waiting", not waiter.done()))
        assert await waiter
        assert await gpu.wait_interactive_idle(0.01)
        return order
    assert asyncio.run(scenario()) == [("waiting", True)]
