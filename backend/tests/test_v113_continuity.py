"""Continuity at the real narration and background-provider boundaries."""

from tests.test_story import new_adv, sse, story


def _adventure(client, *, track_state=False):
    aid = new_adv(client, opening="You sit at the quay with Mara.")
    root = f"/api/adventures/{aid}"
    assert client.patch(root, json={"track_state": track_state, "auto_summarize": False}).is_success
    return root


def _turn(client, root, action, text=""):
    result = sse(client.post(root + "/actions", json={"action_type": action, "content": text}))
    assert result[-1]["type"] == "done", result
    return result[-1]["message_id"]


def test_do_preserves_completed_attempted_and_desired_clauses_at_dispatch(client, fake):
    root = _adventure(client)
    text = "I put my own cup down. I try to open the locked hatch. I want to see what's inside."
    _turn(client, root, "do", text)
    prompt = fake.calls[-1]
    assert f"> Do: {text}" in prompt[-1]["content"]
    assert "Accept completed, unopposed actions" in prompt[0]["content"]
    assert "a wish or plan is not an action" in prompt[0]["content"]
    assert "resolve an attempt without guaranteeing success" in prompt[0]["content"]
    assert story(client, root.rsplit("/", 1)[-1])["path"][-2]["content"] == text


def test_say_answers_before_other_beats_at_dispatch(client, fake):
    root = _adventure(client)
    _turn(client, root, "say", '(quietly) Mara, when does the ferry leave?')
    final = fake.calls[-1][-1]["content"]
    assert '> You say (quietly): "Mara, when does the ferry leave?"' in final
    assert "Address the player's actual question or remark first" in final
    assert "show a meaningful refusal, uncertainty, or silence" in final
    assert "no cutaway" in final


def test_story_clock_and_schedules_reach_only_their_narration_branch(client, fake):
    root = _adventure(client, track_state=True)
    updates = (
        ("The bell strikes ten. The last ferry leaves at noon.", "midmorning, twenty minutes after arrival", "last ferry at noon"),
        ("A long wait takes you into the afternoon. The last ferry leaves at dusk.", "late afternoon", "last ferry at dusk"),
    )
    branches = []
    for index, (prose, clock, schedule) in enumerate(updates):
        fake.reply_text = prose
        fake.state_reply = {"time": clock, "schedules": {"Ferry": schedule}}
        before = len(fake.background)
        if index == 0:
            head = _turn(client, root, "say", "Mara, when does the ferry leave?")
        else:
            result = sse(client.post(root + "/retry"))
            assert result[-1]["type"] == "done", result
            head = result[-1]["message_id"]
        client.wait_memory()
        assert len(fake.background) == before + 1
        branches.append((head, clock, schedule))

    assert client.patch(root, json={"track_state": False}).is_success
    for index, (head, clock, schedule) in enumerate(branches):
        assert client.post(root + "/select", json={"message_id": head}).is_success
        inspected = client.get(root + "/memory").json()
        assert inspected["state_message_id"] == head and inspected["state_source"] == "auto"
        assert inspected["state"]["schedules"] == {"Ferry": schedule}
        _turn(client, root, "say", "Mara, how long until the ferry?")
        prompt = fake.calls[-1]
        assert f"Time: {clock}" in prompt[-1]["content"]
        assert f"Ferry — {schedule}" in prompt[-1]["content"]
        assert branches[1 - index][2] not in "\n".join(m["content"] for m in prompt)
        assert schedule not in prompt[0]["content"]

    extraction = fake.background[-1][-1]["content"]
    assert "ordinary time" in extraction and "never invent an exact time" in extraction
    assert '"schedules"' in extraction


def test_new_snapshot_does_not_move_old_physical_state_into_new_scene(client, fake):
    root = _adventure(client, track_state=True)
    fake.reply_text = "At noon, you and Mara sit in the ferry cabin. She holds the oar."
    fake.state_reply = {"location": "Ferry cabin", "scene": "Seated with Mara", "time": "noon",
                        "present": ["Mara"], "positions": {"Mara": "seated with the oar", "You": "on the bench"},
                        "mood": "sleepy", "pacing": "quiet"}
    _turn(client, root, "do", "wait aboard")
    client.wait_memory()
    fake.reply_text = "The boat lands; Mara stays behind. You step ashore alone."
    fake.state_reply = {"location": "Breakwater", "scene": "", "time": "", "present": [],
                        "positions": {"Mara": "seated with the oar", "You": "standing on wet stone"}}
    head = _turn(client, root, "do", "step ashore alone")
    client.wait_memory()
    assert client.patch(root, json={"track_state": False}).is_success
    saved = client.get(root + "/memory").json()
    assert saved["state_message_id"] == head
    assert saved["state"]["positions"] == {"You": "standing on wet stone"}
    assert saved["state"]["scene"] == saved["state"]["time"] == saved["state"]["pacing"] == ""

    _turn(client, root, "do", "look along the breakwater")
    final = fake.calls[-1][-1]["content"]
    assert "Location: Breakwater" in final and "You — standing on wet stone" in final
    assert "seated with the oar" not in final and "Seated with Mara" not in final
    assert "Time: noon" not in final and "Mood: sleepy" not in final


