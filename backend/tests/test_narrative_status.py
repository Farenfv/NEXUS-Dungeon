"""Saved branch status view; original story text and deterministic state are independent."""
from app import mechanics
from tests.test_adaptive_experiences import adventure, ok
from tests.test_story import sse


def fields(result):
    return {tuple(field['path']): field for field in result['narrative']['fields']}


def test_projects_only_explicit_status_and_returns_exact_utf16_ranges(client):
    block = ('<stats>\r\n```text\r\nPhysical status: Fine\r\nInventory:\r\n  - 2 × Torch\r\n  - Wallet\r\n'
             'Attributes:\r\n  Battle Power: ???\r\n  Realm: Jade\r\nEquipment: ["Uniform", "Backpack"]\r\n'
             'Class: [REDACTED]\r\nEXP: 0/10\r\nGold: 0G\r\n```\r\n</stats>')
    opening = 'The owl 🦉 landed. Gold: 99G in a quotation.\r\n' + block + '\r\n\r\nThe owl left.'
    url, row = adventure(client, opening=opening)
    result = ok(client.get(url + '/status'))
    assert result['head_id'] == result['as_of_id'] == row['head_id']
    assert result['approach'] == 'narrative'
    data = fields(result)
    assert set(data) == {('Physical status',), ('Inventory',), ('Attributes', 'Battle Power'), ('Attributes', 'Realm'),
                         ('Equipment',), ('Class',), ('EXP',), ('Gold',)}
    assert data[('Inventory',)]['value'] == ['2 × Torch', 'Wallet']
    assert data[('Attributes', 'Battle Power')]['visibility'] == 'unknown'
    assert data[('Class',)]['visibility'] == 'hidden'
    assert data[('Equipment',)]['value'] == ['Uniform', 'Backpack']
    assert data[('EXP',)]['progress'] == {'current': 0, 'max': 10}
    assert data[('Gold',)]['value'] == '0G' and data[('Gold',)]['progress'] is None
    found = result['narrative']['history'][0]['blocks'][0]
    assert found['parsed'] and found['raw'] == block
    assert opening.encode('utf-16-le')[found['start']*2:found['end']*2].decode('utf-16-le') == block
    assert ok(client.get(url + '/story'))['path'][0]['content'] == opening


def test_unrecognized_status_never_invents_or_hides_prose(client):
    url, _ = adventure(client, opening='A sign reads <stats>Gold: 7G</stats>.\n<stats>\nOnly loose prose.\n</stats>\n'
                                        '<stats>\nLevel: 100\n')
    result = ok(client.get(url + '/status'))
    assert not fields(result)
    blocks = result['narrative']['history'][0]['blocks']
    assert len(blocks) == 1 and not blocks[0]['parsed']
    assert blocks[0]['raw'] == '<stats>\nOnly loose prose.\n</stats>'


def test_unclosed_tail_status_requires_multiple_literal_fields(client):
    opening = 'The lamp dims.\n<stats>\nPhysical status: Fine\nLevel: 0\nEXP: 0/10'
    url, row = adventure(client, opening=opening)
    data = ok(client.get(url + '/status'))
    assert row['recommended_experience'] == 'rpg_adventure'
    assert fields(data)[('Level',)]['value'] == '0'
    assert data['narrative']['history'][0]['blocks'][0]['raw'] == opening.split('\n', 1)[1]


def test_nested_json_and_explicit_inventory_list_preserve_quantities(client):
    url, _ = adventure(client, opening='At the gate.\n<inventory>\n- Compass × 2\n- Cloak\n</inventory>\n'
                                        '<stats>\n{"Defense": {"armor": 7, "cursed": false}, "Quest": null}\n</stats>')
    data = fields(ok(client.get(url + '/status')))
    assert data[('inventory',)]['value'] == ['Compass × 2', 'Cloak']
    assert data[('Defense',)]['value'] == {'armor': 7, 'cursed': False}
    assert data[('Quest',)]['value'] is None


def test_explicit_json_surrogate_escapes_remain_an_unparsed_block(client):
    url, _ = adventure(client, opening='<stats>\n{"HP": "\\ud800"}\n</stats>')
    data = ok(client.get(url + '/status'))
    assert not data['narrative']['fields']
    assert not data['narrative']['history'][0]['blocks'][0]['parsed']


def test_story_action_projects_canon_but_plain_prose_and_fenced_examples_do_not(client, fake):
    url, _ = adventure(client, opening='Example only:\n```xml\n<stats>\nLevel: 88\n</stats>\n```')
    assert ok(client.get(url + '/status'))['approach'] == 'none'
    fake.reply_text = 'The rescue is remembered as a success.'
    event = sse(client.post(url + '/actions', json={'action_type': 'story', 'content': '<quests>\nRescue: Complete\n</quests>'}))[-1]
    view = ok(client.get(url + '/status'))
    assert fields(view)[('Rescue',)]['value'] == 'Complete'
    assert fields(view)[('Rescue',)]['message_id'] == event['user_message_id']
    ok(client.post(url + '/undo'))
    assert ok(client.get(url + '/status'))['approach'] == 'none'
    ok(client.post(url + '/redo'))
    assert ok(client.get(url + '/status')) == view


