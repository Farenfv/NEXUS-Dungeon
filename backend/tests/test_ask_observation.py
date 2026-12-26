"""Ask routing/persistence at the model dispatch boundary on a disposable save."""
import json

import pytest

from app.adapters.base import ChatEvent
from tests.test_story import new_adv, sse, story


def install_reply(monkeypatch, fake, answer, observation):
    prompts = []

    async def reply(messages, model, **kwargs):
        prompts.append(messages[-1]['content'])
        yield ChatEvent(text=answer)
        if observation is not None:
            yield ChatEvent(text='\nOBSERVATION: ' + json.dumps(observation))
        yield ChatEvent(done=True, finish_reason='stop')

    monkeypatch.setattr(fake, 'chat_events', reply)
    return prompts


@pytest.mark.parametrize('question', ["And her eyes?", 'How tall is she?', 'What is written on the sign?'])
def test_natural_questions_use_one_contextual_answer_and_persist_subject(client, fake, monkeypatch, question):
    opening = 'Mara waits beneath the inn sign. She steps closer so you can see her clearly.'
    path = f'/api/adventures/{new_adv(client, opening=opening)}'
    if 'eyes' in question:
        answer, subject, trait, scope, detail = 'Sea green.', 'Mara', 'eye color', 'lasting', 'Mara has sea-green eyes.'
    elif 'tall' in question:
        answer, subject, trait, scope, detail = 'About six feet.', 'Mara', 'height', 'lasting', 'Mara stands about six feet tall.'
    else:
        answer, subject, trait, scope, detail = 'The Wayfarer.', 'inn sign', 'lettering', 'scene', 'The inn sign reads The Wayfarer.'
    prompts = install_reply(monkeypatch, fake, answer, dict(subject=subject, trait=trait, scope=scope, detail=detail))
    before = client.get(path + '/story').json()
    result = sse(client.post(path + '/ask', json={'question': question}))[-1]
    assert result['answer'] == answer and result['observation_saved'] is True
    assert len(prompts) == 1 and 'OBSERVATION:' in prompts[0]
    assert client.get(path + '/story').json() == before
    saved = client.get(path + '/export?format=json').json()['messages'][0]['observations'][0]
    assert (saved['subject'], saved['trait'], saved['scope'], saved['detail']) == (subject, trait, scope, detail)


def test_ask_keeps_latest_scene_when_imported_narration_fills_the_prompt():
    from app.context_budget import REPLY_SAFETY, TokenCounter
    from app.routers.ask import ASK_TOKENS, ask_messages

    context = 8192
    current = 'Mara meets your gaze in the lamplight.'
    records = '## Relevant earlier moments\nMara and Nessa met on the salt quay.'
    system = 'Player canon: Nessa has amber eyes.\n' + 'Keep branching lore distinct. ' * 95
    messages = [{'role': 'system', 'content': system},
                {'role': 'assistant', 'content': 'Earlier narrative from a long import. ' * 600 + '\n\n' + current},
                {'role': 'user', 'content': records + '\n\nContinue.'}]
    sent = ask_messages(messages, 'What color are her eyes?', context)
    assert current in sent[-2]['content'] and sent[-2]['role'] == 'assistant'
    assert sent[0]['content'] == system and records in sent[-1]['content']
    assert TokenCounter()(sent) <= context - ASK_TOKENS - REPLY_SAFETY
    assert current in messages[1]['content'] and messages[1]['content'].startswith('Earlier narrative')


def test_size_question_requests_a_grounded_estimate_when_visible(client, fake, monkeypatch):
    aid = new_adv(client, opening='A parcel lies across the full width of a 60-centimeter bench. Both ends are visible.')
    path = f'/api/adventures/{aid}'
    calls = install_reply(monkeypatch, fake, 'Roughly 60 cm long; it spans the bench.', None)
    result = sse(client.post(path + '/ask', json={'question': 'Exactly how long is the parcel?'}))[-1]
    assert result['answer'] == 'Roughly 60 cm long; it spans the bench.'
    assert len(calls) == 1
    assert 'Prefer a concrete estimate or range with units' in calls[0]
    assert 'Do not invent precision' in calls[0]
    assert len(story(client, aid)['path']) == 1


@pytest.mark.parametrize('proposal', [None, dict(subject='Mara', trait='eye color', scope='lasting',
                                                  detail='Mara has dark brown eyes.')])
