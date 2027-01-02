"""Beta 9. All fixtures and passages here are synthetic."""
import asyncio
import json

import pytest

from app import images, memory, scene_presence, semantic_recall
from app.continuity import scene_evidence
from app.db import SessionLocal
from app.gpu import GpuScheduler
from app.models import Adventure, Character, Message, StateSnapshot
from app.story import load_path
from tests.test_story import new_adv


def test_room_changes_follow_prose_not_mentions_or_attempts():
    cast = [Character(name="Rina Vale", card_extra={"extensions": {"nexus": {"triggers": ["Rin", "Vale"]}}}),
            Character(name="Jules Vale", card_extra={"extensions": {"nexus": {"triggers": ["Vale"]}}})]
    def ai(text):
        return Message(role="ai", content=text)

    base = {"present": ["Jules", "You"], "positions": {"Jules": "in a chair"}, "npcs": {"Rina": "guide"}}
    state, _ = scene_presence.reconcile(base, cast, [
        ai("Rin steps into the room. Jules leaves the room."),
        ai('“Jules is here,” says the voice over the radio. If Rina leaves, ring the bell.'),
        ai("Rina left a note. Vale enters the room."),
        Message(role="user", action_type="do", content="Jules enters the room."),
    ], extracted=True)
    assert state["present"] == ["Rina Vale"] and state["positions"] == {}
    assert "Jules Vale" in state["whereabouts"] and state["npcs"] == {"Rina Vale": "guide"}
    state, _ = scene_presence.reconcile(state, cast, [ai("You enter the kitchen. Jules joins you.")])
    assert state["present"] == ["Jules Vale"] and not state["whereabouts"]
    state, _ = scene_presence.reconcile(state, cast, [Message(role="user", action_type="story",
                                                              content="Jules walks out.")])
    assert not state["present"] and "Jules Vale" in state["whereabouts"]


def test_import_scene_ready_before_resumable_combined_history(client, fake, monkeypatch):
    aid = new_adv(client, context_tokens=122880, model_name="fake-model")
    url = f"/api/adventures/{aid}"

    async def seed():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            session.add_all([Character(adventure_id=aid, name=n) for n in ("Rina Vale", "Jules Vale")])
            for i in range(2676):
                content = (f"Record {i}. " + "The harbor pilot repaired the old wooden dock. " * 8
                           if i < 2675 else "Rina sits beside you. Jules leaves the room.")
                row = Message(id=f"passage-{i}", adventure_id=aid, parent_id=adv.head_id,
                              role="ai", action_type="continue", content=content, seq=i)
                session.add(row)
                adv.head_id = row.id
            await session.commit()

    client.portal.call(seed)
    immediate = client.get(url + "/state").json()
    assert immediate["state"]["present"] == ["Rina Vale"] and immediate["state_source"] == "passage"
    calls = []
    async def complete(messages, model, **kwargs):
        assert kwargs["num_ctx"] == 122880
        assert len(messages) == 1 and len(messages[0]["content"]) < 55000
        calls.append(messages[0]["content"])
        if len(calls) == 1:
            assert "Jules leaves" in calls[0] and "Record 0." not in calls[0]
            return json.dumps({"present": ["Jules"], "location": "Lantern room"})
        if len(calls) == 3:
            raise memory._YieldToNarrator
        return json.dumps({"summary": "The pilot repaired the dock.", "location": "Dock",
                           "present": ["Jules"], "facts_add": ["The dock was repaired."]})

    monkeypatch.setattr(fake, "complete", complete)
    with pytest.raises(memory._YieldToNarrator):
        client.portal.call(memory.update_memory, aid)
    current = client.get(url + "/state").json()
    assert current["state"]["location"] == "Lantern room" and current["state"]["present"] == ["Rina Vale"]
    assert 0 < current["history_progress"][0] < current["history_progress"][1]
    client.portal.call(memory.update_memory, aid)
    assert calls[2] == calls[3] and sum("Record 0." in c for c in calls) == 1
    report = client.get(url + "/memory").json()
    assert report["state"]["backfilled"] and report["state"]["location"] == "Lantern room"
    assert report["state"]["present"] == ["Rina Vale"] and "Jules Vale" in report["state"]["whereabouts"]
    assert report["report"]["total_messages"] == 2676 and report["report"]["dropped_messages"] == 0
    assert len(calls) < 40
    assert "history_progress" not in client.get(url + "/state").json()
    client.put(url + "/state", json={"present": ["Jules Vale"]})
    assert client.get(url + "/state").json()["state"]["present"] == ["Jules Vale"]


def test_evidence_keeps_the_latest_transfer_and_ignores_intentions():
    rows = [Message(id="a", role="ai", content="Nia holds the brass compass."),
            Message(id="b", role="ai", content="Nia handed the brass compass to Leo."),
            Message(id="c", role="user", action_type="do", content="Nia gives the brass compass to me."),
            Message(id="d", role="ai", content="Nia looks at Leo.")]
    evidence = scene_evidence(rows, "Who took the brass compass?")
    assert evidence == [("b", rows[1].content)]
    rows[1].content = "Nia dropped the brass compass into the sea."
    assert scene_evidence(rows, "Where is the brass compass?")[0] == ("b", rows[1].content)


