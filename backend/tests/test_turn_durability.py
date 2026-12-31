"""Durable turn contracts through the real API; all providers and databases are disposable."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
import time
import os
import subprocess
import sys

import pytest

from app import generation, memory
from app.adapters.base import ChatEvent
from tests.test_story import contents, new_adv, sse, story


def adventure(client, **kwargs):
    aid = new_adv(client, **kwargs)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    return aid


def test_action_request_replay_uses_original_payload_not_current_head(client, fake):
    aid = adventure(client, opening="Start.")
    payload = {"request_id": "action-1", "action_type": "do", "content": "look"}
    first = sse(client.post(f"/api/adventures/{aid}/actions", json=payload))
    before = story(client, aid)
    replay = sse(client.post(f"/api/adventures/{aid}/actions", json=payload))
    assert len(fake.calls) == 1, "Replaying an accepted request must not start inference"
    assert story(client, aid) == before
    assert replay[-1]["message_id"] == first[-1]["message_id"]
    assert replay[-1]["turn_id"] == first[-1]["turn_id"]
    assert replay[-1]["replayed"] is True
    assert client.post(f"/api/adventures/{aid}/actions", json={**payload, "content": "different"}).status_code == 409
    lookup = client.get(f"/api/adventures/{aid}/turns/by-request/action-1")
    assert lookup.status_code == 200
    assert lookup.json()["status"] == "completed"
    assert lookup.json()["partial_text"] == contents(client, aid)[-1]
    assert client.get(f"/api/adventures/{aid}/turns/{first[-1]['turn_id']}").json() == lookup.json()


def test_startup_reconciles_checkpoint_once_without_dispatch(client, fake):
    from app import turns
    from app.db import SessionLocal
    from app.models import Adventure
    from app.story import load_tree
    aid = adventure(client, opening="Start.")

    async def abandoned():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            tree = await load_tree(session, aid)
            anchors = [turns.anchor(m) for m in tree.path_to(adv.head_id)]
            head = adv.head_id
        turn, _ = await turns.claim(aid, "abandoned", "synthetic", "action", head, anchors, head, 0)
        await turns.checkpoint(turn.id, "\n Exact partial ")
        return turn.id

    tid = client.portal.call(abandoned)
    # Actual application startup, not just calling a recovery helper.
    with type(client)(client.app) as restarted:
        saved = restarted.get(f"/api/adventures/{aid}/turns/{tid}").json()
        assert saved["status"] == "interrupted"
        assert saved["partial_text"] == "\n Exact partial "
        assert contents(restarted, aid) == ["Start.", "\n Exact partial "]
        mid = saved["message_id"]
    with type(client)(client.app) as again:
        assert again.get(f"/api/adventures/{aid}/turns/{tid}").json()["message_id"] == mid
        assert contents(again, aid) == ["Start.", "\n Exact partial "]
    assert not fake.calls


def test_duplicate_that_raced_lookup_replays_after_first_claim(client, fake, monkeypatch):
    from app import turns
    aid = adventure(client)
    payload = {"action_type": "do", "content": "look"}
    original = turns.existing
    looked_up = asyncio.Event()
    release = asyncio.Event()
    count = 0

    async def raced(session, adventure_id, key, digest):
        nonlocal count
        result = await original(session, adventure_id, key, digest)
        if adventure_id == aid and result is None:
            count += 1
            if count == 1:
                looked_up.set()
                await release.wait()
        return result

    monkeypatch.setattr(turns, "existing", raced)
    async def stalled(*args, **kwargs):
        yield ChatEvent(text="Partial")
        await asyncio.Event().wait()
    monkeypatch.setattr(fake, "chat_events", stalled)
    try:
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(client.post, f"/api/adventures/{aid}/actions", json=payload,
                                headers={"Idempotency-Key": "raced"})
            client.portal.call(looked_up.wait)
            second = pool.submit(client.post, f"/api/adventures/{aid}/actions", json=payload,
                                 headers={"Idempotency-Key": "raced"})
            async def wait_active():
                async with asyncio.timeout(2):
                    while not generation.is_busy(aid):
                        await asyncio.sleep(.005)
                release.set()
            client.portal.call(wait_active)
            duplicate = first.result(timeout=2)
            assert client.post(f"/api/adventures/{aid}/stop").json()["stopped"] is True
            assert second.result(timeout=2).status_code == 200
            assert duplicate.status_code == 200, duplicate.text
            assert sse(duplicate)[-1]["status"] == "active"
    finally:
        client.portal.call(release.set)
        generation.cancel(aid)


def test_checkpoint_flushes_latest_text_even_while_provider_stalls(client, fake, monkeypatch):
    from app import turns
    aid = adventure(client)
    release = asyncio.Event()
    original = turns.checkpoint
    writes = []

    async def tracked(tid, text):
        writes.append(text)
        await original(tid, text)

    async def events(*args, **kwargs):
        yield ChatEvent(text="first")
        await release.wait()
        for _ in range(40):
            yield ChatEvent(text="x")
        await asyncio.Event().wait()

    monkeypatch.setattr(turns, "checkpoint", tracked)
    monkeypatch.setattr(fake, "chat_events", events)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.post, f"/api/adventures/{aid}/actions", json={},
                              headers={"Idempotency-Key": "checkpoint"})
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                lookup = client.get(f"/api/adventures/{aid}/turns/checkpoint")
                if lookup.status_code == 200 and lookup.json()["partial_text"] == "first":
                    break
                time.sleep(.005)
            assert lookup.json()["partial_text"] == "first"
            assert lookup.json()["message_id"] is None
            client.portal.call(release.set)
            time.sleep(1.2)
            saved = client.get(f"/api/adventures/{aid}/turns/checkpoint").json()
            assert saved["partial_text"] == "first" + "x" * 40, "Timer must flush without another provider event"
            assert len(writes) == 2, "Short chunks must not cause one SQLite commit each"
        finally:
            client.post(f"/api/adventures/{aid}/stop")
            response = pending.result(timeout=2)
    done = sse(response)[-1]
    assert done["stopped"] is True
    assert contents(client, aid) == ["first" + "x" * 40]


def test_retry_header_is_idempotent_and_request_is_adventure_scoped(client, fake):
    aid = adventure(client)
    sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "look"}))
    url = f"/api/adventures/{aid}/retry"
    headers = {"Idempotency-Key": "retry-1"}
    first = sse(client.post(url, headers=headers))[-1]
    before = story(client, aid)
    again = sse(client.post(url, headers=headers))[-1]
    assert again["message_id"] == first["message_id"]
    assert again["turn_id"] == first["turn_id"]
    assert len(fake.calls) == 2
    assert story(client, aid) == before
    assert client.post(f"/api/adventures/{aid}/actions", json={}, headers=headers).status_code == 409
    other = adventure(client)
    assert client.get(f"/api/adventures/{other}/turns/{first['turn_id']}").status_code == 404
    assert client.get(f"/api/adventures/{other}/turns/retry-1").status_code == 404
    assert client.post(f"/api/adventures/{other}/actions", json={}, headers=headers).status_code == 200
    status = client.get(f"/api/adventures/{aid}/turns").json()
    assert status["active"] is None
    assert status["latest"]["turn_id"] == first["turn_id"]
    assert client.post(url, headers={"Idempotency-Key": "not valid"}).status_code == 422
    assert client.post(f"/api/adventures/{aid}/actions", headers=headers,
                       json={"request_id": "another"}).status_code == 422


@pytest.mark.parametrize("reason", ["model", "context"])
def test_rejected_preflight_does_not_commit_player_action(client, fake, monkeypatch, reason):
    aid = adventure(client, opening="Unchanged.")
    if reason == "model":
        async def missing(*args):
            return None
        monkeypatch.setattr(generation, "resolve_model", missing)
        expected = 503
    else:
        # Proves the 422 mapping even before the independently developed
        # context-budget module is installed/importable.
        class ContextBudgetError(ValueError):
            pass
        async def invalid(*args, **kwargs):
            raise ContextBudgetError("Required context does not fit")
        monkeypatch.setattr(memory, "build_context", invalid)
        expected = 422
    before = story(client, aid)
    result = client.post(f"/api/adventures/{aid}/actions", json={"action_type": "say", "content": "hello"},
                         headers={"Idempotency-Key": "rejected"})
    assert result.status_code == expected, result.text
    assert story(client, aid) == before
    assert client.get(f"/api/adventures/{aid}/turns/rejected").status_code == 404
    assert not fake.calls


@pytest.mark.parametrize("same_id", [True, False])
def test_simultaneous_preflights_are_serialized_by_sqlite_lease(client, fake, monkeypatch, same_id):
    aid = adventure(client)
    original = memory.build_context
    barrier = asyncio.Event()
    reached = 0

    async def together(*args, **kwargs):
        nonlocal reached
        ctx = await original(*args, **kwargs)
        reached += 1
        if reached == 2:
            barrier.set()
        await barrier.wait()
        return ctx

    calls = []
    async def stalled(*args, **kwargs):
        calls.append(1)
        yield ChatEvent(text="partial")
        await asyncio.Event().wait()

    monkeypatch.setattr(memory, "build_context", together)
    monkeypatch.setattr(fake, "chat_events", stalled)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(client.post, f"/api/adventures/{aid}/actions",
                               json={"action_type": "do", "content": "look"},
                               headers={"Idempotency-Key": "one" if same_id or i == 0 else "two"})
                   for i in range(2)]
        try:
            deadline = time.monotonic() + 2
            while (not any(f.done() for f in futures) or not calls) and time.monotonic() < deadline:
                time.sleep(.005)
            completed = [f.result() for f in futures if f.done()]
            assert completed, "A duplicate/conflict must respond without waiting for the provider"
            assert completed[0].status_code == (200 if same_id else 409)
            assert len(calls) == 1
        finally:
            client.post(f"/api/adventures/{aid}/stop")
            responses = [f.result(timeout=2) for f in futures]
    assert sorted(r.status_code for r in responses) == ([200, 200] if same_id else [200, 409])
    assert contents(client, aid) == ["look", "partial"]


@pytest.mark.parametrize("mutation", ["head", "edit", "delete", "adventure"])
def test_recovery_never_resurrects_or_overwrites_changed_canon(client, fake, mutation):
    from app import turns
    from app.db import SessionLocal
    from app.models import Adventure, Message
    from app.story import load_tree
    aid = adventure(client, opening="Original.")

    async def prepare_and_mutate():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            head = adv.head_id
            tree = await load_tree(session, aid)
            anchors = [turns.anchor(m) for m in tree.path_to(head)]
        turn, _ = await turns.claim(aid, "recover", "payload", "action", head, anchors, head, 0)
        await turns.checkpoint(turn.id, "Recovered partial ")
        # Simulate changes made while the crashed process was offline.
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            msg = await session.get(Message, head)
            if mutation == "head":
                later = Message(adventure_id=aid, content="Later branch.", role="ai", seq=0)
                session.add(later)
                await session.flush()
                adv.head_id = later.id
            elif mutation == "edit":
                msg.content = "Owner edit."
            elif mutation == "delete":
                await session.delete(msg)
                adv.head_id = None
            else:
                await session.delete(adv)
            await session.commit()
        await turns.reconcile_interrupted()
        # Retrying terminal finalization must not overwrite terminal data.
        await turns.finalize(turn.id, "WRONG replacement", {}, "completed")
        return turn.id

    tid = client.portal.call(prepare_and_mutate)
    if mutation == "adventure":
        assert client.get(f"/api/adventures/{aid}/turns/{tid}").status_code == 404
        assert client.post(f"/api/adventures/{aid}/actions", json={},
                           headers={"Idempotency-Key": "recover"}).status_code == 404
    else:
        turn = client.get(f"/api/adventures/{aid}/turns/{tid}").json()
        assert turn["partial_text"] == "Recovered partial "
        assert contents(client, aid) == {"head": ["Later branch."], "edit": ["Owner edit."], "delete": []}[mutation]
        assert turn["status"] == ("interrupted" if mutation == "head" else "superseded")
        assert bool(turn["message_id"]) == (mutation == "head")
    assert not fake.calls


def test_replay_after_message_edit_or_delete_never_recreates_nodes(client, fake):
    aid = adventure(client)
    payload = {"action_type": "do", "content": "look", "request_id": "keep"}
    done = sse(client.post(f"/api/adventures/{aid}/actions", json=payload))[-1]
    client.patch(f"/api/adventures/{aid}/messages/{done['message_id']}", json={"content": "Edited."})
    sse(client.post(f"/api/adventures/{aid}/actions", json=payload))
    assert contents(client, aid) == ["look", "Edited."]
    client.delete(f"/api/adventures/{aid}/messages/{done['user_message_id']}")
    sse(client.post(f"/api/adventures/{aid}/actions", json=payload))
    assert contents(client, aid) == []
    assert len(fake.calls) == 1


def test_uninstalled_explicit_model_is_rejected_before_player_commit(client, fake):
    aid = adventure(client, opening="Start.")
    response = client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "look",
                           "model_name": "missing-model", "request_id": "bad-model"})
    assert response.status_code == 503
    assert contents(client, aid) == ["Start."]
    assert not fake.calls


def test_startup_does_not_reconcile_another_live_service_lease(client, fake):
    from app import turns
    from app.db import SessionLocal
    from app.models import Turn
    import os
    aid = adventure(client)

    async def other_owner():
        turn, _ = await turns.claim(aid, "other-service", "payload", "action", None, [], None, -1)
        await turns.checkpoint(turn.id, "Not abandoned")
        async with SessionLocal() as session:
            row = await session.get(Turn, turn.id)
            row.owner = f"{os.getpid()}:another-service-instance"
            await session.commit()
        await turns.reconcile_interrupted()
        async with SessionLocal() as session:
            row = await session.get(Turn, turn.id)
            status = row.status
        await turns.finalize(turn.id, "Not abandoned", {}, "stopped")
        return status

    assert client.portal.call(other_owner) == "active"


def test_adding_turn_ledger_backs_up_existing_database(client):
    from app import db
    from sqlalchemy import text
    adventure(client, opening="Preserved.")

    async def upgrade():
        async with db.engine.begin() as connection:
            await connection.execute(text("DROP TABLE turns"))
        result = await db.init_db()
        async with db.engine.connect() as connection:
            exists = (await connection.execute(text("SELECT 1 FROM sqlite_master WHERE name='turns'"))).first()
        return result, bool(exists)

    result, exists = client.portal.call(upgrade)
    assert exists
    assert result["backup"], "Adding a ledger to an existing story database needs a pre-change backup"


def test_hard_process_exit_recovers_last_checkpoint_without_inference(tmp_path):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["NEXUS_DB_PATH"] = str(tmp_path / "crash.db")
    env["NEXUS_NO_AUTO_BACKUP"] = "1"
    env.pop("NEXUS_FAKE_MODEL", None)
    crash = '''
import os, json
from fastapi.testclient import TestClient
from app.main import app
from app import generation, turns
from app.adapters.fake_adapter import FakeAdapter
from app.adapters.base import ChatEvent
adapter = FakeAdapter()
async def events(*args, **kwargs):
    yield ChatEvent(text="\\n Exact crash partial ")
    raise AssertionError("The process should exit after its first durable checkpoint")
adapter.chat_events = events
generation.set_adapter(adapter)
original = turns.checkpoint
async def checkpoint(tid, partial):
    await original(tid, partial)
    os._exit(23)
turns.checkpoint = checkpoint
with TestClient(app) as client:
    aid = client.post("/api/adventures", json={"title":"Crash fixture"}).json()["id"]
    client.patch(f"/api/adventures/{aid}", json={"track_state":False,"auto_summarize":False})
    print(json.dumps({"aid":aid}), flush=True)
    client.post(f"/api/adventures/{aid}/actions", json={"action_type":"do","content":"look"},
                headers={"Idempotency-Key":"crash"})
'''
    # Each run starts the whole app, which can take over 10 seconds on a busy PC.
    died = subprocess.run([sys.executable, "-E", "-c", crash], env=env, text=True, capture_output=True, timeout=60)
    assert died.returncode == 23, died.stderr
    aid = json.loads(died.stdout.strip().splitlines()[-1])["aid"]
    recover = '''
import json, sys
from fastapi.testclient import TestClient
from app.main import app
from app import generation
from app.adapters.fake_adapter import FakeAdapter
adapter = FakeAdapter()
async def forbidden(*args, **kwargs):
    raise AssertionError("Recovery/replay must not run inference")
    yield
adapter.chat_events = forbidden
generation.set_adapter(adapter)
aid = sys.argv[1]
with TestClient(app) as client:
    saved = client.get(f"/api/adventures/{aid}/turns/crash").json()
    replay = client.post(f"/api/adventures/{aid}/actions", json={"action_type":"do","content":"look"},
                         headers={"Idempotency-Key":"crash"})
    path = client.get(f"/api/adventures/{aid}/story").json()["path"]
    print(json.dumps({"saved":saved,"path":path,"replay":replay.text}), flush=True)
'''
    restarted = subprocess.run([sys.executable, "-E", "-c", recover, aid], env=env, text=True,
                               capture_output=True, timeout=60)
    assert restarted.returncode == 0, restarted.stderr
    result = json.loads(restarted.stdout.strip().splitlines()[-1])
    assert result["saved"]["status"] == "interrupted"
    assert result["saved"]["result"]["recovered"] is True
    assert [m["content"] for m in result["path"]] == ["look", "\n Exact crash partial "]
    assert result["path"][-1]["id"] == result["saved"]["message_id"]
    assert '"replayed": true' in result["replay"]


def test_stop_before_first_chunk_cancels_stalled_provider_and_replays(client, fake, monkeypatch):
    aid = adventure(client)
    entered = asyncio.Event()
    closed = []
    calls = []
    async def stalled(*args, **kwargs):
        calls.append(1)
        entered.set()
        try:
            await asyncio.Event().wait()
            yield ChatEvent(text="unreachable")
        finally:
            closed.append(True)
    monkeypatch.setattr(fake, "chat_events", stalled)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.post, f"/api/adventures/{aid}/actions", json={},
                             headers={"Idempotency-Key": "stop-before-first"})
        client.portal.call(entered.wait)
        started = time.monotonic()
        assert client.post(f"/api/adventures/{aid}/stop").json()["stopped"]
        result = sse(future.result(timeout=1))[-1]
        assert time.monotonic() - started < 1
    assert closed == [True]
    assert result["status"] == "stopped"
    assert result["message_id"] is None
    assert result["quality"]["status"] == "interrupted"
    replay = sse(client.post(f"/api/adventures/{aid}/actions", json={},
                            headers={"Idempotency-Key": "stop-before-first"}))[-1]
    assert replay["turn_id"] == result["turn_id"]
    assert len(calls) == 1


def test_deleting_adventure_during_stream_never_reinserts_turn_or_nodes(client, fake, monkeypatch):
    from app.db import SessionLocal
    from app.models import Message, Turn
    from sqlalchemy import select
    aid = adventure(client)
    entered = asyncio.Event()
    async def stalled(*args, **kwargs):
        yield ChatEvent(text="partial")
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(fake, "chat_events", stalled)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.post, f"/api/adventures/{aid}/actions", json={},
                             headers={"Idempotency-Key": "delete-active"})
        client.portal.call(entered.wait)
        assert client.delete(f"/api/adventures/{aid}").status_code == 200
        assert future.result(timeout=2).status_code == 200
    async def rows():
        async with SessionLocal() as session:
            messages = (await session.execute(select(Message).where(Message.adventure_id == aid))).scalars().all()
            turns = (await session.execute(select(Turn).where(Turn.adventure_id == aid))).scalars().all()
        return messages, turns
    assert client.portal.call(rows) == ([], [])
    assert client.get(f"/api/adventures/{aid}/turns/delete-active").status_code == 404


def test_save_failure_done_still_identifies_accepted_turn(client, fake, monkeypatch):
    from app import turns
    aid = adventure(client)
    async def broken(*args, **kwargs):
        raise OSError("Synthetic terminal disk failure")
    with monkeypatch.context() as patcher:
        patcher.setattr(turns, "finalize", broken)
        result = sse(client.post(f"/api/adventures/{aid}/actions", json={},
                                headers={"Idempotency-Key": "save-failed"}))[-1]
    assert result["status"] == "save_failed"
    assert result["request_id"] == "save-failed"
    assert result["turn_id"]
    assert result["saved"] is False
    saved = client.get(f"/api/adventures/{aid}/turns/save-failed").json()
    assert saved["turn_id"] == result["turn_id"]
    assert saved["status"] == "active"
    assert len(fake.calls) == 1
    client.portal.call(turns.reconcile_interrupted)

