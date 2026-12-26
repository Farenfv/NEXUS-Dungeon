"""Exercise the real turn lease across a committed Remember write."""
import hashlib
import json

import httpx
import pytest

from app import memory, turns
from app.db import SessionLocal
from app.models import Message
from tests.test_explicit_remember import _create, _listed, _pin
from tests.test_story import sse, story


@pytest.mark.parametrize('change', ['add', 'delete'])
def test_remember_write_between_context_and_claim_rejects_stale_dispatch(client, fake, monkeypatch, change):
    text = 'The amber medallion rests in a wooden drawer.'
    aid, root, head = _create(client, text)
    pin = _pin(client, root, head, head) if change == 'delete' else None
    original = turns.claim
    prepared = []

    async def claim(*args, **kwargs):
        # This is the first point after context assembly and release of the
        # preflight session. Run a real HTTP mutation before the real lease.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url='http://testserver') as writer:
            if pin:
                response = await writer.delete(root + f"/remember/{pin['id']}", params={'head_id': head})
                assert response.is_success, response.text
            else:
                response = await writer.post(root + '/remember', json={'head_id': head, 'passage_id': head})
                assert response.status_code == 201, response.text
        return await original(*args, **kwargs)

    async def build(*args, **kwargs):
        built = await original_build(*args, **kwargs)
        prepared.append(built.messages[-1]['content'])
        return built

    original_build = memory.build_context
    with monkeypatch.context() as patch:
        patch.setattr(turns, 'claim', claim)
        patch.setattr(memory, 'build_context', build)
        action = {'action_type': 'do', 'content': 'Inspect the amber medallion.', 'request_id': 'before-write'}
        response = client.post(root + '/actions', json=action)
    assert ('Player-remembered passage:' in prepared[0]) == bool(pin)
    assert response.status_code == 409, response.text
    assert 'Story changed while preparing' in response.json()['detail']
    assert not fake.calls and story(client, aid)['head_id'] == head
    assert bool(_listed(client, root)) == (not pin)

    response = client.post(root + '/actions', json={**action, 'request_id': 'after-write'})
    assert sse(response)[-1]['type'] == 'done'
    assert len(fake.calls) == 1
    assert ('Player-remembered passage:' in fake.calls[0][-1]['content']) == (not pin)


def test_legacy_pending_anchors_accept_canon_and_unpinned_ask_rows(client):
    aid, root, head = _create(client, 'A blue lantern glows.')
    assert client.post(root + '/canon', json={'head_id': head, 'passage_id': head,
                                             'text': 'The lantern is blue.'}).status_code == 201

    async def validate():
        async with SessionLocal() as session:
            message = await session.get(Message, head)
            # Bytes persisted by the pre-Remember ledger. Ordinary Ask rows
            # (and no observations at all) must keep exactly this hash.
            values = [message.parent_id, message.role, message.action_type, message.content,
                      message.seq, message.canon]
            digest = hashlib.sha256(json.dumps(values, ensure_ascii=False).encode('utf-8')).hexdigest()
            anchor = {'id': head, 'hash': digest}
            assert await turns.anchors_valid(session, aid, [anchor])
            message.observations = [{'detail': 'The lantern is warm.'}]
            await session.commit()
        async with SessionLocal() as session:
            assert await turns.anchors_valid(session, aid, [anchor])

    client.portal.call(validate)