def test_schema_capable_ask_carries_checked_observation_and_returns_plain_prose(client, fake, monkeypatch, proposal):
    path = f'/api/adventures/{new_adv(client, opening="Mara meets your gaze in the lamplight.")}'
    calls = []
    answer = 'Her eyes are dark brown in the lamplight.'
    monkeypatch.setattr(fake, 'supports_response_schema', True, raising=False)

    async def reply(messages, model, **kwargs):
        calls.append((messages[-1]['content'], kwargs))
        yield ChatEvent(text=json.dumps(dict(answer=answer, observation=proposal)))
        yield ChatEvent(done=True, finish_reason='stop')

    monkeypatch.setattr(fake, 'chat_events', reply)
    event = sse(client.post(path + '/ask', json={'question': 'What color are her eyes?'}))[-1]
    assert event['answer'] == answer
    assert bool(event.get('observation_saved')) == (proposal is not None)
    assert len(calls) == 1 and 'observation' in calls[0][1]['response_schema']['required']
    assert 'OBSERVATION:' not in calls[0][0]


def test_interrupted_structured_ask_does_not_leak_or_save_metadata(client, fake, monkeypatch):
    path = f'/api/adventures/{new_adv(client, opening="Mara looks up.")}'
    monkeypatch.setattr(fake, 'supports_response_schema', True, raising=False)

    async def incomplete(*args, **kwargs):
        yield ChatEvent(text='{"answer":"Pale grey.","observation":{"subject":"Mara"')
        yield ChatEvent(done=True, finish_reason='stream_interrupted')

    monkeypatch.setattr(fake, 'chat_events', incomplete)
    event = sse(client.post(path + '/ask', json={'question': 'What color are her eyes?'}))[-1]
    assert event['type'] == 'error' and '"subject"' not in event['message']
    assert not client.get(path + '/export?format=json').json()['messages'][0].get('observations')


def test_ask_reports_a_context_budget_error_without_dispatch(client, fake, monkeypatch):
    from app.context_budget import ContextBudgetError
    from app.routers import ask

    path = f'/api/adventures/{new_adv(client, opening="Mara waits on the quay.")}'
    prompts = install_reply(monkeypatch, fake, 'Should not dispatch.', None)

    def cannot_fit(*args, **kwargs):
        raise ContextBudgetError('Current scene does not fit. Increase the context window.')

    monkeypatch.setattr(ask, 'ask_messages', cannot_fit)
    response = client.post(path + '/ask', json={'question': 'What color are her eyes?'})
    assert response.status_code == 422
    assert 'Increase the context window.' in response.json()['detail']
    assert not prompts


@pytest.mark.parametrize('question', ['What color were her eyes yesterday?', 'What is she secretly planning?', 'Why is she watching us?'])
def test_history_hidden_motives_and_interpretation_cannot_persist(client, fake, monkeypatch, question):
    path = f'/api/adventures/{new_adv(client, opening="Mara watches without speaking.")}'
    prompts = install_reply(monkeypatch, fake, 'There is no way to tell.',
                            dict(subject='Mara', trait='plan', scope='lasting', detail='Mara plans to steal the crown.'))
    result = sse(client.post(path + '/ask', json={'question': question}))[-1]
    assert result['answer'] == 'There is no way to tell.'
    assert 'observation_saved' not in result and 'OBSERVATION:' not in prompts[0]
    assert not client.get(path + '/export?format=json').json()['messages'][0].get('observations')


def test_follow_up_is_a_same_head_reference_not_a_story_turn(client, fake, monkeypatch):
    aid = new_adv(client, opening='Mara stands by the fire and Nessa waits by the door.')
    path = f'/api/adventures/{aid}'
    head = story(client, aid)['head_id']
    prompts = install_reply(monkeypatch, fake, 'Sea green.', None)
    prior = {'head_id': head, 'question': 'What is Mara wearing?', 'answer': 'A gray riding coat.'}
    for ref in (prior, dict(prior, head_id='old-head')):
        sse(client.post(path + '/ask', json={'question': 'And her eyes?', 'follow_up': ref}))
    assert 'gray riding coat' in prompts[0]
    assert 'gray riding coat' not in prompts[1]
    assert len(story(client, aid)['path']) == 1


def test_repeated_trait_cannot_overwrite_an_observation(client, fake, monkeypatch):
    path = f'/api/adventures/{new_adv(client, opening="Mara looks up from her book.")}'
    for color, expected in [('green', True), ('blue', False)]:
        install_reply(monkeypatch, fake, f'{color.title()}.',
                      dict(subject='Mara', trait='eye color', scope='lasting', detail=f'Mara has {color} eyes.'))
        result = sse(client.post(path + '/ask', json={'question': 'What color are her eyes?'}))[-1]
        assert result['observation_saved'] is expected
    saved = client.get(path + '/export?format=json').json()['messages'][0]['observations']
    assert [r['detail'] for r in saved] == ['Mara has green eyes.']