def test_retry_edit_delete_fork_undo_and_reopen_reproject_selected_path(client, fake):
    opening = 'At the gate.\n<stats>\nLevel: 1\nGold: 0G\n</stats>'
    url, row = adventure(client, opening=opening, experience='rpg_adventure')
    fake.reply_text = 'A toll receipt.\n<stats>\nGold: 1G\nReward: Fair ribbon\n</stats>'
    first = sse(client.post(url + '/actions', json={'action_type': 'say', 'content': '<stats>\nGold: 999G\n</stats>', 'request_id': 'first-status'}))[-1]
    first_id = first['message_id']
    fake.reply_text = 'A different outcome.\n<stats>\nGold: 2G\n</stats>'
    retry = sse(client.post(url + '/retry', headers={'Idempotency-Key': 'status-retry'}))[-1]
    second_id = retry['message_id']
    assert second_id != first_id
    view = ok(client.get(url + '/status'))
    assert fields(view)[('Gold',)]['value'] == '2G'
    assert ('Reward',) not in fields(view)
    assert view['narrative']['history'][-1]['changes'] == [{'key': 'stats:gold', 'before': '0G', 'after': '2G'}]
    assert sse(client.post(url + '/retry', headers={'Idempotency-Key': 'status-retry'}))[-1]['replayed']
    assert ok(client.get(url + '/status')) == view
    with type(client)(client.app) as reopened:
        assert ok(reopened.get(url + '/status')) == view
    assert client.get(url + '/status', params={'message_id': first_id}).status_code == 404
    historical = ok(client.get(url + '/status', params={'message_id': row['head_id']}))
    assert historical['head_id'] == second_id and fields(historical)[('Gold',)]['value'] == '0G'
    ok(client.post(url + '/select', json={'message_id': first_id}))
    assert fields(ok(client.get(url + '/status')))[('Reward',)]['value'] == 'Fair ribbon'
    ok(client.patch(url + '/messages/' + first_id, json={'content': 'The toll was waived.\n<stats>\nLevel: 1\nGold: 0G\n</stats>'}))
    edited = ok(client.get(url + '/status'))
    assert ('Reward',) not in fields(edited)
    assert edited['narrative']['history'][-1]['changes'] == []
    fork = ok(client.post(url + '/fork'))
    fork_url = f'/api/adventures/{fork["id"]}'
    fork_view = ok(client.get(fork_url + '/status'))
    assert fork['experience'] == 'rpg_adventure'
    assert fields(fork_view)[('Gold',)]['message_id'] != first_id
    assert fields(fork_view)[('Gold',)]['value'] == '0G'
    ok(client.post(fork_url + '/undo'))
    assert all(h['message_id'] != fork_view['head_id'] for h in ok(client.get(fork_url + '/status'))['narrative']['history'])
    ok(client.delete(url + '/messages/' + first_id))
    assert fields(ok(client.get(url + '/status')))[('Gold',)]['value'] == '2G'


def test_scripted_state_has_separate_ownership_and_status_reads_do_not_execute(client, fake, monkeypatch):
    url, row = adventure(client, opening='At the gate.\n<stats>\nGold: 2G\n</stats>')
    script = ok(client.post(url + '/mechanics', json={'name': 'Counter', 'phase': 'output', 'source': 'state.Gold=9;'}))
    assert ok(client.get(url + '/status'))['approach'] == 'narrative'
    ok(client.patch(url + '/mechanics/' + script['id'], json={'enabled': True, 'consent': True}))
    fake.reply_text = 'The ledger opens.'
    event = sse(client.post(url + '/actions', json={}))[-1]
    assert event['mechanics']['state'] == {script['key']: {'Gold': 9}}

    async def forbidden(*args, **kwargs):
        raise AssertionError('read path must not execute code')

    monkeypatch.setattr(mechanics, 'execute', forbidden)
    both = ok(client.get(url + '/status'))
    assert both['approach'] == 'hybrid'
    assert both['scripted']['state'] == {script['key']: {'Gold': 9}}
    assert fields(both)[('Gold',)]['value'] == '2G'
    before = ok(client.get(url + '/status', params={'message_id': row['head_id']}))
    assert before['scripted']['state'] == {}
    fork = ok(client.post(url + '/fork'))
    assert ok(client.get(f'/api/adventures/{fork["id"]}/status'))['scripted']['state'] == both['scripted']['state']
