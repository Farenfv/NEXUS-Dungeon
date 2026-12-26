from tests.test_story import new_adv, sse, story

LONG = "The corridor stretches on, lined with dripping stones and faded murals of drowned kings. " * 12  # ~1000 chars


def play(client, adv, n, text="look around"):
    for i in range(n):
        sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": f"{text} {i}"}))
        client.wait_memory()


def mem(client, adv):
    r = client.get(f"/api/adventures/{adv}/memory")
    assert r.status_code == 200, r.text
    return r.json()


def test_state_tracked_after_reply(client, fake):
    adv = new_adv(client, opening="You stand in a field.")
    play(client, adv, 1)
    m = mem(client, adv)
    assert m["state"]["location"] == "Old Mill"
    assert m["state"]["npcs"] == {"Vex": "wary"}  # list-of-dicts normalised
    assert m["state"]["facts"] == ["The mill is haunted"]  # string normalised to list
    # next turn's prompt includes it
    play(client, adv, 1)
    assert "Location: Old Mill" in chr(10).join(m["content"] for m in fake.calls[-1])


def test_user_state_edit_overrides(client, fake):
    adv = new_adv(client, opening="Start.")
    play(client, adv, 1)
    r = client.put(f"/api/adventures/{adv}/state", json={"location": "The Moon", "inventory": ["rope"]})
    assert r.status_code == 200
    m = mem(client, adv)
    assert m["state"]["location"] == "The Moon" and m["state_source"] == "user"


def test_budget_limits_history_and_summaries_kick_in(client, fake):
    fake.reply_text = LONG
    adv = new_adv(client, opening="Start.")
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 2048, "max_tokens": 200, "track_state": False})
    play(client, adv, 8)
    m = mem(client, adv)
    rep = m["report"]
    assert rep["used"] <= rep["budget"], rep
    assert rep["recent_messages"] < rep["total_messages"]
    assert len(m["summaries"]) >= 1
    assert any(s["name"] == "Summaries" for s in rep["sections"])
    # The prompt actually sent next includes a summary
    play(client, adv, 1)
    system = chr(10).join(m["content"] for m in fake.calls[-1])
    assert "Story so far" in system and "SUMMARY" in system


def test_summaries_are_branch_safe(client, fake):
    fake.reply_text = LONG
    adv = new_adv(client, opening="Start.")
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 2048, "max_tokens": 200, "track_state": False})
    play(client, adv, 8)
    assert mem(client, adv)["summaries"]
    # Undo all the way back: the summaries no longer apply to this path.
    for _ in range(8):
        client.post(f"/api/adventures/{adv}/undo")
    m = mem(client, adv)
    path_ids = {n["id"] for n in story(client, adv)["path"]}
    # Only summaries of passages still on this path remain (at most the opening).
    assert all(s["start_id"] in path_ids and s["end_id"] in path_ids for s in m["summaries"])
    assert len(m["summaries"]) <= 1
    assert len(story(client, adv)["path"]) == 1


def test_edit_invalidates_covering_summary(client, fake):
    fake.reply_text = LONG
    adv = new_adv(client, opening="Start.")
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 2048, "max_tokens": 200, "track_state": False})
    play(client, adv, 8)
    s = mem(client, adv)["summaries"][0]
    client.patch(f"/api/adventures/{adv}/messages/{s['start_id']}", json={"content": "Rewritten start."})
    client.wait_memory()
    ids = [x["id"] for x in mem(client, adv)["summaries"]]
    assert s["id"] not in ids


def test_recall_finds_old_detail(client, fake):
    adv = new_adv(client, opening="Start.")
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 2048, "max_tokens": 200, "track_state": False, "auto_summarize": False})
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "story", "content": "Grandmother hid the obsidian key beneath the lighthouse."}))
    fake.reply_text = LONG
    play(client, adv, 6, text="keep walking")
    fake.reply_text = None
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "search for the obsidian key"}))
    system = chr(10).join(m["content"] for m in fake.calls[-1])
    assert "Relevant earlier moments" in system and "obsidian key beneath the lighthouse" in system


def test_search_endpoint(client):
    adv = new_adv(client, opening="A silver fox watches from the hedge.")
    hits = client.get(f"/api/adventures/{adv}/search", params={"q": "silver fo"}).json()
    assert hits and hits[0]["on_path"] and "«" in hits[0]["snippet"]


def test_summary_edit_and_delete(client, fake):
    fake.reply_text = LONG
    adv = new_adv(client, opening="Start.")
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 2048, "max_tokens": 200, "track_state": False})
    play(client, adv, 8)
    s = mem(client, adv)["summaries"][0]
    r = client.patch(f"/api/adventures/{adv}/summaries/{s['id']}", json={"content": "My own summary."})
    assert r.json()["edited"] is True
    assert mem(client, adv)["summaries"][0]["content"] == "My own summary."
    assert client.delete(f"/api/adventures/{adv}/summaries/{s['id']}").json()["ok"]


def test_refresh_endpoint(client, fake):
    adv = new_adv(client, opening="Start.")
    play(client, adv, 1)
    r = client.post(f"/api/adventures/{adv}/memory/refresh")
    assert r.status_code == 200


def test_prompt_prefix_is_stable_and_background_shares_it(client, fake):
    """KV-cache friendliness: per-turn material lives in the final turn, the
    system prompt doesn't change between turns, and background jobs reuse
    the story prompt as their prefix with the same num_ctx."""
    adv = new_adv(client, opening="Start.", plot_essentials="Moon is green.")
    client.post(f"/api/adventures/{adv}/world", json={"name": "Mill", "content": "A mill.", "always_on": True})
    play(client, adv, 2)
    t1, t2 = fake.calls[-2], fake.calls[-1]
    assert t1[0] == t2[0]  # identical system prompt across turns
    assert "Location: Old Mill" not in t2[0]["content"] and "A mill." not in t2[0]["content"]
    assert "Location: Old Mill" in t2[-1]["content"] and "A mill." in t2[-1]["content"]
    # turn 2's prompt starts with everything turn 1 had except turn 1's final message
    assert t2[: len(t1) - 1] == t1[:-1]
    # state extraction after turn 2 = turn-3 prefix + task
    state_call = fake.background[-1]
    assert "bookkeeping task" in state_call[-1]["content"]
    assert state_call[0] == t2[0]
    assert {c for c in fake.ctx_seen} == {122880}  # one num_ctx everywhere


def test_window_start_moves_in_steps(client, fake):
    from app.memory import _anchor_start

    class M:
        def __init__(self, n):
            self.content = "x" * n

    path = [M(350) for _ in range(200)]  # ~104 tokens each
    room = 5000
    starts = []
    for n in range(60, 200):
        p = path[:n]
        # minimal start that fits `room`
        s, acc = n, 0
        while s > 0 and acc + 104 <= room:
            acc += 104
            s -= 1
        starts.append(_anchor_start(p, s, max(0, n - 4), room))
    assert len(set(starts)) < len(starts) / 5  # moves rarely
    assert all(b >= a for a, b in zip(starts, starts[1:]))  # never backwards
