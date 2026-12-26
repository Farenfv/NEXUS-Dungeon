"""Reproduce agreement loss, branch leakage and repeated scene beats at the API."""
import json

import pytest


def _events(response):
    assert response.status_code == 200, response.text
    return [json.loads(row[6:]) for row in response.text.splitlines() if row.startswith('data: ')]


def _adventure(client, **kwargs):
    response = client.post('/api/adventures', json={'title': 'Relay station', **kwargs})
    assert response.status_code == 200, response.text
    return '/api/adventures/' + response.json()['id']


def _act(client, path, kind, text=''):
    return _events(client.post(path + '/actions', json={'action_type': kind, 'content': text}))


def test_catchup_can_change_count_without_erasing_the_current_agreement(client, fake):
    path = _adventure(client, opening='Mara sets three copper tokens beside the relay.')
    client.patch(path, json={'track_state': True, 'auto_summarize': False})
    fake.state_reply = {'promises_add': ['Mara holds three copper tokens until dawn'], 'facts_add': ['The relay needs a copper token.']}
    fake.reply_text = '“I will hold three copper tokens until dawn,” Mara says.'
    _act(client, path, 'continue')
    client.wait_memory()
    fake.state_reply = {
        'promises_add': [{'text': 'Mara holds two copper tokens until dawn', 'evidence': 'That leaves two copper tokens until dawn.', 'replaces': 1}],
        'promises_resolved': [1],
    }
    fake.reply_text = 'Mara feeds one token into the relay. “That leaves two copper tokens until dawn.”'
    _act(client, path, 'do', 'ask Mara to power the relay')
    client.wait_memory()
    state = client.get(path + '/memory').json()['state']
    assert state['promises'] == ['Mara holds two copper tokens until dawn']
    assert not any('Promise resolved' in x for x in state['events'])
    assert 'The relay needs a copper token.' in state['facts']


def test_unverified_tracker_cannot_restore_old_count_or_discard_open_agreement(client, fake):
    path = _adventure(client, opening='Mara opens the relay ledger.')
    client.patch(path, json={'track_state': True, 'auto_summarize': False})
    fake.state_reply = {'promises_add': ['Mara holds two copper tokens until dawn']}
    fake.reply_text = '“I will hold two copper tokens until dawn,” Mara says.'
    _act(client, path, 'continue')
    client.wait_memory()
    fake.state_reply = {
        'promises': [], 'promises_resolved': [1],
        'promises_add': [{'text': 'Mara holds three copper tokens until dawn', 'evidence': 'Three copper tokens until dawn.', 'replaces': 1}],
    }
    fake.reply_text = 'Mara checks the lantern oil, then sets the lamp on the windowsill.'
    _act(client, path, 'do', 'ask for three more copper tokens until dawn')
    client.wait_memory()
    assert client.get(path + '/memory').json()['state']['promises'] == ['Mara holds two copper tokens until dawn']


def test_recent_refusal_is_quoted_not_recast_as_current_fact(client, fake):
    path = _adventure(client, opening='“No. Do not open the gate until dawn,” Mara says. “That is the deal.”')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = 'The lamp burns evenly.'
    _act(client, path, 'do', 'try the gate again')
    last = fake.calls[-1][-1]['content']
    assert 'Recent decisions (quoted evidence)' in last
    assert 'Do not open the gate until dawn' in last
    assert 'not automatic permission' in last
    assert last.index('Do not open the gate until dawn') < last.index('try the gate again')


