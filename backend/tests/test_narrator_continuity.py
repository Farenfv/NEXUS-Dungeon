"""Ground the model-facing prompt and tracker in the selected saved transcript."""
from app import memory
from app.db import SessionLocal
from app.models import StateSnapshot
from tests.test_story import new_adv, sse, story


def play(client, aid, text):
    events = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "story", "content": text}))
    assert events[-1]["type"] == "done" and events[-1]["message_id"]
    return events[-1]["message_id"]


def test_edit_invalidates_inherited_automatic_state_but_not_other_branches(client, fake, monkeypatch):
    monkeypatch.setattr(memory, "schedule_update", lambda _: None)
    aid = new_adv(client, opening="The adventure begins.")
    a1 = play(client, aid, "The orb was blue.")
    a2 = play(client, aid, "The orb rests in the vault.")
    a3 = play(client, aid, "The vault door is open.")
    for _ in range(3):
        assert client.post(f"/api/adventures/{aid}/undo").is_success
    b1 = play(client, aid, "There is an oak chest.")

    async def seed():
        async with SessionLocal() as session:
            session.add_all([
                StateSnapshot(adventure_id=aid, message_id=a1, state={"facts": ["The orb is blue"]}, source="auto"),
                StateSnapshot(adventure_id=aid, message_id=a2, state={"facts": ["The orb is still blue"]}, source="auto"),
                StateSnapshot(adventure_id=aid, message_id=a3, state={"facts": ["The vault has seven steps"]}, source="user"),
                StateSnapshot(adventure_id=aid, message_id=b1, state={"facts": ["The oak chest is locked"]}, source="auto"),
            ])
            await session.commit()

    client.portal.call(seed)
    assert client.post(f"/api/adventures/{aid}/select", json={"message_id": a1}).is_success
    action = story(client, aid)["path"][1]["id"]  # editing a player passage also invalidates its AI descendants
    assert client.patch(f"/api/adventures/{aid}/messages/{action}", json={"content": "The orb was amber."}).is_success

    async def remaining():
        async with SessionLocal() as session:
            return {(s.message_id, s.source) for s in await memory.load_snapshots(session, aid)}

    assert client.portal.call(remaining) == {(a3, "user"), (b1, "auto")}


def test_pending_tracker_does_not_reintroduce_an_old_scene(client, fake):
    aid = new_adv(client, opening="At the mill.", auto_summarize=False)
    fake.state_reply = {"location": "Old Mill", "present": ["Vex"], "positions": {"Vex": "by the mill door"},
                        "promises_add": ["Vex owes you a silver key"]}
    play(client, aid, "I ask Vex to repay his debt.")
    client.wait_memory()
    assert client.patch(f"/api/adventures/{aid}", json={"track_state": False}).is_success
    fake.reply_text = "The boat reaches the island. No one is aboard with you."
    play(client, aid, "I board the boat alone.")
    events = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "step ashore"}))
    assert events[-1]["type"] == "done"
    prompt = fake.calls[-1]
    assert any("The boat reaches the island." in m["content"] for m in prompt)
    assert "Vex owes you a silver key" in prompt[-1]["content"]
    assert "Location: Old Mill" not in prompt[-1]["content"]
    assert "by the mill door" not in prompt[-1]["content"]


def test_tracker_sees_player_canon_from_missed_turns_even_when_history_was_projected(client, fake):
    from app.models import Adventure, Message

    aid = new_adv(client, opening="At the harbor.")
    first = story(client, aid)["path"][0]["id"]

    async def extract():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens = 4096
            start = await session.get(Message, first)
            session.add(StateSnapshot(adventure_id=aid, message_id=first, state={"backfilled": True}, source="auto"))
            await session.flush()
            path = [start,
                    Message(id="skipped-canon", role="user", action_type="story", content="Mira gives Ash the cobalt key."),
                    Message(id="skipped-reply", role="ai", action_type="continue", content="Ash pockets it."),
                    Message(id="current-do", role="user", action_type="do", content="I try to lift the hatch."),
                    Message(id="current-reply", role="ai", action_type="continue", content="The hatch will not budge.")]
            projected = [{"role": "system", "content": "Older lore. " * 2200},
                         {"role": "assistant", "content": "The hatch will not budge."},
                         {"role": "user", "content": "Continue."}]
            assert await memory._update_state(session, fake, "fake-model", adv, path, projected)

    client.portal.call(extract)
    evidence = fake.background[-1][-1]["content"]
    assert '"action": "story", "text": "Mira gives Ash the cobalt key."' in evidence
    assert '"action": "do", "text": "I try to lift the hatch."' in evidence
    assert evidence.index("Ash pockets it.") < evidence.index("The hatch will not budge.")
    assert 'Never record an attempted action as successful' in evidence