def test_consolidation_keeps_replacement_for_numbered_removal():
    state = memory.apply_state_update({"facts": ["The harbor gate opens at dawn"]},
                                      {"facts_add": ["The harbor gate opens at dusk"], "facts_remove": [1]})
    assert state["facts"] == ["The harbor gate opens at dusk"]


def test_continue_does_not_move_player_when_only_nia_descends():
    previous = {"location": "Lantern room"}
    text = "Nia descends the spiral stairs."
    def update():
        return {"location": "Pier", "scene": "You both reach the pier.", "move_evidence": text,
                "present": ["Nia", "You", "Leo"],
                "positions": {"Nia": "descending spiral stairs, wearing a coat",
                              "You": "descending spiral stairs", "Leo": "kneeling"}}
    changes = update()
    memory._check_continue_location(previous, changes, [Message(role="ai", content=text)])
    assert changes == {"location": "Lantern room", "scene": "", "present": ["Leo"], "positions": {"Leo": "kneeling"}}
    changes = update()
    changes["positions"].pop("You")
    changes["move_evidence"] = "The door swings open to reveal the pier."
    memory._check_continue_location(previous, changes, [Message(role="ai", content=text + " " + changes["move_evidence"])])
    assert changes["location"] == "Lantern room"
    for scene in ([Message(role="ai", content=text + " You follow her outside.")],
                  [Message(role="user", action_type="story", content="We head to the pier together.")]):
        changes = update()
        memory._check_continue_location(previous, changes, scene)
        assert changes["location"] == "Pier" and "You" in changes["positions"]


def test_evidence_for_characters_conditions_and_places():
    source = [Message(role="ai", content="Nia bandaged her leg. The harbor is two miles away.")]
    wrong = {"text": "Nia trusts you", "evidence": "Nia trusts you"}
    valid = {"text": "Nia bandaged her leg", "evidence": "Nia bandaged her leg."}
    update = {"relationships": {"Nia": wrong}, "conditions_add": [valid, wrong],
              "places": {"Harbor": {"text": "five miles away", "evidence": "The harbor is two miles away."}}}
    memory._ground_changes(update, source)
    assert update == {"relationships": {}, "conditions_add": ["Nia bandaged her leg"], "places": {}}


def test_branch_only_prefix_reuses_history_without_search(client, monkeypatch):
    aid = new_adv(client)
    async def search(*args, **kwargs):
        calls.append(True)
        return []
    calls = []
    monkeypatch.setattr(semantic_recall, "hybrid_recall_with_evidence", search)
    monkeypatch.setattr(memory, "RECALL_NEAR_TOKENS", 1)
    async def check():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            assert adv.context_tokens == 122880
            path = []
            for i in range(21):
                row = Message(id=f"p{i}", adventure_id=aid, parent_id=None if not i else f"p{i-1}",
                              role="ai", action_type="continue", seq=i, content=f"Wave {i} breaks.")
                path.append(row)
                session.add(row)
            path[-2].content = "Nia promised to cross the bridge at dawn."
            path[-1].content = "Nia examines the map."
            session.add(Message(id="other", parent_id="p2", adventure_id=aid, seq=22,
                                action_type="continue", role="ai", content="The bridge collapsed."))
            await session.flush()
            session.add(StateSnapshot(adventure_id=aid, message_id="p20", source="auto",
                        state={"present": ["Nia"], "whereabouts": {"Nia": "at the ferry"}}))
            await session.flush()
            branch = await load_path(session, aid, "p20")
            assert branch == path
            assert await load_path(session, "different", "p20") == []
            prefix = await memory.build_context(session, adv, branch, [], [], prefix_only=True)
            assert not calls
            actual = await memory.build_context(session, adv, branch, [], [])
            assert calls and actual.messages[:-1] == prefix.messages[:-1]
            reference = actual.messages[-1]["content"]
            assert "at the ferry" not in reference and "collapsed" not in reference
            assert "Nia promised to cross" in reference and "Earlier scene evidence" in reference
            assert actual.report.used + actual.report.reserve <= adv.context_tokens
    client.portal.call(check)


def test_auto_images_yield_to_interactive_turns_and_explicit_jobs(monkeypatch):
    async def queued():
        return ["auto", "manual"]
    scheduler = GpuScheduler()
    monkeypatch.setattr(images, "_queued_ids", queued)
    monkeypatch.setattr(images, "_auto_images", {"auto": 0.})
    monkeypatch.setattr(images, "gpu", scheduler)
    async def check():
        async with scheduler.interactive():
            assert await images._ready_images() == ["manual"]
        assert await images._ready_images() == ["manual"]
        scheduler.last_interactive -= images.AUTO_QUIET_SECONDS + 1
        assert await images._ready_images() == ["auto", "manual"]
    asyncio.run(check())
