"""Ask Narrator: answers from the current branch and never changes the story."""
import sqlite3

from app.db import DB_PATH
from tests.test_story import new_adv, sse, story


def _counts():
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        return {t: con.execute(f"select count(*) from {t}").fetchone()[0]
                for t in ("messages", "state_snapshots", "summaries", "characters", "turns")}
    finally:
        con.close()


def test_ask_answers_without_advancing_or_saving(client, fake):
    adv = new_adv(client, opening="Mira wears a red linen shirt and holds a cobalt key.")
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "look at Mira"}))
    client.wait_memory()
    client.post(f"/api/adventures/{adv}/canon", json={"head_id": story(client, adv)["head_id"],
                                                     "passage_id": story(client, adv)["head_id"],
                                                     "text": "Mira's shirt is red."})
    before_story, before = story(client, adv), _counts()
    fake.reply_text = "Her shirt is red linen (established). Why she carries the key is not established."
    events = sse(client.post(f"/api/adventures/{adv}/ask", json={"question": "What color is Mira's shirt?"}))
    assert events[-1]["type"] == "done"
    assert events[-1]["answer"].startswith("Her shirt is red linen")
    client.wait_memory()
    assert story(client, adv) == before_story
    assert _counts() == before
    prompt = fake.calls[-1]
    task = prompt[-1]["content"]
    assert "Question: What color is Mira's shirt?" in task and "Do not continue the story" in task
    assert "Mira's shirt is red." in task  # player canon reaches the answer
    assert "(Narrator:" not in task and "(Pacing:" not in task
    assert any("red linen shirt" in m["content"] for m in prompt[:-1])  # branch history is the prefix


def test_ask_uses_the_requested_branch(client, fake):
    adv = new_adv(client, opening="A fork in the road.")
    fake.reply_text = "You go left toward the mill."
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "go left"}))
    left = story(client, adv)["head_id"]
    client.post(f"/api/adventures/{adv}/undo")
    fake.reply_text = "You go right toward the sea."
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "go right"}))
    client.wait_memory()
    fake.reply_text = "Answer."
    sse(client.post(f"/api/adventures/{adv}/ask", json={"question": "Where am I?", "head_id": left}))
    history = " ".join(m["content"] for m in fake.calls[-1])
    assert "toward the mill" in history and "toward the sea" not in history


def test_ask_rejects_unknown_passage(client, fake):
    adv = new_adv(client, opening="Rain.")
    r = client.post(f"/api/adventures/{adv}/ask", json={"question": "What now?", "head_id": "nope"})
    assert r.status_code == 404
