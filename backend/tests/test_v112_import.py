"""v1.1.2: AI Dungeon import integrity, card classification, repair, and opening-turn recall."""
import json

from app import aidungeon
from tests.test_story import story

MD = """# Forgotten Villain

You are Re, once the terror of kingdoms. Then you notice the girl.

**You say**

> You say "Where am I?"


The girl blinks. "You're in the woods," she says. "You're Re. The Demon King Re."

**You say**

> You say "Do I know you?"


"Oh, you don't remember me? That's unfortunate," Ria says.

**You do**

> You You draw your sword.


Ria laughs. "Put that away."

---
"""
CARDS = [
    {"title": "Ria", "type": "character", "keys": "golden hair, little girl, roommate", "value": "Young girl with golden hair.",
     "description": ""},
    {"title": "Caitlin Chen (Prime Minister)", "type": "character", "keys": "prime minister", "value": "Leads the country.",
     "description": ""},
    {"title": "Re (You/Protagonist)", "type": "character", "keys": "Re, demon king", "value": "Former Demon King.", "description": ""},
    {"title": "Nexus Academy", "type": "location", "keys": "academy", "value": "A school for the gifted.", "description": ""},
]
SCENARIO = {"title": "Forgotten Villain", "memory": "Re was sealed in the void for centuries.",
            "authorsNote": "Dry humour, short sentences.", "instructions": "Ria never reveals who sent her."}


def _parse(client, name, data, base=""):
    r = client.post("/api/aidungeon/parse", files={"file": (name, data)}, data={"base": base})
    assert r.status_code == 200, r.text
    d = r.json()
    d.pop("placeholders", None)
    return d


def _import(client):
    d = _parse(client, "forgotten-villain.md", MD.encode())
    d = _parse(client, "story-cards.json", json.dumps(CARDS).encode(), json.dumps(d))
    for name, text in (("plot_essentials.txt", SCENARIO["memory"]), ("authors_note.txt", SCENARIO["authorsNote"]),
                       ("ai_instructions.txt", SCENARIO["instructions"])):
        d = _parse(client, name, text.encode(), json.dumps(d))
    r = client.post("/api/aidungeon/save", json={"draft": d, "authorization": "personal", "play": True})
    assert r.status_code == 200, r.text
    return r.json()["adventure"]["id"]


def test_import_is_clean_native_history_with_mapped_fields(client, fake):
    aid = _import(client)
    path = story(client, aid)["path"]
    kinds = [(m["role"], m["action_type"], m["content"]) for m in path]
    assert kinds[1] == ("user", "say", "Where am I?") and kinds[3] == ("user", "say", "Do I know you?")
    assert kinds[5] == ("user", "do", "You draw your sword.")  # doubled prefix removed, not the action
    text = "\n".join(m["content"] for m in path)
    assert "**You say**" not in text and "**You do**" not in text and "# Forgotten" not in text
    assert not text.rstrip().endswith("---") and all(m["content"].strip() for m in path)
    assert path[0]["content"].startswith("You are Re")
    adv = client.get(f"/api/adventures/{aid}").json()
    assert adv["plot_essentials"].startswith("Re was sealed") and adv["authors_note"] == "Dry humour, short sentences."
    assert "Ria never reveals who sent her." in adv["system_prompt"]
    chars = {c["name"]: c for c in client.get(f"/api/adventures/{aid}/characters").json()}
    world = [w["name"] for w in client.get(f"/api/adventures/{aid}/world").json()]
    assert set(chars) == {"Ria", "Caitlin Chen", "Re"} and chars["Re"]["is_player"]
    assert chars["Caitlin Chen"]["story_role"] == "Prime Minister"
    assert world == ["Nexus Academy"]  # character cards are not duplicated as World entries
    # The fields actually reach the narrator.
    sse_body = {"action_type": "do", "content": "I walk toward the academy"}
    client.post(f"/api/adventures/{aid}/actions", json=sse_body).read()
    sent = "\n".join(m["content"] for m in fake.calls[-1])
    for needle in ("Re was sealed in the void", "Dry humour, short sentences.", "Ria never reveals who sent her.",
                   "Young girl with golden hair.", "A school for the gifted."):
        assert needle in sent, needle


def test_first_question_is_recalled_exactly_even_when_far_away(client, fake):
    aid = _import(client)
    client.patch(f"/api/adventures/{aid}", json={"context_tokens": 4096, "max_tokens": 120})
    fake.reply_text = "The corridor stretches on, lined with dripping stones and murals of drowned kings. " * 10
    for i in range(16):  # push the opening far outside the verbatim window
        client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": f"walk on {i}"}).read()
        client.wait_memory()
    fake.reply_text = None
    client.post(f"/api/adventures/{aid}/actions", json={"action_type": "say",
                                                        "content": "Do you remember the first question I ever asked you?"}).read()
    sent = "\n".join(m["content"] for m in fake.calls[-1])
    assert "Player's 1st turn of the whole story" in sent and "Where am I?" in sent, sent[-3000:]
    assert "Player's 2nd turn" in sent and "1st question they ever asked" in sent and "Do I know you?" in sent
    assert "a character knows an event only if they were present or were told" in sent


def test_ordinary_turns_do_not_get_opening_recall(client, fake):
    aid = _import(client)
    client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "look around"}).read()
    assert "turn of the whole story (exact)" not in "\n".join(m["content"] for m in fake.calls[-1])


