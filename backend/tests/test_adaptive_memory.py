"""Assert experience priorities on the actual narration dispatch, not the preview."""
import pytest

from app import memory
from app.db import SessionLocal
from app.models import Adventure, Message, StateSnapshot
from tests.test_story import sse


MODES = [
    ('standard_adventure', None, None),
    ('rpg_adventure', 'Inventory: brass sextant', 'Inventory: old fishing lure'),
    ('character_roleplay', 'Mara — vouched for the keeper', 'Nessa — distrusts the ferryman'),
    ('story_cowriting', 'Who locked the copper gate?', 'Where did the schoolteacher go?'),
    ('world_simulation', 'Alder Council — administers the quay', 'Hill League — regulates wool'),
]
STATE = {
    'location': 'Ferry depot', 'present': ['Mara'],
    'inventory': ['old fishing lure', 'brass sextant'],
    'relationships': {'Nessa': 'distrusts the ferryman', 'Mara': 'vouched for the keeper'},
    'threads': ['Where did the schoolteacher go?', 'Who locked the copper gate?'],
    'factions': {'Hill League': 'regulates wool', 'Alder Council': 'administers the quay'},
    'events': ['Alder Council signed the quay charter.', 'Masons repaired the viaduct.'],
}
OPENING = 'Mara waits at the depot. The Hill League sent a letter. The Alder Council has an office here.'
ACTION = 'Ask Mara of the Alder Council about the brass sextant and the copper gate.'
CANON = 'The copper gate was left open; the old rumor is mistaken.'


def ok(response):
    assert response.is_success, response.text
    return response.json()


def setup_branch(client, experience, *, context_tokens=8192, old_status=False):
    adv = ok(client.post('/api/adventures', json={'title': 'Adaptive prompt', 'experience': experience,
             'model_name': 'fake-model', 'opening': OPENING,
             'system_prompt': 'Narrate in the present tense without echoing references.'}))
    root = f"/api/adventures/{adv['id']}"
    saved = ok(client.patch(root, json={'track_state': False, 'auto_summarize': False, 'context_tokens': context_tokens}))
    assert saved['context_tokens'] == context_tokens
    head = adv['head_id']

    async def seed():
        async with SessionLocal() as session:
            base = await session.get(Message, head)
            sibling = Message(adventure_id=adv['id'], parent_id=head, seq=1, role='ai', action_type='continue',
                              content='<stats>\nFocus charges: 99/99\n</stats>')
            session.add(sibling)
            await session.flush()
            session.add(StateSnapshot(adventure_id=adv['id'], message_id=sibling.id,
                                      state={'threads': ['SIBLING THREAD ONLY']}, source='ai'))
            if old_status:
                parent = head
                for i in range(1, 15):
                    text = ('<stats>\nFocus charges: 2/7\nTruffle rank: 91\n</stats>' if i == 1 else
                            f'The ferry workers stack crates in the empty warehouse. Row {i}. ' * 35)
                    node = Message(adventure_id=adv['id'], parent_id=parent, seq=i, role='ai', action_type='continue',
                                   content=text)
                    session.add(node)
                    await session.flush()
                    parent = node.id
                db_adv = await session.get(Adventure, adv['id'])
                db_adv.head_id = parent
                await session.commit()
                return parent
            base.canon = [{'id': 'fixture-canon', 'text': CANON}]
            session.add(StateSnapshot(adventure_id=adv['id'], message_id=head, state=STATE, source='user'))
            await session.commit()
            return head

    client.portal.call(seed)
    return root


def dispatch(client, fake, root, content, effect='do'):
    n = len(fake.calls)
    response = client.post(root + '/actions', json={'action_type': effect, 'content': content})
    result = sse(response)[-1]
    assert result['type'] == 'done' and result['saved'], result
    assert len(fake.calls) == n + 1
    return fake.calls[-1]


@pytest.mark.parametrize('experience,priority,ordinary', MODES)
def test_outgoing_adaptive_priority_preserves_prefix_records_canon_and_agency(client, fake, experience, priority, ordinary):
    control = dispatch(client, fake, setup_branch(client, 'standard_adventure'), ACTION)
    prompt = dispatch(client, fake, setup_branch(client, experience), ACTION)
    final = prompt[-1]['content']
    assert prompt[:-1] == control[:-1]
    assert 'Never invent the player' in prompt[0]['content']
    assert CANON in final and final.index(CANON) > final.index('[End of reference]')
    assert ACTION.casefold() in final.casefold() and 'SIBLING THREAD ONLY' not in final
    assert fake.background == []
    if priority is None:
        assert prompt == control
        assert 'Experience focus' not in final
    else:
        assert '## Experience focus' in final
        focus = final.split('## Experience focus', 1)[1].split('## Current state', 1)[0]
        assert priority in focus and ordinary not in focus
        assert final.count(priority) == 1 and ordinary in final
        if experience == 'world_simulation':
            assert 'Alder Council signed the quay charter.' in focus
            assert 'Masons repaired the viaduct.' not in focus
            assert 'Time:' not in final


def test_rpg_reuses_only_requested_saved_status_outside_recent_history(client, fake, monkeypatch):
    # This isolates the status fallback from unrelated lexical quote selection;
    # the ordinary hybrid code path is still run.
    monkeypatch.setattr(memory, 'RECALL_LIMIT', 0)
    root = setup_branch(client, 'rpg_adventure', context_tokens=4096, old_status=True)
    prompt = dispatch(client, fake, root, 'Check the remaining focus charges.')
    assert all('2/7' not in row['content'] for row in prompt[:-1])
    final = prompt[-1]['content']
    assert 'Focus charges: 2/7' in final
    assert 'Truffle rank' not in final and '99/99' not in final
    assert fake.background == []


def test_unrelated_request_does_not_elevate_old_experience_records(client, fake):
    root = setup_branch(client, 'story_cowriting')
    prompt = dispatch(client, fake, root, 'Inspect the window latch.')
    assert 'Experience focus' not in prompt[-1]['content']
    assert 'Who locked the copper gate?' in prompt[-1]['content']