def test_refreshing_roster_without_positions_does_not_bring_back_departed_people():
    from app.prompting import state_section

    previous = memory.apply_state_update({}, {"present": ["Vex", "Mira"],
                                             "positions": {"Vex": "by the door", "Mira": "with the key"}})
    updated = memory.apply_state_update(previous, {"present": ["Mira"]})
    assert "Vex" not in state_section(updated)
    assert "Mira — with the key" in state_section(updated)


def test_context_reads_nearest_branch_snapshot_without_loading_archive(client, fake, monkeypatch):
    aid = new_adv(client, opening="The adventure begins.")
    play(client, aid, "The grey gate opens.")
    client.wait_memory()
    assert client.put(f"/api/adventures/{aid}/state", json={"location": "Grey Gate"}).is_success

    async def forbid_bulk_snapshots(*args, **kwargs):
        raise AssertionError("narration/inspector must not deserialize the whole snapshot archive")

    monkeypatch.setattr(memory, "load_snapshots", forbid_bulk_snapshots)
    response = client.get(f"/api/adventures/{aid}/memory")
    assert response.is_success
    assert response.json()["state_source"] == "user"
    assert response.json()["state"]["location"] == "Grey Gate"


def test_fork_preserves_snapshot_anchor_instead_of_making_old_scene_current(client, fake):
    aid = new_adv(client, opening="At the mill.")
    assert client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False}).is_success
    opening = story(client, aid)["path"][0]["id"]
    assert client.put(f"/api/adventures/{aid}/state", json={"location": "Old Mill", "facts": ["The key is silver"]}).is_success
    fake.reply_text = "You step into the harbor."
    play(client, aid, "The mill is behind me.")
    cloned = client.post(f"/api/adventures/{aid}/fork")
    assert cloned.is_success
    fork_id = cloned.json()["id"]
    fork_opening = story(client, fork_id)["path"][0]["id"]
    assert fork_opening != opening
    inspected = client.get(f"/api/adventures/{fork_id}/memory").json()
    assert inspected["state_message_id"] == fork_opening
    assert "Location: Old Mill" not in inspected["prompt"][-1]["content"]
    assert "The key is silver" in inspected["prompt"][-1]["content"]


def test_inflight_tracker_cannot_restore_state_invalidated_by_a_passage_edit(client, fake, monkeypatch):
    import asyncio
    import json
    from threading import Event

    aid = new_adv(client, opening="At the mill.", auto_summarize=False)
    started = Event()
    resume = asyncio.Event()
    calls = 0

    async def complete(messages, model, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await resume.wait()
            return json.dumps({"facts_add": ["The orb is blue"]})
        return json.dumps({"facts_add": ["The orb is amber"]})

    monkeypatch.setattr(fake, "complete", complete)
    play(client, aid, "The orb is blue.")
    try:
        assert started.wait(5), "tracker never started"
        action = story(client, aid)["path"][1]["id"]
        assert client.patch(f"/api/adventures/{aid}/messages/{action}", json={"content": "The orb is amber."}).is_success
    finally:
        async def release():
            resume.set()
        client.portal.call(release)
    client.wait_memory()
    inspected = client.get(f"/api/adventures/{aid}/memory").json()
    assert inspected["state"]["facts"] == ["The orb is amber"]


def test_nearest_snapshot_uses_path_order_across_a_long_gap(client):
    from datetime import datetime
    from app.models import Message

    aid = new_adv(client)

    async def inspect():
        async with SessionLocal() as session:
            path = [Message(id=f"{aid}-{i}") for i in range(160)]
            session.add_all([
                StateSnapshot(adventure_id=aid, message_id=path[11].id, state={"location": "Old"},
                              source="user", created_at=datetime(2021, 1, 1)),
                StateSnapshot(adventure_id=aid, message_id=path[12].id, state={"location": "Agreed"},
                              source="user", created_at=datetime(2020, 1, 1)),
                StateSnapshot(adventure_id=aid, message_id=path[12].id, state={"location": "Automatic"},
                              source="auto", created_at=datetime(2021, 1, 1)),
                StateSnapshot(adventure_id=aid, message_id="other-branch", state={"location": "Elsewhere"}),
            ])
            await session.flush()
            result = await memory.nearest_snapshot(session, aid, path)
            assert result is not None and result.state["location"] == "Agreed"
            assert await memory.nearest_snapshot(session, aid, path[13:]) is None

    client.portal.call(inspect)
