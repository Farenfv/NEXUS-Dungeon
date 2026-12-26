"""Remember at the real HTTP, durable story, and model-dispatch boundaries."""
import json

from tests.test_ask_observation import install_reply
from tests.test_story import new_adv, sse, story


def _create(client, opening):
    aid = new_adv(client, opening=opening)
    root = f"/api/adventures/{aid}"
    assert client.patch(root, json={"track_state": False, "auto_summarize": False,
                                    "plot_essentials": "Keep the tide chart dry."}).is_success
    return aid, root, story(client, aid)["head_id"]


def _turn(client, root, content):
    event = sse(client.post(root + "/actions", json={"action_type": "do", "content": content}))[-1]
    assert event["type"] == "done", event
    return event["message_id"]


def _pin(client, root, head, source, **kwargs):
    response = client.post(root + "/remember", json={"head_id": head, "passage_id": source, **kwargs})
    assert response.status_code == 201, response.text
    return response.json()


def _listed(client, root):
    response = client.get(root + "/remember")
    assert response.is_success, response.text
    return response.json()["items"]


def test_legacy_ui_write_exposes_the_loss_point(client, fake):
    excerpt = 'Mara whispers, “The cobalt key opens the ferry locker.”'
    _, root, _ = _create(client, excerpt)
    # Exact payload computed by GameView.remember before integration.
    assert client.patch(root, json={"plot_essentials": "Keep the tide chart dry.\n- " + excerpt}).is_success
    _turn(client, root, "Count the gulls.")
    system = fake.calls[-1][0]["content"]
    assert excerpt in system and "Plot essentials" in system
    # No original passage identity/selection exists in the API write; the
    # flattened text persists even after the underlying source is contradicted.
    assert client.get(root).json()["plot_essentials"].endswith(excerpt)


def test_remember_relevant_selected_text_reaches_narrator_as_evidence(client, fake):
    excerpt = 'Mara whispers, “The cobalt key opens the ferry locker.”'
    _, root, source = _create(client, "The moon is thin.\n\n" + excerpt)
    head = _turn(client, root, "Count the gulls.")
    row = _pin(client, root, head, source, selected_text=excerpt)
    assert row == {"id": row["id"], "anchor_id": head, "passage_id": source,
                   "kind": "passage", "text": excerpt, "selected": True}
    assert _pin(client, root, head, source, selected_text=excerpt)["id"] == row["id"]
    assert _listed(client, root) == [row]
    assert client.get(root).json()["plot_essentials"] == "Keep the tide chart dry."
    _turn(client, root, "Inspect the telescope.")
    assert "Player-remembered" not in fake.calls[-1][-1]["content"]
    _turn(client, root, "Check the cobalt key and ferry locker.")
    system, final = fake.calls[-1][0]["content"], fake.calls[-1][-1]["content"]
    assert excerpt not in system and "Player-confirmed canon" not in final
    assert f"Player-remembered passage: {excerpt}" in final
    assert "Historical evidence, not current canon" in final


def test_remember_branch_fork_roundtrip_edit_and_delete(client, fake):
    text = "The bronze compass points north."
    aid, root, source = _create(client, text)
    a = _turn(client, root, "Visit the first pier.")
    _pin(client, root, a, source)
    assert client.post(root + "/undo").is_success
    b = _turn(client, root, "Visit a different pier.")
    assert _listed(client, root) == []
    assert client.post(root + "/remember", json={"head_id": a, "passage_id": source}).status_code == 409
    assert client.post(root + "/remember", json={"head_id": b, "passage_id": a}).status_code == 404
    assert client.post(root + "/select", json={"message_id": a}).is_success
    assert _listed(client, root)[0]["passage_id"] == source

    fork = client.post(root + "/fork")
    assert fork.is_success, fork.text
    fork_id = fork.json()["id"]
    fork_row, = _listed(client, f"/api/adventures/{fork_id}")
    fork_path = story(client, fork_id)["path"]
    assert fork_row["passage_id"] == fork_path[0]["id"] != source
    assert fork_row["anchor_id"] == fork_path[-1]["id"] != a

    bundle = client.get(root + "/export?format=json").json()
    imported = client.post("/api/adventures/import", files={"file": ("compass.json", json.dumps(bundle), "application/json")})
    assert imported.is_success, imported.text
    imported_id = imported.json()["id"]
    imported_row, = _listed(client, f"/api/adventures/{imported_id}")
    assert imported_row["passage_id"] == story(client, imported_id)["path"][0]["id"] != source
    assert imported_row["text"] == text

    assert client.patch(root + f"/messages/{source}", json={"content": "The compass is gone."}).is_success
    assert _listed(client, root) == []
    assert client.patch(root + f"/messages/{source}", json={"content": text}).is_success
    assert _listed(client, root) == []  # no silent resurrection after a later edit
    pin = _pin(client, root, a, source)
    assert client.delete(root + f"/remember/{pin['id']}", params={"head_id": b}).status_code == 409
    assert client.delete(root + f"/remember/{pin['id']}", params={"head_id": a}).is_success
    assert _listed(client, root) == []
    _pin(client, root, a, source)
    assert client.delete(root + f"/messages/{a}").is_success
    assert story(client, aid)["head_id"] != a and _listed(client, root) == []


def test_remember_survives_app_reopen(fake):
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as first:
        _, root, source = _create(first, "A brass sextant is in the case.")
        row = _pin(first, root, source, source)
    with TestClient(app) as reopened:
        assert _listed(reopened, root) == [row]
        _turn(reopened, root, "Inspect the brass sextant.")
        assert "Player-remembered passage:" in fake.calls[-1][-1]["content"]


