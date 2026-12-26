from app.models import Character, Message, Adventure
from app.prompting import people_section
from app import memory
from app.db import SessionLocal
from tests.test_story import new_adv


def test_player_pin_survives_tracker_churn():
    person = Character(name="Ivo", is_player=False, memories="Ivo lost his compass", card_extra={})
    state = {"character_memories": {"Ivo": [f"Bell {i}" for i in range(12)] + ["Bell 11", "Ivo lost his compass"]}}
    text = people_section([person], state, "Ivo looks up")
    assert text.count("Ivo lost his compass") == 1
    assert text.count("Bell 11") == 1
    assert "Bell 4" in text


def test_recent_scene_tracks_branch_and_preserves_prefix(client):
    aid = new_adv(client, track_state=False, auto_summarize=False)
    async def check():
        async with SessionLocal() as db:
            adv = await db.get(Adventure, aid)
            rows = [Message(id=str(i), adventure_id=aid, seq=i, action_type="continue", role="ai",
                            content=f"Bell {i} rings.") for i in range(18)]
            rows[-1].content = "Mara places the compass in Ivo's coat."
            rows.append(Message(id="question", adventure_id=aid, seq=18, action_type="say",
                                role="user", content="Who has it?"))
            full = await memory.build_context(db, adv, rows, [], [])
            fast = await memory.build_context(db, adv, rows, [], [], inspect_context=False)
            assert fast.messages == full.messages
            assert full.report.fits
            assert "Ivo's coat" in fast.messages[-1]["content"]
            rows[-2].content = "Mara puts the compass in the vault."
            other = await memory.build_context(db, adv, rows, [], [])
            assert "vault" in other.messages[-1]["content"]
            assert all("Ivo's coat" not in m["content"] for m in other.messages)
    client.portal.call(check)
