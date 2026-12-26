"""Player-confirmed RPG resource state through the real branch API and disposable SQLite."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient


OPENING = 'The ferry will not leave without lamp oil. The locker contains three tins of lamp oil.'
QUOTE = 'The locker contains three tins of lamp oil.'


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def make_rpg(client, **changes):
    adventure = ok(client.post('/api/adventures', json={
        'title': 'Night ferry', 'experience': 'rpg_adventure', 'opening': OPENING, **changes,
    }))
    url = f'/api/adventures/{adventure["id"]}'
    ok(client.patch(url, json={'track_state': False, 'auto_summarize': False}))
    return url, adventure


def read(client, url):
    return ok(client.get(url + '/mechanics/rpg'))


def change(client, url, view, **payload):
    return client.post(url + '/mechanics/rpg', json={
        'expected_head': view['head_id'], 'expected_revision': view['revision'], **payload,
    })


def initialize(client, url, view, **overrides):
    return change(client, url, view, **{
        'operation': 'initialize', 'name': 'lamp oil', 'quantity': 3,
        'source': {'kind': 'passage', 'message_id': view['head_id'], 'quote': QUOTE}, **overrides,
    })


def test_confirmed_scenario_supply_is_spent_undoable_and_reopened(client, fake):
    url, adventure = make_rpg(client)
    empty = read(client, url)
    assert empty['head_id'] == adventure['head_id']
    assert empty['availability'] == 'available' and empty['resource'] is None

    created = ok(initialize(client, url, empty))
    initial = created['rpg']
    assert created['story']['head_id'] == initial['head_id']
    assert initial['availability'] == 'initialized'
    assert initial['resource'] == {
        'name': 'lamp oil', 'quantity': 3, 'initial_quantity': 3,
        'source': {'kind': 'passage', 'message_id': empty['head_id'], 'quote': QUOTE},
        'initialized_message_id': initial['head_id'], 'updated_message_id': initial['head_id'],
    }
    assert created['story']['path'][0]['content'] == OPENING
    assert read(client, url) == initial

    spent = ok(change(client, url, initial, operation='spend', amount=2))['rpg']
    assert spent['resource']['quantity'] == 1
    assert spent['resource']['updated_message_id'] == spent['head_id'] != initial['head_id']
    assert spent['resource']['initialized_message_id'] == initial['head_id']
    assert change(client, url, initial, operation='spend', amount=2).status_code == 409
    assert change(client, url, spent, operation='spend', amount=2).status_code == 422
    assert read(client, url) == spent

    # New ASGI lifespan and new sessions hydrate the exact persisted branch state.
    with TestClient(client.app) as reopened:
        assert read(reopened, url) == spent
        assert ok(reopened.post(url + '/undo'))['head_id'] == initial['head_id']
        previous = read(reopened, url)
        assert previous['resource'] == initial['resource']
        assert previous['revision'] != initial['revision']  # old pending requests stay stale after undo
        assert ok(reopened.post(url + '/undo'))['head_id'] == empty['head_id']
        assert read(reopened, url)['resource'] is None
        assert ok(reopened.post(url + '/redo'))['head_id'] == initial['head_id']
        assert ok(reopened.post(url + '/redo'))['head_id'] == spent['head_id']
        assert read(reopened, url)['resource'] == spent['resource']

    assert not fake.calls and not fake.background


def test_two_writers_cannot_spend_from_the_same_snapshot(client):
    url, _ = make_rpg(client)
    initial = ok(initialize(client, url, read(client, url)))['rpg']
    gate = Barrier(2, timeout=5)

    def spend():
        gate.wait()
        return change(client, url, initial, operation='spend', amount=1)

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.submit(spend), pool.submit(spend)
        assert sorted([first.result(10).status_code, second.result(10).status_code]) == [200, 409]
    view = read(client, url)
    assert view['resource']['quantity'] == 2
    assert len(ok(client.get(url + '/messages'))) == 3


def test_same_head_canon_change_retires_pending_initialization(client):
    url, _ = make_rpg(client)
    before = read(client, url)
    correction = client.post(url + '/canon', json={
        'head_id': before['head_id'], 'passage_id': before['head_id'],
        'text': 'The ferry landing is on the east bank.',
    })
    assert correction.status_code == 201, correction.text
    after = read(client, url)
    assert after['head_id'] == before['head_id']
    assert initialize(client, url, before).status_code == 409
    assert read(client, url)['resource'] is None
    assert ok(initialize(client, url, after))['rpg']['resource']['quantity'] == 3


@pytest.mark.parametrize('setup', [
    {'opening': OPENING + '\n<resources>\nLamp oil: 3\n</resources>'},
    {'plot_essentials': '<inventory>\n- Three tins of lamp oil\n</inventory>'},
    {'system_prompt': 'House rules: lamp oil never depletes.'},
])
def test_predefined_mechanics_leave_fallback_unavailable(client, setup):
    url, _ = make_rpg(client, **setup)
    authored = read(client, url)
    assert authored['availability'] == 'authored' and authored['resource'] is None
    assert initialize(client, url, authored).status_code == 409
    assert read(client, url) == authored


def test_adding_an_authored_script_preserves_existing_resource_but_blocks_mutation(client):
    url, _ = make_rpg(client)
    initial = ok(initialize(client, url, read(client, url)))['rpg']
    script = ok(client.post(url + '/mechanics', json={
        'name': 'Ferry rules', 'phase': 'input', 'source': 'state.gauge = 3;',
    }))
    assert not script['enabled']
    authored = read(client, url)
    assert authored['availability'] == 'authored'
    assert authored['resource'] == initial['resource']
    assert change(client, url, authored, operation='spend', amount=1).status_code == 409
    assert ok(client.get(url + '/status'))['scripted']['state'] == {}


def test_source_is_literal_and_branch_local_including_fork_remapping(client):
    url, _ = make_rpg(client)
    empty = read(client, url)
    assert initialize(client, url, empty, name='ammo').status_code == 422
    assert initialize(client, url, empty, source={
        'kind': 'passage', 'message_id': empty['head_id'], 'quote': 'Unlimited lamp oil here.',
    }).status_code == 422
    other_url, _ = make_rpg(client)
    other = read(client, other_url)
    assert initialize(client, url, empty, source={
        'kind': 'passage', 'message_id': other['head_id'], 'quote': QUOTE,
    }).status_code == 422
    assert read(client, url) == empty
    initial = ok(initialize(client, url, empty))['rpg']
    spent = ok(change(client, url, initial, operation='spend', amount=2))['rpg']
    fork = ok(client.post(url + '/fork'))
    fork_url = f'/api/adventures/{fork["id"]}'
    fork_view = read(client, fork_url)
    fork_nodes = ok(client.get(fork_url + '/messages'))
    assert fork_view['resource']['quantity'] == 1
    assert fork_view['resource']['source']['message_id'] == fork_nodes[0]['id'] != empty['head_id']
    assert fork_view['resource']['initialized_message_id'] == fork_nodes[1]['id'] != initial['head_id']
    assert fork_view['resource']['updated_message_id'] == fork_nodes[2]['id'] != spent['head_id']
    ok(client.post(fork_url + '/undo'))
    assert read(client, fork_url)['resource']['quantity'] == 3
    assert read(client, url) == spent


def test_empty_story_can_initialize_from_saved_setup(client):
    url, _ = make_rpg(client, opening='', description=QUOTE)
    view = read(client, url)
    assert view['head_id'] is None
    source = {'kind': 'setup', 'field': 'description', 'quote': QUOTE}
    created = ok(initialize(client, url, view, source=source))['rpg']
    assert created['resource']['source'] == source
    ok(client.patch(url, json={'description': 'The locker is empty.'}))
    assert read(client, url)['resource'] is None


def test_setup_describing_the_absence_of_predefined_mechanics_does_not_block_fallback(client):
    url, _ = make_rpg(client, description='This scenario has no predefined mechanics.')
    view = read(client, url)
    assert view['availability'] == 'available'
    assert ok(initialize(client, url, view))['rpg']['availability'] == 'initialized'


def test_sibling_spends_restore_their_own_balances(client):
    url, _ = make_rpg(client)
    initial = ok(initialize(client, url, read(client, url)))['rpg']
    first = ok(change(client, url, initial, operation='spend', amount=1))['rpg']
    ok(client.post(url + '/undo'))
    second = ok(change(client, url, read(client, url), operation='spend', amount=3))['rpg']
    assert second['resource']['quantity'] == 0
    assert change(client, url, second, operation='spend', amount=1).status_code == 422
    for branch in (first, second):
        ok(client.post(url + '/select', json={'message_id': branch['head_id']}))
        assert read(client, url)['resource'] == branch['resource']
