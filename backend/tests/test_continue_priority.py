"""Synthetic, offline regression cases for rapid Continue and lagging state."""
import asyncio
import json
from threading import Event

import pytest

from app import memory, semantic_recall
from app.db import SessionLocal
from app.models import Adventure, Message
from tests.test_story import new_adv, sse


def act(client, aid, action="continue", content=""):
    response = client.post(f"/api/adventures/{aid}/actions", json={"action_type": action, "content": content})
    assert response.is_success, response.text
    return sse(response)


@pytest.mark.parametrize("fail_second", [False, True])
def test_narration_preempts_only_automatic_inference_and_catches_up(client, fake, monkeypatch, fail_second):
    aid = new_adv(client, opening="The ferry docks.", auto_summarize=False)
    started, cancelled = Event(), Event()
    calls = []

    async def track(messages, model, **kwargs):
        calls.append(messages[-1]["content"])
        if len(calls) == 1:
            started.set()
            try:
                await asyncio.wait_for(asyncio.Event().wait(), 5)
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return json.dumps({"location": "Harbour"})

    monkeypatch.setattr(fake, "complete", track)
    fake.reply_text = "Mira secures the case below deck."
    first = act(client, aid, "story", "Mira takes the red case.")[-1]["message_id"]
    assert started.wait(5)

    async def narrate(*args, **kwargs):
        assert cancelled.is_set()
        if fail_second:
            raise RuntimeError("offline test")
        yield "The ship sets sail."

    monkeypatch.setattr(fake, "chat_stream", narrate)
    events = act(client, aid)
    client.wait_memory()
    assert cancelled.is_set()
    assert len(calls) == 2
    assert "Mira takes the red case." in calls[1] and "Mira secures the case below deck." in calls[1]
    assert ("The ship sets sail." in calls[1]) == (not fail_second)
    if fail_second:
        assert any(e.get("message") == "offline test" for e in events)
    else:
        assert events[-1]["message_id"]
    report = client.get(f"/api/adventures/{aid}/memory").json()
    assert report["state_message_id"] == (first if fail_second else events[-1]["message_id"])
    assert not memory.is_pending(aid)


def test_continue_searches_the_ending_not_a_resolved_player_question(client, monkeypatch):
    aid = new_adv(client)
    queries = []

    async def record(session, adventure, texts, eligible, limit, **kwargs):
        queries.append((texts, set(eligible)))
        return []

    monkeypatch.setattr(semantic_recall, "hybrid_recall_with_evidence", record)
    monkeypatch.setattr(memory, "RECALL_NEAR_TOKENS", 30)
    question = "What was my first question about the mill?"
    ending = "Nia begins reading the distress signal from the reef."

    async def build():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            path = [Message(id="start", role="ai", content="The tide rises."),
                    Message(id="asked", role="user", action_type="say", content=question),
                    Message(id="answered", role="ai", content="The mill is closed."),
                    Message(id="now", role="ai", content="The long voyage. " * 60 + ending)]
            ctx = await memory.build_context(session, adv, path, [], [])
            assert question not in ctx.messages[-1]["content"]
            assert ending in ctx.messages[-2]["content"]
            assert "Continue." in ctx.messages[-1]["content"]
            assert ctx.report.used + ctx.report.reserve <= adv.context_tokens
            assert ctx.recent_count == ctx.report.recent_messages

    client.portal.call(build)
    assert len(queries) == 1
    texts, eligible = queries[0]
    assert len(texts) == 1 and texts[0].endswith(ending)
    assert "now" not in eligible


@pytest.mark.parametrize(("action", "label"), [
    ("do", "check narration for outcome"),
    ("say", "claims may be unconfirmed"),
    ("story", "canon at that point"),
])
def test_recalled_player_input_keeps_its_source(action, label):
    text = "The skiff is mine."
    passage = Message(role="user", action_type=action, content=text)
    excerpt = memory._recall_source(passage, text)
    assert label in excerpt and excerpt.endswith(text)