def test_departure_cannot_restore_an_old_whereabouts_from_before_a_return():
    from app.memory import apply_state_update

    before = {"whereabouts": {"Mara": "visiting the observatory"}}
    returned = apply_state_update(before, {"present": ["Mara"]})
    left_again = apply_state_update(returned, {"present": []})
    assert "Mara" not in left_again["whereabouts"]


def test_full_schedule_map_keeps_new_entries_and_expires_only_named_schedule():
    from app.memory import apply_state_update, relevant_state

    state = apply_state_update({}, {"schedules": {f"Appointment {i}": "at noon" for i in range(16)}})
    state = apply_state_update(state, {"schedules": {"Ferry": "at dusk"}})
    assert len(state["schedules"]) == 16
    assert relevant_state(state, "The ferry awaits.")["schedules"] == {"Ferry": "at dusk"}
    expired = apply_state_update(state, {"schedules": {"ferry": None}})
    assert len(expired["schedules"]) == 15 and "Ferry" not in expired["schedules"]


def test_npc_knowledge_and_relationships_require_existing_passages_for_structured_evidence(client, fake):
    root = _adventure(client, track_state=True)
    for name in ("Mara", "Bran"):
        assert client.post(root + "/characters", json={"name": name}).is_success
    told = "Mara hears you describe the hidden spring."
    forged = "Bran overhears every word from the pier."
    fake.reply_text = f"{told} She thanks you for trusting her. Bran is nowhere near the quay."
    fake.state_reply = {"present": ["Mara"], "characters": [
        {"name": "Mara", "memory": {"text": "Was told about the hidden spring", "evidence": told}},
        {"name": "Bran", "memory": {"text": "Knows the spring is hidden", "evidence": forged}},
    ], "relationships": {
        "Mara": {"text": "Grateful you confided in her", "evidence": "She thanks you for trusting her."},
        "Bran": {"text": "Now a trusted confidant", "evidence": forged},
    }}
    _turn(client, root, "say", "Mara, the spring is behind the rocks.")
    client.wait_memory()
    saved = client.get(root + "/memory").json()["state"]
    assert saved["character_memories"] == {"Mara": ["Was told about the hidden spring"]}
    assert saved["relationships"] == {"Mara": "Grateful you confided in her"}
    assert client.patch(root, json={"track_state": False}).is_success
    _turn(client, root, "say", "Mara and Bran, what do you remember?")
    prompt = fake.calls[-1]
    assert "Remembers: Was told about the hidden spring" in prompt[-1]["content"]
    assert "Relationship: Grateful you confided in her" in prompt[-1]["content"]
    assert "Now a trusted confidant" not in prompt[-1]["content"]
    assert "recalled excerpts and private goals do not confer knowledge" in prompt[-1]["content"]


def test_current_clothing_is_not_part_of_stable_appearance_at_dispatch(client, fake):
    root = _adventure(client, track_state=True)
    assert client.post(root + "/characters", json={"name": "Mara", "appearance": "freckles and a grey braid"}).is_success
    fake.reply_text = "Mara exchanges her oilskin for a blue apron and sets the oar on the dock."
    fake.state_reply = {"present": ["Mara"], "positions": {"Mara": "standing in a blue apron"},
                        "conditions_add": ["Mara's cuffs are wet"], "pacing": "quiet"}
    _turn(client, root, "do", "watch Mara put the oar down")
    client.wait_memory()
    assert "stable features only" in fake.background[-1][-1]["content"]
    assert "not clothing, held objects, or temporary conditions" in fake.background[-1][-1]["content"]
    assert client.patch(root, json={"track_state": False}).is_success
    _turn(client, root, "continue")
    system = fake.calls[-1][0]["content"]
    final = fake.calls[-1][-1]["content"]
    assert "freckles and a grey braid" in system and "blue apron" not in system
    assert "Mara — standing in a blue apron" in final and "Mara's cuffs are wet" in final
    assert "continuity of identity does not mean continuity of outfit" in system
    assert "initiative on- or off-screen according to their goals, routines and elapsed time" in system
    assert "quiet beats and settled outcomes don't need a new crisis" in system.casefold()


def test_short_repeated_backdrop_reaches_dispatch_as_context_to_leave_implicit(client, fake):
    root = _adventure(client)
    for i, prose in enumerate(("The bloodied dashboard glistens.", "Light strikes a bloodied dashboard.",
                               "Dust settles on that bloodied dashboard.")):
        fake.reply_text = prose
        _turn(client, root, "story", f"Beat {i} passes.")
    _turn(client, root, "do", "Set the satchel beside my boot.")
    final = fake.calls[-1][-1]['content']
    assert '(Variety:' in final and '"bloodied dashboard"' in final
    assert 'Leave unchanged details implicit' in final
    assert 'Start after completed actions' in fake.calls[-1][0]['content']