def test_saved_ask_metadata_identifies_rememberable_detail_without_changing_its_scope(client, fake, monkeypatch):
    aid, root, head = _create(client, "Your hand rests on the carved oak chest.")
    detail = "The oak chest feels rough at the edges."
    answer = "Rough at the edges."
    install_reply(monkeypatch, fake, answer, dict(subject="oak chest", trait="texture", scope="lasting", detail=detail))
    event = sse(client.post(root + "/ask", json={"question": "How does the oak chest feel?"}))[-1]
    assert event['observation_saved'] and event['observation'] == {"passage_id": head, "text": detail}
    assert story(client, aid)["head_id"] == head
    assert client.post(root + "/remember", json={"head_id": head, "passage_id": head,
                                                "observation_detail": answer}).status_code == 404
    pin = _pin(client, root, head, head, observation_detail=detail)
    assert (pin['kind'], pin['text']) == ('observation', detail)
    # Ask can still dedupe after the bookmark is added to the same JSON column.
    assert sse(client.post(root + "/ask", json={"question": "How does the oak chest feel?"}))[-1]['observation_saved']
    monkeypatch.undo()
    _turn(client, root, "Feel the oak chest again.")
    final = fake.calls[-1][-1]['content']
    assert final.count(detail) == 1 and f"Player-remembered observation: {detail}" in final
    assert "Player-confirmed canon" not in final
    assert client.get(root + "/canon").json()['corrections'] == []


def test_continue_does_not_keep_reprioritizing_an_old_request(client, fake):
    _, root, source = _create(client, "The ceramic skylight has a violet rim.")
    _pin(client, root, source, source)
    fake.reply_text = "The hallway is quiet and empty. A light hums."
    _turn(client, root, "Examine the ceramic skylight.")
    assert "Player-remembered passage:" in fake.calls[-1][-1]["content"]
    event = sse(client.post(root + "/actions", json={"action_type": "continue"}))[-1]
    assert event['type'] == 'done'
    assert "Player-remembered passage:" not in fake.calls[-1][-1]["content"]


def test_correct_canon_remains_authoritative_without_rewriting_remembered_evidence(client, fake):
    excerpt = "The keeper says the cobalt key opens the ferry locker."
    _, root, source = _create(client, excerpt)
    pin = _pin(client, root, source, source)
    corrected = "The brass key opens the ferry locker, not the cobalt key."
    assert client.post(root + "/canon", json={"head_id": source, "passage_id": source,
                                             "text": corrected}).status_code == 201
    _turn(client, root, "Check which key opens the ferry locker.")
    final = fake.calls[-1][-1]['content']
    assert f"Player-remembered passage: {excerpt}" in final
    assert "Historical evidence, not current canon" in final
    assert corrected in final and final.index(corrected) > final.index(f"Player-remembered passage: {excerpt}")
    report = client.get(root + "/memory").json()['report']
    # Inspector previews a Continue, so it does not use the old query again.
    assert all(row.get('remember_id') != pin['id'] for row in report['recall_evidence'])
    assert _listed(client, root) == [pin]


def test_older_pin_fits_minimum_window_and_reports_exact_provenance(client):
    from app import memory
    from app.db import SessionLocal
    from app.models import Adventure, Message

    text = "The amber medallion rests in a wooden drawer."
    aid, root, source = _create(client, text)
    pin = _pin(client, root, source, source)

    async def build():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens, adv.max_tokens = 2048, 160
            opening = await session.get(Message, source)
            intervening = [Message(adventure_id=aid, role="ai", action_type="continue", seq=i,
                                   content="Water strikes the breakers in the harbor. " * 25) for i in range(1, 13)]
            session.add_all(intervening)
            await session.flush()
            ctx = await memory.build_context(session, adv, [opening, *intervening], [], [],
                                             question="Where is the amber medallion?")
            assert ctx.report.fits and ctx.report.recent_messages < 13
            assert all(text not in message['content'] for message in ctx.messages[:-1])
            assert f"Player-remembered passage: {text}" in ctx.messages[-1]['content']
            evidence = next(e for e in ctx.report.recall_evidence if e.get('remember_id') == pin['id'])
            assert (evidence['source_message_id'], evidence['remember_anchor_id'], evidence['path_position'],
                    evidence['authority']) == (source, source, 0, 'historical_evidence')

    client.portal.call(build)


def test_remember_pin_does_not_invalidate_committed_mechanics(client):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.mechanics import text_hash
    from app.models import Message, Turn
    from app.turns import anchor

    _, root, opening = _create(client, 'A brass lantern rests on the table.')
    head = _turn(client, root, 'Inspect the lamp.')

    async def seed_completed_result():
        async with SessionLocal() as session:
            result = await session.get(Message, head)
            turn = (await session.execute(select(Turn).where(Turn.message_id == head))).scalar_one()
            parent = await session.get(Message, result.parent_id)
            origin = await session.get(Message, opening)
            turn.result = {**turn.result, 'mechanics': {
                'state': {'counter': {'n': 1}}, 'canon_hash': text_hash(result.content),
                'anchors': [anchor(msg, include_remember=False) for msg in (origin, parent)],
            }}
            await session.commit()

    client.portal.call(seed_completed_result)
    expected = {'counter': {'n': 1}}
    assert client.get(root + '/status').json()['scripted']['state'] == expected
    assert client.post(root + '/undo').raise_for_status().json()['head_id'] == opening
    pin = _pin(client, root, opening, opening)
    assert client.post(root + '/redo').raise_for_status().json()['head_id'] == head
    assert client.get(root + '/status').json()['scripted']['state'] == expected
    client.delete(root + f"/remember/{pin['id']}", params={'head_id': head}).raise_for_status()
    assert client.get(root + '/status').json()['scripted']['state'] == expected