def test_continue_does_not_restore_huge_old_input_over_the_current_scene(client):
    aid = new_adv(client)

    async def build():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens = 2048
            path = [Message(id="old", role="user", action_type="do", content="Inspect the ruins. " * 2000)]
            path += [Message(id=str(i), role="ai", content="The sea grows darker. " * 30) for i in range(9)]
            path[-1].content += " The ship enters the harbour."
            ctx = await memory.build_context(session, adv, path, [], [])
            assert ctx.report.used + ctx.report.reserve <= 2048
            assert "The ship enters the harbour." in ctx.messages[-2]["content"]
            assert "Continue." in ctx.messages[-1]["content"]

    client.portal.call(build)


def test_tracker_checks_fact_and_clock_evidence_against_prose_only():
    quote = "Nia locks two brass lenses away at noon."
    attempt = "I try to steal the lenses."
    source = [Message(role="ai", content=quote), Message(role="user", action_type="do", content=attempt)]
    changes = {"facts_add": [
        {"text": "Nia stored two lenses.", "evidence": quote},
        {"text": "Nia stored three lenses.", "evidence": quote},
        {"text": "The player stole the lenses.", "evidence": attempt},
        {"text": "The ship sank.", "evidence": "The ship sank beneath the waves."},
        {"text": "Bad evidence", "evidence": []}],
        "time": {"text": "evening", "evidence": "The evening bell rings."}}
    memory._ground_changes(changes, source)
    assert changes == {"facts_add": ["Nia stored two lenses."]}
    changes = {"time": {"text": "noon", "evidence": quote}}
    memory._ground_changes(changes, source)
    assert changes == {"time": "noon"}


def test_cached_search_does_not_rescan_all_vectors_per_requested_key(tmp_path):
    from contextlib import closing
    import struct

    pytest.importorskip("numpy")
    engine = semantic_recall.SemanticEngine(cache_dir=tmp_path)
    unit = struct.pack("<f", 1.0) + bytes(383 * 4)
    with closing(engine._connect()) as db:
        db.executemany("INSERT INTO vectors VALUES (?, ?, ?)",
                       ((engine.model_key, str(i), unit) for i in range(2000)))
        # Bound SQLite VM work instead of relying on PC speed. The old
        # nested scan took over 1M instructions for these 128 keys.
        db.set_progress_handler(lambda: 1, 100_000)
        keys = [str(i) for i in range(128)]
        assert set(engine._cached(db, keys)) == set(keys)


def test_tracker_drops_malformed_held_objects_and_applies_item_transfers():
    passage = "Nia takes the brass lens from you and hands you the empty pouch."
    changes = {"positions": {"You": {"held_objects": ["brass lens"]}, "Nia": "beside the railing"},
               "present": ["Nia"], "inventory_remove": [{"item": "brass lens", "evidence": passage}],
               "events_add": [{"text": "The ship sank.", "evidence": "The ship sank beneath the waves."}],
               "inventory_add": [{"item": "empty pouch"}, {"item": "ring", "evidence": "Nia gives you a ring."}]}
    memory._ground_changes(changes, [Message(role="ai", content=passage)])
    result = memory.apply_state_update({"inventory": ["brass lens"]}, changes)
    assert result["inventory"] == ["empty pouch"]
    assert not result["events"]
    assert result["positions"] == {"Nia": "beside the railing"}


def test_quest_evidence_can_be_a_player_commitment_but_not_an_invented_reply():
    source = [Message(role="ai", content="Nia points at the flashing light. You accepted the rescue mission."),
              Message(role="user", action_type="say", content="I will repair the lens.")]
    changes = {"quests_add": [
        {"text": "Investigate the reef", "evidence": "You agree to search the reef."},
        {"text": "Go to the reef", "evidence": "Nia points at the flashing light."},
        {"text": "Rescue mission", "evidence": "You accepted the rescue mission."},
        {"text": "Repair the lens", "evidence": "I will repair the lens."},
    ]}
    memory._ground_changes(changes, source)
    assert changes["quests_add"] == ["Rescue mission", "Repair the lens"]