def test_repeated_beat_can_be_replaced_without_publishing_the_rejected_pass(client, fake, monkeypatch):
    path = _adventure(client, opening='The watchkeeper blocks the gate.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    old = 'Her fingers tighten on the latch. The watchkeeper glances toward the narrow passage. “Come back when the bells ring,” she says.'
    repeated = 'The watchkeeper glances toward the narrow passage. Her fingers tighten against the latch. “Come back when the bells ring,” she murmurs.'
    revised = 'The watchkeeper lowers the iron bar. “You can see the duty roster through the window.” A second lantern comes on inside.'
    fake.reply_text = old
    _act(client, path, 'do', 'try to open the gate')
    original = fake.chat_stream

    async def replay(messages, *args, **kwargs):
        fake.reply_text = revised if '## Avoid repeating the previous passage' in messages[-1]['content'] else repeated
        async for chunk in original(messages, *args, **kwargs):
            yield chunk

    monkeypatch.setattr(fake, 'chat_stream', replay)
    events = _act(client, path, 'do', 'try to open the gate again')
    assert ''.join(e['text'] for e in events if e['type'] == 'token') == revised
    assert events[-1]['repetition_revision']['accepted'] is True
    assert [a['phase'] for a in events[-1]['generation_attempts']] == ['narration', 'repetition_revision']
    story = client.get(path + '/story').json()['path']
    assert story[-1]['content'] == revised
    assert all(m['content'] != repeated for m in story)



def test_failed_revision_keeps_original_and_does_not_save_speculative_text(client, fake, monkeypatch):
    path = _adventure(client, opening='The watchkeeper blocks the gate.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    old = 'The watchkeeper pulls the iron latch tight. She nods toward the narrow passage. A cold wind sweeps the courtyard.'
    fake.reply_text = old
    _act(client, path, 'do', 'try to open the gate')
    original = fake.chat_stream

    async def replay(messages, *args, **kwargs):
        if '## Avoid repeating the previous passage' in messages[-1]['content']:
            yield 'This draft must not become canon.'
            raise RuntimeError('synthetic revision failure')
        async for chunk in original(messages, *args, **kwargs):
            yield chunk

    monkeypatch.setattr(fake, 'chat_stream', replay)
    events = _act(client, path, 'do', 'try to open the gate again')
    assert not any(e['type'] == 'error' for e in events)
    assert ''.join(e['text'] for e in events if e['type'] == 'token') == old
    assert events[-1]['repetition_revision'] == {'attempted': True, 'accepted': False, 'overlap': 1.0}
    assert client.get(path + '/story').json()['path'][-1]['content'] == old


def test_retry_and_edits_remove_obsolete_decision_evidence(client, fake):
    path = _adventure(client, opening='The watchkeeper studies the ledger.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = '"No one can use the silver door until winter," Mara says.'
    _act(client, path, 'do', 'ask which entrance to use')
    original = client.get(path + '/story').json()['path'][-1]['id']
    fake.reply_text = '"The east door remains closed until dawn," Mara says.'
    _events(client.post(path + '/retry'))
    assert all('silver door until winter' not in row['content'] for row in fake.calls[-1])
    replacement = client.get(path + '/story').json()['path'][-1]['id']
    assert original != replacement
    r = client.patch(path + '/messages/' + replacement,
                     json={'content': '"The east door remains closed until noon," Mara says.'})
    assert r.status_code == 200, r.text
    mem = client.get(path + '/memory').json()['prompt'][-1]['content']
    assert 'closed until noon' in mem
    assert 'closed until dawn' not in mem and 'silver door until winter' not in mem



def test_story_count_overrides_first_pass_and_only_corrected_pass_becomes_canon(client, fake, monkeypatch):
    path = _adventure(client, opening='Mara sets three copper tokens beside the relay.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    original = fake.chat_stream
    bad = 'Mara hands over the ledger. “No tokens remain. We spent them all.” The signal fades.'
    good = 'Mara turns the ledger so the light falls on it. “Two tokens remain.” She marks the time of the signal.'

    async def replay(messages, *args, **kwargs):
        fake.reply_text = good if '## Resolve the count conflict' in messages[-1]['content'] else bad
        async for chunk in original(messages, *args, **kwargs):
            yield chunk

    monkeypatch.setattr(fake, 'chat_stream', replay)
    events = _act(client, path, 'story', 'Mara powers the relay with one token. Two copper tokens remain.')
    assert ''.join(e['text'] for e in events if e['type'] == 'token') == good
    assert events[-1]['count_revision'] == {'attempted': True, 'accepted': True}
    assert client.get(path + '/story').json()['path'][-1]['content'] == good


def test_second_count_conflict_leaves_player_story_intact_without_saving_narrator_drift(client, fake):
    path = _adventure(client, opening='Mara opens the relay ledger.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = 'Mara looks up. “No more tokens until dawn.”'
    player = 'The relay flashes once. Two copper tokens remain.'
    events = _act(client, path, 'story', player)
    assert not any(e['type'] == 'token' for e in events)
    assert events[-1]['message_id'] is None and events[-1]['count_revision']['accepted'] is False
    story = client.get(path + '/story').json()['path']
    assert story[-1]['content'] == player


def test_count_check_does_not_block_later_action_or_unrelated_numbers(client, fake):
    path = _adventure(client, opening='Mara opens the ledger beside an empty candle rack.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = 'No candles remain on the rack. Two copper tokens remain by the relay.'
    _act(client, path, 'story', 'Two copper tokens remain.')
    fake.reply_text = 'Mara spends a token. One token remains.'
    events = _act(client, path, 'do', 'ask Mara to power the relay with a token')
    assert events[-1]['saved'] is True and not events[-1].get('count_revision')



def test_hypothetical_counts_and_character_claims_do_not_become_hard_canon():
    from types import SimpleNamespace
    from app.continuity import story_counts

    def story(text):
        return story_counts(SimpleNamespace(role='user', action_type='story', content=text))

    assert story('If two keys remain, Mara will lock the gate.') == ()
    assert story('Mara wonders whether two copper tokens remain.') == ()
    assert story('Mara boasts, “Two copper tokens remain.”') == ()
    assert story('Mara powers the relay; two copper tokens remain.') == (('copper token', 2),)



@pytest.mark.parametrize('count_conflict', [False, True])
def test_stalled_revision_has_bounded_wait_and_explains_fallback(client, fake, monkeypatch, count_conflict):
    import asyncio
    from app import generation

    path = _adventure(client, opening='Mara studies the ledger by the gate.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    repeated = 'Mara checks the brass latch. “Come back at dawn,” she says. The lock stays closed.'
    fake.reply_text = repeated
    _act(client, path, 'do', 'try the gate')
    original = fake.chat_stream
    closed = []

    async def stream(messages, *args, **kwargs):
        if '## Avoid repeating the previous passage' in messages[-1]['content'] or '## Resolve the count conflict' in messages[-1]['content']:
            try:
                yield 'Unverified speculative output.'
                await asyncio.Event().wait()
            finally:
                closed.append(True)
        else:
            fake.reply_text = 'No tokens remain.' if count_conflict else repeated
            async for chunk in original(messages, *args, **kwargs):
                yield chunk

    monkeypatch.setattr(fake, 'chat_stream', stream)
    monkeypatch.setattr(generation, 'REVISION_TIMEOUT_S', 0.05, raising=False)
    kind, text = ('story', 'Two copper tokens remain.') if count_conflict else ('do', 'try the gate again')
    async def watchdog():
        await asyncio.sleep(.4)
        generation.cancel(path.rsplit('/', 1)[-1])
    watchdog_task = client.portal.start_task_soon(watchdog)
    try:
        body = {'action_type': kind, 'content': text}
        headers = {'Idempotency-Key': 'stalled-revision-test'}
        events = _events(client.post(path + '/actions', json=body, headers=headers))
    finally:
        watchdog_task.cancel()
    assert closed == [True]
    key = 'count_revision' if count_conflict else 'repetition_revision'
    assert events[-1][key]['reason'] == 'timeout'
    assert any(e['type'] == 'status' and 'Checking' in e['message'] for e in events)
    assert events[-1]['stopped'] is False
    story = client.get(path + '/story').json()['path']
    assert [m['content'] for m in story if m['role'] == 'user'][-1] == text
    if count_conflict:
        assert any(e['type'] == 'error' and 'entry was kept' in e['message'] and 'Retry' in e['message'] for e in events)
        assert story[-1]['content'] == text
        replay = _events(client.post(path + '/actions', json=body, headers=headers))
        assert [e['message'] for e in replay if e['type'] == 'error'] == [e['message'] for e in events if e['type'] == 'error']
        assert replay[-1]['replayed'] is True
    else:
        assert ''.join(e['text'] for e in events if e['type'] == 'token') == repeated
        assert story[-1]['content'] == repeated



@pytest.mark.parametrize(('player','reply'), [
    ('Two copper tokens remain?', 'Mara checks. No tokens remain.'),
    ('Two copper tokens remain.', '“If one token remains, the gate will open,” Mara says.'),
    ('Two copper tokens remain.', 'Mara frowns. “One token remains?” She checks again.'),
])
def test_ambiguous_count_has_no_authority(client, fake, player, reply):
    path = _adventure(client, opening='Mara checks the ledger.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = reply
    events = _act(client, path, 'story', player)
    assert 'count_revision' not in events[-1]
    assert ''.join(e['text'] for e in events if e['type'] == 'token') == reply
    assert client.get(path + '/story').json()['path'][-1]['content'] == reply


def test_count_conflict_from_sentence_finish_keeps_the_safe_first_pass(client, fake, monkeypatch):
    from app.adapters.base import ChatEvent

    path = _adventure(client, opening='Mara checks the ledger.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    clean = 'Mara opens the ledger. Under a sketch of the gate, she has written'

    async def provider(messages, model, **options):
        if messages[-1]['role'] == 'assistant':
            yield ChatEvent(text=' “No tokens remain.”', done=True, finish_reason='stop', output_tokens=5)
        else:
            yield ChatEvent(text=clean, done=True, finish_reason='length', output_tokens=160)

    monkeypatch.setattr(fake, 'chat_events', provider)
    player = 'Two copper tokens remain.'
    events = _act(client, path, 'story', player)
    assert not any(e['type'] == 'error' for e in events)
    assert ''.join(e['text'] for e in events if e['type'] == 'token') == clean
    assert events[-1]['sentence_finish'] == {'attempted': True, 'status': 'discarded_count_conflict'}
    assert events[-1]['quality']['status'] == 'truncated'
    story = client.get(path + '/story').json()['path']
    assert [m['content'] for m in story[-2:]] == [player, clean]


@pytest.mark.parametrize(('player', 'prose'), [
    ('Two copper tokens remain in the pouch.', 'Mara looks down. No tokens remain in the bowl.'),
    ('Two copper tokens remain.', 'Mara checks the bowl. No tokens remain in the bowl.'),
    ('Two copper tokens remain.', 'Mara guesses no tokens remain.'),
    ('Two copper tokens remain.', 'Mara guesses, “No tokens remain.”'),
    ('Two copper tokens remain.', '“No tokens remain,” Mara guesses.'),
    ('0.5 liters remain.', 'Zero liters remain.'),
    ('.5 liters remain.', 'Zero liters remain.'),
])
def test_qualified_count_does_not_veto_prose(client, fake, player, prose):
    path = _adventure(client, opening='Mara checks the supplies.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = prose
    events = _act(client, path, 'story', player)
    assert 'count_revision' not in events[-1]
    assert ''.join(e['text'] for e in events if e['type'] == 'token') == prose
    assert client.get(path + '/story').json()['path'][-1]['content'] == prose


def test_quoted_assertion_with_dialogue_tag_still_checks_the_count(client, fake):
    path = _adventure(client, opening='Mara opens the ledger.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = '“No tokens remain,” Mara says.'
    events = _act(client, path, 'story', 'Two copper tokens remain.')
    assert events[-1]['count_revision'] == {'attempted': True, 'accepted': False}
    assert not any(e['type'] == 'token' for e in events)


def test_count_checked_prose_is_not_emitted_if_save_fails(client, fake, monkeypatch):
    from app import turns

    path = _adventure(client, opening='Mara opens the ledger.')
    client.patch(path, json={'track_state': False, 'auto_summarize': False})
    fake.reply_text = 'Mara looks up. Two tokens remain.'
    player = 'Two copper tokens remain.'

    async def failed_save(*args, **kwargs):
        raise OSError('fixture save interrupted')

    monkeypatch.setattr(turns, 'finalize', failed_save)
    events = _act(client, path, 'story', player)
    assert not any(e['type'] == 'token' for e in events)
    assert events[-1]['status'] == 'save_failed'
    assert any('Failed to save response' in e['message'] for e in events if e['type'] == 'error')
    assert client.get(path + '/story').json()['path'][-1]['content'] == player
