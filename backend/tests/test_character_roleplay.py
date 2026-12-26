"""A targeted encounter is still a normal Say turn, not a knowledge mutation."""
from tests.test_story import new_adv, sse, story


def test_follow_up_action_retains_recent_referent_in_narrator_dispatch(client, fake):
    aid = new_adv(client, opening='Mara sets two brass keys on the table. A stack of papers is on the shelf.')
    url = f'/api/adventures/{aid}'
    assert client.patch(url, json={'track_state': False, 'auto_summarize': False}).is_success
    fake.reply_text = 'The brass keys glint under the lamp. Mara watches you examine them.'
    sse(client.post(url + '/actions', json={'action_type': 'do', 'content': 'I inspect the brass keys.'}))
    result = sse(client.post(url + '/actions', json={'action_type': 'do', 'content': 'I pick them up.'}))[-1]
    assert result['status'] == 'completed'
    sent = fake.calls[-1]
    assert any('I inspect the brass keys.' in item['content'] for item in sent[:-1])
    assert any('The brass keys glint' in item['content'] for item in sent[:-1])
    assert 'Resolve references in the new input from the immediate exchange' in sent[-1]['content']
    assert 'I pick them up.' in sent[-1]['content']
    assert story(client, aid)['path'][-2]['content'] == 'I pick them up.'


def test_addressed_say_uses_delivery_and_the_selected_branch_prompt(client, fake):
    aid = new_adv(client, mode="roleplay", experience="character_roleplay",
                  opening="Mara waits at the harbor; Orin has not arrived.")
    url = f"/api/adventures/{aid}"
    assert client.patch(url, json={"track_state": False, "auto_summarize": False}).is_success
    opening = story(client, aid)["head_id"]
    for profile in ({"name": "Kit", "is_player": True}, {"name": "Mara", "speech_style": "Speaks in short sentences."},
                    {"name": "Orin"}):
        assert client.post(url + "/characters", json=profile).is_success
    assert client.put(url + "/state", json={"present": ["Mara"], "character_memories": {"Mara": ["The night ferry left."]}}).is_success
    state = client.get(url + "/memory").json()["state"]
    for entry in ({"name": "Harbor rules", "keywords": "permit", "content": "Visitors must get a paper pass."},
                  {"name": "Private ledger", "keywords": "moonstone", "content": "The untriggered ledger lists a lost coin."}):
        assert client.post(url + "/world", json=entry).is_success

    sibling = client.post(url + "/actions", json={"action_type": "story", "content": "Kit privately hid a cobalt key in a jar."})
    assert sibling.is_success and sse(sibling)[-1]["message_id"]
    assert client.post(url + "/undo").json()["head_id"] == opening
    fake.reply_text = 'Mara shakes her head. "You will need a paper pass."'
    content = "[to Mara] Can I get a permit?"
    response = client.post(url + "/actions", json={"action_type": "say", "content": content, "expected_head": opening},
                           headers={"Idempotency-Key": "encounter-mara"})
    assert response.is_success, response.text
    assert sse(response)[-1]["status"] == "completed"
    prompt = fake.calls[-1]
    full_prompt = "\n".join(m["content"] for m in prompt)
    assert '> Kit says (to Mara): "Can I get a permit?"' in prompt[-1]["content"]
    assert "Speaks in short sentences." in full_prompt
    assert "Characters: keep distinct voices, relationships and boundaries" in full_prompt
    assert "what they witnessed or were told, never private thoughts" in full_prompt
    assert "leave the player's choices, speech, thoughts and feelings to them" in full_prompt
    assert "Visitors must get a paper pass." in full_prompt
    assert "The untriggered ledger lists a lost coin." not in full_prompt
    assert "cobalt key" not in full_prompt
    saved = story(client, aid)
    assert saved["path"][1]["content"] == content
    assert saved["path"][2]["parent_id"] == saved["path"][1]["id"]
    assert saved["path"][2]["id"] == sse(response)[-1]["message_id"]
    assert client.get(url + "/memory").json()["state"] == state

    # Standard authored delivery markup still works alongside the addressee.
    second = client.post(url + "/actions", json={"action_type": "say", "content": '[to Orin] (quietly) "One ticket, please."',
                                                 "expected_head": saved["head_id"]})
    assert second.is_success, second.text
    assert '> Kit says ([to Orin] (quietly)): "One ticket, please."' in fake.calls[-1][-1]["content"]