def test_live_style_eye_trait_values_share_the_same_key(client, fake, monkeypatch):
    path = f'/api/adventures/{new_adv(client, opening="Mara looks up from her book.")}'
    for color, trait, expected in [('pale grey', 'pale grey eyes', True), ('dark blue', 'dark blue eyes', False)]:
        install_reply(monkeypatch, fake, f'{color}.',
                      dict(subject='Mara', trait=trait, scope='lasting', detail=f'Mara has {color} eyes.'))
        result = sse(client.post(path + '/ask', json={'question': 'What color are her eyes?'}))[-1]
        assert result['observation_saved'] is expected
    saved = client.get(path + '/export?format=json').json()['messages'][0]['observations']
    assert len(saved) == 1 and saved[0]['trait'] == 'eye color'


def test_clothing_answer_cannot_save_an_unrelated_hair_observation(client, fake, monkeypatch):
    path = f'/api/adventures/{new_adv(client, opening="Mara stands at the door.")}'
    answer = 'A wool coat. Her hair is pulled into a braid.'
    install_reply(monkeypatch, fake, answer, dict(subject='Mara', trait='hair color and style',
                                                scope='lasting', detail='Mara has grey hair in a braid.'))
    r = sse(client.post(path + '/ask', json={'question': 'What is she wearing?'}))[-1]
    assert r['answer'] == answer and r['observation_saved'] is False
    assert not client.get(path+'/export?format=json').json()['messages'][0].get('observations')


@pytest.mark.parametrize(('tail', 'finish'), [
    ('{"subject":"Mara"}', 'stop'),
    ('{"subject":"Mara","trait":"hair","scope":"lasting","detail":"Mara has short hair."}', 'length'),
])
def test_malformed_or_truncated_trailer_does_not_persist(client, fake, monkeypatch, tail, finish):
    path = f'/api/adventures/{new_adv(client, opening="Mara steps into the light.")}'

    async def generate(messages, model, **kwargs):
        yield ChatEvent(text='Short hair.\nOBSER')
        yield ChatEvent(text='VATION: ' + tail)
        yield ChatEvent(done=True, finish_reason=finish)

    monkeypatch.setattr(fake, 'chat_events', generate)
    response = client.post(path+'/ask', json={'question':'And her hair?'})
    assert 'OBSERVATION' not in response.text and tail not in response.text
    assert sse(response)[-1]['answer'] == 'Short hair.'
    assert not client.get(path+'/export?format=json').json()['messages'][0].get('observations')


@pytest.mark.parametrize(('opening', 'question', 'subject', 'trait', 'canonical', 'detail'), [
    ('A kettle steams on the hob.', 'What does it smell like?', 'kettle steam', 'ginger scent', 'smell',
     'The kettle steam smells of ginger.'),
    ('You stand at a locked door.', 'Can I hear anything behind the locked door?', 'hall beyond the door',
     'muffled creaking', 'ambient sound', 'A muffled creak carries from the hall beyond the door.'),
    ('The bitter tonic touches your tongue.', 'What does it taste like?', 'tonic', 'taste', 'taste',
     'The tonic has a dry lemon aftertaste.'),
])
def test_transient_sensory_details_cannot_become_lasting_facts(client, fake, monkeypatch, opening, question,
                                                                subject, trait, canonical, detail):
    path = f'/api/adventures/{new_adv(client, opening=opening)}'
    prompts = install_reply(monkeypatch, fake, detail, dict(subject=subject, trait=trait, scope='lasting', detail=detail))
    result = sse(client.post(path + '/ask', json={'question': question}))[-1]
    assert 'OBSERVATION:' in prompts[0] and result['observation_saved'] is True
    saved = client.get(path + '/export?format=json').json()['messages'][0]['observations'][0]
    assert (saved['subject'], saved['trait'], saved['scope'], saved['detail']) == (subject, canonical, 'scene', detail)


def test_explicit_scene_break_retires_nearby_transient_observation(client, fake, monkeypatch):
    aid = new_adv(client, opening='The kitchen is warm; the kettle steams on the hob.')
    path = f'/api/adventures/{aid}'
    assert client.patch(path, json={'track_state': False, 'auto_summarize': False}).is_success
    detail = 'The kitchen smells of ginger.'
    install_reply(monkeypatch, fake, detail, dict(subject='kitchen', trait='smell', scope='scene', detail=detail))
    assert sse(client.post(path + '/ask', json={'question': 'What does the kitchen smell like?'}))[-1]['observation_saved']
    monkeypatch.undo()
    sse(client.post(path + '/actions', json={'action_type': 'story', 'content': '***\n\nAt dusk you are on the coast.'}))
    final = fake.calls[-1][-1]['content']
    assert 'At dusk you are on the coast.' in final and detail not in final
