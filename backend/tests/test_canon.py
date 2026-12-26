from tests.test_story import new_adv, sse, story


FACT = "Ash is carrying the cobalt key."


def action(client, aid, mode="continue", content=""):
    events = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": mode, "content": content}))
    assert events[-1]["type"] == "done" and events[-1]["message_id"]
    return events[-1]["message_id"]


def retry(client, aid):
    events = sse(client.post(f"/api/adventures/{aid}/retry"))
    assert events[-1]["type"] == "done" and events[-1]["message_id"]
    return events[-1]["message_id"]


def save(client, aid, head, source, text=FACT):
    return client.post(f"/api/adventures/{aid}/canon", json={
        "head_id": head, "passage_id": source, "text": text,
    })


def saved(client, aid):
    response = client.get(f"/api/adventures/{aid}/canon")
    assert response.is_success, response.text
    return response.json()["corrections"]


def test_correction_is_used_even_on_ai_only_retry_but_not_on_an_existing_sibling(client, fake):
    aid = new_adv(client, opening="Mira waits by the blue gate.")
    opening = story(client, aid)["path"][0]["id"]
    old_sibling = action(client, aid)
    wrong = retry(client, aid)
    result = save(client, aid, wrong, opening)
    assert result.is_success, result.text
    items = saved(client, aid)
    assert len(items) == 1 and items[0]["anchor_id"] == wrong
    assert items[0]["excerpt"] == "Mira waits by the blue gate."
    newest = retry(client, aid)
    prompt = fake.calls[-1]
    assert FACT in prompt[-1]["content"] and "Player-confirmed canon" in prompt[-1]["content"]
    assert FACT not in prompt[0]["content"]  # don't churn the cached prefix
    assert saved(client, aid)[0]["anchor_id"] == newest
    selected = client.post(f"/api/adventures/{aid}/select", json={"message_id": old_sibling})
    assert selected.is_success
    assert saved(client, aid) == []
    action(client, aid)
    assert all(FACT not in row["content"] for row in fake.calls[-1])


def test_explicit_facts_round_trip_with_fork_and_full_archive(client, fake):
    aid = new_adv(client, opening="At the blue gate.")
    opening = story(client, aid)["path"][0]["id"]
    assert save(client, aid, opening, opening).is_success
    action(client, aid)
    forked = client.post(f"/api/adventures/{aid}/fork")
    assert forked.is_success, forked.text
    fork = forked.json()["id"]
    archive = client.get(f"/api/adventures/{aid}/export?format=json")
    imported = client.post("/api/adventures/import", files={"file": ("a.json", archive.content, "application/json")})
    assert imported.is_success, imported.text
    for other in [fork, imported.json()["id"]]:
        assert saved(client, other)[0]["text"] == FACT
        assert saved(client, other)[0]["anchor_id"] != opening
        client.wait_memory()
        action(client, other)
        assert FACT in fake.calls[-1][-1]["content"]


def test_correction_rejects_a_stale_head_and_can_be_removed(client, fake):
    aid = new_adv(client, opening="At the blue gate.")
    opening = story(client, aid)["path"][0]["id"]
    head = action(client, aid)
    assert save(client, aid, opening, opening).status_code == 409
    assert save(client, aid, head, opening, "  ").status_code == 422
    assert saved(client, aid) == []
    added = save(client, aid, head, opening).json()
    assert added["text"] == FACT
    assert client.delete(f"/api/adventures/{aid}/canon/{added['id']}", params={"head_id": opening}).status_code == 409
    assert client.delete(f"/api/adventures/{aid}/canon/{added['id']}", params={"head_id": head}).is_success
    assert saved(client, aid) == []
    action(client, aid)
    assert FACT not in fake.calls[-1][-1]["content"]


def test_canon_kept_under_prompt_pressure_and_reported_as_its_own_source(client, fake):
    aid = new_adv(client, opening="At the gate. " * 160, plot_essentials="Rain falls steadily. " * 500)
    head = story(client, aid)["head_id"]
    response = save(client, aid, head, head)
    assert response.is_success
    assert client.patch(f"/api/adventures/{aid}", json={"context_tokens": 2048, "max_tokens": 160}).is_success
    preview = client.get(f"/api/adventures/{aid}/memory")
    assert preview.is_success, preview.text
    report = preview.json()["report"]
    section = next(section for section in report["sections"] if section["name"] == "Player-confirmed canon")
    assert section["status"] == "included"
    assert section["source_ids"] == [response.json()["id"]]
    action(client, aid, "do", "open the door")
    assert FACT in fake.calls[-1][-1]["content"]
