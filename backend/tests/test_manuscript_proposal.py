import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

from app.adapters.base import ChatEvent
from app.db import DB_PATH
from app.gpu import gpu
from app.main import app


def snapshot():
    with closing(sqlite3.connect(DB_PATH.as_uri() + '?mode=ro', uri=True)) as conn:
        conn.execute('BEGIN')
        return tuple(conn.iterdump())


def events(response):
    assert response.status_code == 200, response.text
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


@pytest.fixture()
def desk(client):
    a = client.post('/api/adventures', json={
        'title': 'The rehearsal', 'opening': 'The silver bell hangs over the stage.',
        'model_name': 'fake-model', 'experience': 'story_cowriting',
    }).json()
    url = f"/api/adventures/{a['id']}"
    assert client.patch(url, json={
        'track_state': False, 'auto_summarize': False,
        'plot_essentials': 'The bell must not ring until dawn.', 'authors_note': 'Keep the tense in present.',
    }).is_success

    def branch(content):
        assert client.post(url + '/actions', json={'action_type': 'story', 'content': content}).is_success
        return client.get(url + '/story').json()

    sibling = branch('SIBLING ONLY: the bell gets sold.')
    assert client.post(url + '/undo').is_success
    current = branch('## Rehearsal\n\nInez crosses the stage.')
    scene = current['path'][-2]
    body = {
        'head_id': current['head_id'], 'scene_id': scene['id'], 'saved_text': scene['content'],
        'source': '## Rehearsal\n\nInez pauses.\n\n  The curtain stirs.',
        'direction': 'Keep the heading and add a sensory beat.', 'mode': 'expand',
    }
    client.wait_memory()
    return url, body, sibling


def test_proposal_reads_current_scene_without_writing_any_story_data(client, fake, desk, monkeypatch):
    url, body, _ = desk
    calls = []
    proposal = '## Rehearsal\n\nInez pauses. Silk rasps against the boards as the curtain stirs.'

    async def record(messages, model, **options):
        calls.append((messages, model, options))
        yield ChatEvent(text=proposal[:20])
        yield ChatEvent(text=proposal[20:])
        yield ChatEvent(done=True, finish_reason='stop')

    monkeypatch.setattr(fake, 'chat_events', record)
    before = snapshot()
    response = events(client.post(url + '/manuscript/proposal', json=body))
    assert response[-1] == {'type': 'done', 'message_id': None, 'proposal': proposal}
    assert len(calls) == 1
    messages, model, options = calls[0]
    assert model == 'fake-model' and options['num_ctx'] == client.get(url).json()['context_tokens']
    assert 0 < options['max_tokens'] <= 512
    assert 'expan' in messages[0]['content'].lower()
    prompt = '\n'.join(message['content'] for message in messages)
    for reference in (body['source'], body['direction'], 'The silver bell hangs over the stage.',
                      'The bell must not ring until dawn.', 'Keep the tense in present.'):
        assert reference in prompt
    for excluded in ('SIBLING ONLY', body['saved_text'], 'Reply 2 from the narrator.'):
        assert excluded not in prompt
    assert snapshot() == before


def test_cross_branch_and_stale_requests_never_dispatch(client, fake, desk, monkeypatch):
    url, body, sibling = desk

    async def forbidden(*args, **kwargs):
        pytest.fail('a stale/invalid proposal reached the adapter')
        yield

    monkeypatch.setattr(fake, 'chat_events', forbidden)
    before = snapshot()
    outsider = sibling['path'][-2]
    assert client.post(url + '/manuscript/proposal', json={**body, 'head_id': sibling['head_id']}).status_code == 409
    assert client.post(url + '/manuscript/proposal', json={**body, 'scene_id': outsider['id'], 'saved_text': outsider['content']}).status_code == 404
    assert client.post(url + '/manuscript/proposal', json={**body, 'saved_text': 'An obsolete draft.'}).status_code == 409
    assert client.post(url + '/manuscript/proposal', json={**body, 'source': '  \n  '}).status_code == 422
    assert snapshot() == before