def test_repair_fixes_old_import_and_keeps_later_play(client, fake):
    aid = _import(client)
    adv = client.get(f"/api/adventures/{aid}").json()
    # Recreate a v1.1.1 import: artifacts in history, character cards in World, no characters.
    from app.db import SessionLocal
    from app.models import Character, Message, WorldEntry
    from sqlalchemy import delete, select

    async def damage():
        async with SessionLocal() as s:
            rows = (await s.execute(select(Message).where(Message.adventure_id == aid).order_by(Message.seq))).scalars().all()
            rows[0].content += "\n\n**You say**"
            rows[1].action_type, rows[1].content = "do", 'You say "Where am I?"'
            rows[5].content = "You You draw your sword."
            await s.execute(delete(Character).where(Character.adventure_id == aid))
            s.add(WorldEntry(adventure_id=aid, name="Ria", kind="lore", content="Young girl with golden hair.",
                             keywords="golden hair, little girl", always_on=False))
            await s.commit()
    client.portal.call(damage)
    client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "I keep playing"}).read()
    client.wait_memory()
    before = story(client, aid)["path"]
    r = client.post(f"/api/adventures/{aid}/aidungeon-repair")
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["messages_fixed"] == 3 and report["cards_moved"] == 1
    after = story(client, aid)["path"]
    assert [m["id"] for m in after] == [m["id"] for m in before]  # same passages, same ids, later play kept
    assert after[1]["action_type"] == "say" and after[1]["content"] == "Where am I?"
    assert "**You say**" not in after[0]["content"] and after[5]["content"] == "You draw your sword."
    assert after[-2]["content"] == "I keep playing"
    assert "Ria" in [c["name"] for c in client.get(f"/api/adventures/{aid}/characters").json()]
    assert "Ria" not in [w["name"] for w in client.get(f"/api/adventures/{aid}/world").json()]
    assert client.post(f"/api/adventures/{aid}/aidungeon-repair").json()["messages_fixed"] == 0  # idempotent
    assert adv["title"] == client.get(f"/api/adventures/{aid}").json()["title"]


def test_normalize_keeps_legitimate_text():
    assert aidungeon.normalize_player_turn("do", "You say \"Hello\" and wave") == ("do", "You say \"Hello\" and wave")
    assert aidungeon.normalize_player_turn("story", "> You You") == ("story", "You You")
    assert aidungeon.clean_narration("Bold **move**.\n\n---\n\nNext.") == "Bold **move**.\n\n---\n\nNext."


def test_markdown_sections_for_plot_essentials_and_notes(client):
    md = ("# Tale\n\n## Plot Essentials\nThe moon is red.\n\n## Author's Note\nGothic tone.\n\n"
          "## AI Instructions\nNever rush.\n\n## Story\nYou wake in a crypt.\n\n**You do**\n\n> You stand up.\n\nDust falls.\n")
    d = _parse(client, "tale.md", md.encode())
    assert (d["plot_essentials"], d["authors_note"], d["instructions"]) == ("The moon is red.", "Gothic tone.", "Never rush.")
    assert d["history"][0]["content"] == "You wake in a crypt." and d["history"][1]["content"] == "You stand up."


def test_ask_narrator_gets_the_opening_record_for_its_question(client, fake, monkeypatch):
    aid = _import(client)
    client.patch(f"/api/adventures/{aid}", json={"context_tokens": 4096, "max_tokens": 120})
    fake.reply_text = "The corridor stretches on, lined with dripping stones and murals of drowned kings. " * 10
    for i in range(16):
        client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": f"walk on {i}"}).read()
        client.wait_memory()
    seen = []
    original = fake.chat_events if hasattr(fake, "chat_events") else None

    async def capture(messages, model, **kwargs):
        seen.append(messages)
        from app.adapters.base import ChatEvent
        yield ChatEvent(text="Where am I?")
        yield ChatEvent(done=True, finish_reason="stop")
    monkeypatch.setattr(fake, "chat_events", capture, raising=False)
    r = client.post(f"/api/adventures/{aid}/ask", json={"question": "What was the first question I asked Ria?"})
    assert r.status_code == 200
    r.read()
    sent = "\n".join(m["content"] for m in seen[-1])
    assert "Player's 1st turn of the whole story" in sent and "Where am I?" in sent


def test_native_adventure_recalls_its_first_question_too(client, fake):
    from tests.test_story import new_adv
    aid = new_adv(client, opening="You wake in a lighthouse. A keeper named Oren is watching you.")
    client.patch(f"/api/adventures/{aid}", json={"context_tokens": 4096, "max_tokens": 120})
    client.post(f"/api/adventures/{aid}/actions", json={"action_type": "say", "content": "Who lit the lamp?"}).read()
    fake.reply_text = "Waves break against the rocks below while gulls wheel through the grey and endless sky. " * 10
    for i in range(16):
        client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": f"climb {i}"}).read()
        client.wait_memory()
    fake.reply_text = None
    client.post(f"/api/adventures/{aid}/actions", json={"action_type": "say", "content": "Oren, do you remember my first question?"}).read()
    sent = "\n".join(m["content"] for m in fake.calls[-1])
    assert "1st question they ever asked" in sent and "Who lit the lamp?" in sent
