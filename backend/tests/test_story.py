import json


def sse(resp):
    events = []
    for block in resp.text.split("\n\n"):
        block = block.strip()
        if block.startswith("data:"):
            events.append(json.loads(block[5:].strip()))
    return events


def new_adv(client, **kw):
    r = client.post("/api/adventures", json={"title": "T", **kw})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def story(client, adv):
    return client.get(f"/api/adventures/{adv}/story").json()


def contents(client, adv):
    return [n["content"] for n in story(client, adv)["path"]]


def test_action_creates_user_and_ai_turn(client):
    adv = new_adv(client, opening="You stand at a door.")
    ev = sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "open the door"}))
    assert ev[0]["type"] == "user_message"
    assert ev[-1]["type"] == "done" and ev[-1]["message_id"]
    assert contents(client, adv) == ["You stand at a door.", "open the door", "Reply 1 from the narrator."]


def test_retry_makes_sibling_and_select_switches(client):
    adv = new_adv(client)
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "look"}))
    sse(client.post(f"/api/adventures/{adv}/retry"))
    s = story(client, adv)
    last = s["path"][-1]
    assert last["content"] == "Reply 2 from the narrator."
    assert len(last["sibling_ids"]) == 2 and last["sibling_index"] == 1
    # switch back to the first reply
    s = client.post(f"/api/adventures/{adv}/select", json={"message_id": last["sibling_ids"][0]}).json()
    assert s["path"][-1]["content"] == "Reply 1 from the narrator."


def test_undo_redo_whole_turn(client):
    adv = new_adv(client, opening="Start.")
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "say", "content": "hello"}))
    s = client.post(f"/api/adventures/{adv}/undo").json()
    assert [n["content"] for n in s["path"]] == ["Start."]
    assert s["can_redo"] is True
    s = client.post(f"/api/adventures/{adv}/redo").json()
    assert [n["content"] for n in s["path"]] == ["Start.", "hello", "Reply 1 from the narrator."]


def test_new_action_after_undo_branches(client):
    adv = new_adv(client, opening="Start.")
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "go left"}))
    client.post(f"/api/adventures/{adv}/undo")
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "go right"}))
    s = story(client, adv)
    user_node = s["path"][1]
    assert user_node["content"] == "go right" and len(user_node["sibling_ids"]) == 2


def test_edit_and_delete(client):
    adv = new_adv(client, opening="Start.")
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "jump"}))
    ai = story(client, adv)["path"][-1]
    s = client.patch(f"/api/adventures/{adv}/messages/{ai['id']}", json={"content": "Edited."}).json()
    assert s["path"][-1]["content"] == "Edited."
    user = s["path"][1]
    s = client.delete(f"/api/adventures/{adv}/messages/{user['id']}").json()
    assert [n["content"] for n in s["path"]] == ["Start."]


def test_continue_and_prompt_includes_lore(client, fake):
    adv = new_adv(client, mode="roleplay", plot_essentials="The moon is green.", authors_note="Be spooky.")
    client.post(f"/api/adventures/{adv}/characters", json={"name": "Vex", "personality": "sly"})
    client.post(f"/api/adventures/{adv}/world", json={"name": "Old Mill", "kind": "location", "content": "A ruined mill.", "keywords": "mill"})
    client.post(f"/api/adventures/{adv}/world", json={"name": "Hidden", "content": "Should not appear.", "keywords": "zzz"})
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "walk to the mill"}))
    system = chr(10).join(m["content"] for m in fake.calls[-1])
    assert "The moon is green." in system and "Vex" in system and "A ruined mill." in system
    assert "Should not appear." not in system
    assert any("Author's note: Be spooky." in m["content"] for m in fake.calls[-1])
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "continue"}))
    last = fake.calls[-1][-1]
    assert last["role"] == "user" and "[End of reference]\n\nContinue." in last["content"] and "Be spooky." in last["content"]
    assert len(story(client, adv)["path"]) == 3


def test_scenario_start_and_fork(client):
    scenarios = client.get("/api/scenarios").json()
    assert any(s["builtin"] for s in scenarios)
    sc = next(s for s in scenarios if s["id"] == "builtin-tea-house")
    adv = client.post(f"/api/scenarios/{sc['id']}/start", json={}).json()
    assert adv["mode"] == "roleplay"
    assert len(client.get(f"/api/adventures/{adv['id']}/characters").json()) == 2
    assert contents(client, adv["id"])[0].startswith("Rain drums")
    fork = client.post(f"/api/adventures/{adv['id']}/fork").json()
    assert contents(client, fork["id"]) == contents(client, adv["id"])
    saved = client.post(f"/api/adventures/{adv['id']}/save-as-scenario").json()
    assert saved["builtin"] is False and len(saved["characters"]) == 2


def test_default_model_setting(client, fake):
    assert client.get("/api/settings").json()["default_model"] == ""
    client.put("/api/settings", json={"default_model": "fake-model"})
    assert client.get("/api/settings").json()["default_model"] == "fake-model"
    # a default that isn't installed is ignored in favour of an installed model
    client.put("/api/settings", json={"default_model": "not-installed"})
    adv = new_adv(client)
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "continue"}))
    assert story(client, adv)["path"]
    client.put("/api/settings", json={"default_model": ""})