@pytest.mark.parametrize('reason', ['length', 'missing', 'error'])
def test_incomplete_proposal_is_never_offered(client, fake, desk, monkeypatch, reason):
    url, body, _ = desk

    async def incomplete(*args, **kwargs):
        yield ChatEvent(text='Partial prose is not an adoptable proposal.')
        if reason == 'error':
            raise RuntimeError('synthetic provider failure')
        if reason != 'missing':
            yield ChatEvent(done=True, finish_reason=reason)

    monkeypatch.setattr(fake, 'chat_events', incomplete)
    before = snapshot()
    result = events(client.post(url + '/manuscript/proposal', json={**body, 'mode': 'revise'}))[-1]
    assert result['type'] == 'error' and 'proposal' not in result
    assert snapshot() == before


def test_small_context_rejects_large_draft_before_dispatch(client, fake, desk, monkeypatch):
    url, body, _ = desk
    assert client.patch(url, json={'context_tokens': 2048}).is_success

    async def forbidden():
        pytest.fail('oversized draft reached model discovery')

    monkeypatch.setattr(fake, 'list_models', forbidden)
    assert client.post(url + '/manuscript/proposal', json={**body, 'source': '雪' * 1000}).status_code == 422


def test_missing_narrator_keeps_manual_writing_available(client, fake, desk, monkeypatch):
    url, body, _ = desk

    async def missing():
        return []

    monkeypatch.setattr(fake, 'list_models', missing)
    before = snapshot()
    result = events(client.post(url + '/manuscript/proposal', json=body))[-1]
    assert result['type'] == 'error' and 'edit and save by hand' in result['message']
    assert snapshot() == before
    assert client.patch(f"{url}/messages/{body['scene_id']}", json={'content': body['source']}).is_success


def test_branch_change_during_generation_retires_proposal(client, fake, desk, monkeypatch):
    url, body, sibling = desk
    entered, release = Event(), Event()

    async def gated(*args, **kwargs):
        entered.set()
        assert await asyncio.to_thread(release.wait, 8)
        yield ChatEvent(text='This proposal belongs to the previous branch.')
        yield ChatEvent(done=True, finish_reason='stop')

    monkeypatch.setattr(fake, 'chat_events', gated)
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(client.post, url + '/manuscript/proposal', json=body)
        try:
            assert entered.wait(5)
            changed = client.post(url + '/select', json={'message_id': sibling['head_id']})
            assert changed.is_success and changed.json()['head_id'] == sibling['head_id']
            client.wait_memory()
            after_select = snapshot()
        finally:
            release.set()
        result = events(pending.result(timeout=5))[-1]
    assert result['type'] == 'error' and 'changed' in result['message']
    assert 'proposal' not in result
    assert snapshot() == after_select


def test_client_disconnect_releases_the_adapter_without_saving(client, fake, desk, monkeypatch):
    url, body, _ = desk
    before = snapshot()

    async def disconnect():
        entered, closed = asyncio.Event(), asyncio.Event()

        async def gated(*args, **kwargs):
            entered.set()
            try:
                yield ChatEvent(text='This partial proposal is never persisted.')
                await asyncio.Event().wait()
            finally:
                closed.set()

        monkeypatch.setattr(fake, 'chat_events', gated)
        sent = []
        request_read = False

        async def receive():
            nonlocal request_read
            if not request_read:
                request_read = True
                return {'type': 'http.request', 'body': json.dumps(body).encode(), 'more_body': False}
            await entered.wait()
            return {'type': 'http.disconnect'}

        async def send(message):
            sent.append(message)

        path = url + '/manuscript/proposal'
        await asyncio.wait_for(app({
            'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1',
            'method': 'POST', 'path': path, 'raw_path': path.encode(), 'query_string': b'', 'root_path': '',
            'headers': [(b'content-type', b'application/json')], 'scheme': 'http',
            'client': ('127.0.0.1', 1234), 'server': ('127.0.0.1', 8000),
        }, receive, send), timeout=5)
        assert sent[0]['status'] == 200
        assert closed.is_set() and not gpu.interactive_busy and gpu.status()['text_jobs'] == 0
        assert b'This partial proposal' not in b''.join(message.get('body', b'') for message in sent)

    client.portal.call(disconnect)
    assert snapshot() == before
