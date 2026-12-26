"""Deterministic world turns through the live ASGI routes and a disposable SQLite DB."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def seed(client, **overrides):
    adventure = ok(client.post('/api/adventures', json={
        'title': 'Harbor economy', 'experience': 'world_simulation',
        'opening': 'At dawn the Tide Council takes its seats at the lockhouse.', **overrides,
    }))
    url = f'/api/adventures/{adventure["id"]}'
    ok(client.patch(url, json={'track_state': False, 'auto_summarize': False}))
    return url


def read(client, url):
    return ok(client.get(url + '/world/simulation'))


def mutate(client, url, view, **data):
    return client.post(url + '/world/simulation', json={
        'expected_head': view['head_id'], 'expected_revision': view['revision'], **data,
    })


def configure(client, url, view, **overrides):
    return mutate(client, url, view, **{
        'operation': 'configure', 'confirm_rules': True,
        'resources': [{'name': 'Copper', 'quantity': 10, 'per_hour': 3},
                      {'name': 'Grain', 'quantity': 12, 'per_hour': -2}], **overrides,
    })


def test_advance_persists_only_configured_deltas_and_is_undoable(client, fake):
    url = seed(client)
    ok(client.put(url + '/state', json={
        'time': 'Dawn', 'location': 'Lockhouse', 'npcs': {'Mara': 'on watch'},
        'factions': {'Tide Council': 'Meeting'}, 'events': ['The bell rang.'],
    }))
    recorded = ok(client.get(url + '/state'))
    canon = client.post(url + '/canon', json={
        'head_id': recorded['head_id'], 'passage_id': recorded['head_id'], 'text': 'Mara is the lockkeeper.',
    })
    assert canon.status_code == 201, canon.text
    before = read(client, url)
    assert before['resources'] == [] and before['elapsed_hours'] == 0
    assert mutate(client, url, before, operation='advance', hours=2).status_code == 409

    setup = ok(configure(client, url, before))['simulation']
    assert setup['head_id'] != before['head_id']
    assert setup['elapsed_hours'] == 0
    result = ok(mutate(client, url, setup, operation='advance', hours=2))
    advanced = result['simulation']
    assert result['story']['head_id'] == advanced['head_id'] != setup['head_id']
    assert advanced['elapsed_hours'] == 2
    assert advanced['resources'] == [{'name': 'Copper', 'quantity': 16, 'per_hour': 3},
                                     {'name': 'Grain', 'quantity': 8, 'per_hour': -2}]
    assert advanced['history'][-1] == {
        'message_id': advanced['head_id'], 'hours': 2, 'elapsed_hours': 2,
        'changes': [{'name': 'Copper', 'before': 10, 'after': 16},
                    {'name': 'Grain', 'before': 12, 'after': 8}],
    }
    assert mutate(client, url, setup, operation='advance', hours=2).status_code == 409
    after = ok(client.get(url + '/state'))
    assert after['state'] == recorded['state']
    assert after['state_message_id'] == recorded['state_message_id']
    assert ok(client.get(url + '/canon'))['corrections'] == [canon.json()]
    assert not fake.calls and not fake.background

    with TestClient(client.app) as reopened:
        assert read(reopened, url) == advanced
        assert ok(reopened.post(url + '/undo'))['head_id'] == setup['head_id']
        assert read(reopened, url)['resources'] == setup['resources']
        assert mutate(reopened, url, setup, operation='advance', hours=2).status_code == 409
        assert ok(reopened.post(url + '/undo'))['head_id'] == before['head_id']
        assert read(reopened, url)['resources'] == []
        ok(reopened.post(url + '/redo'))
        ok(reopened.post(url + '/redo'))
        assert read(reopened, url)['history'] == advanced['history']


def test_siblings_keep_different_elapsed_time_and_fork_has_its_own_events(client):
    url = seed(client)
    setup = ok(configure(client, url, read(client, url)))['simulation']
    a = ok(mutate(client, url, setup, operation='advance', hours=2))['simulation']
    ok(client.post(url + '/undo'))
    b = ok(mutate(client, url, read(client, url), operation='advance', hours=4))['simulation']
    assert b['elapsed_hours'] == 4 and b['resources'][0]['quantity'] == 22
    assert b['history'][0]['message_id'] != a['history'][0]['message_id']
    ok(client.post(url + '/select', json={'message_id': a['head_id']}))
    selected = read(client, url)
    assert selected['elapsed_hours'] == 2 and selected['history'] == a['history']
    assert mutate(client, url, a, operation='advance', hours=1).status_code == 409

    fork = ok(client.post(url + '/fork'))
    fork_url = f'/api/adventures/{fork["id"]}'
    copied = read(client, fork_url)
    assert copied['resources'] == a['resources'] and copied['elapsed_hours'] == 2
    assert copied['history'][0]['message_id'] == copied['head_id'] != a['head_id']
    ok(client.post(fork_url + '/undo'))
    assert read(client, fork_url)['resources'] == setup['resources']
    assert read(client, url) == selected


def test_active_revision_covers_canon_and_simulation_survives_an_edit(client):
    url = seed(client)
    opening = read(client, url)
    setup = ok(configure(client, url, opening))['simulation']
    saved = client.post(url + '/canon', json={
        'head_id': setup['head_id'], 'passage_id': opening['head_id'], 'text': 'There is one western gate.',
    })
    assert saved.status_code == 201, saved.text
    assert mutate(client, url, setup, operation='advance', hours=1).status_code == 409
    revised = read(client, url)
    assert revised['resources'] == setup['resources']
    advanced = ok(mutate(client, url, revised, operation='advance', hours=1))['simulation']
    ok(client.patch(url + f'/messages/{opening["head_id"]}', json={'content': 'The harbor bell rings.'}))
    assert read(client, url)['resources'] == advanced['resources']


def test_competing_advances_commit_exactly_one_world_turn(client):
    url = seed(client)
    setup = ok(configure(client, url, read(client, url)))['simulation']
    gate = Barrier(2, timeout=5)

    def run():
        gate.wait()
        return mutate(client, url, setup, operation='advance', hours=3).status_code

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(run), pool.submit(run)
        assert sorted([a.result(10), b.result(10)]) == [200, 409]
    saved = read(client, url)
    assert saved['elapsed_hours'] == 3 and len(saved['history']) == 1
    assert len(ok(client.get(url + '/messages'))) == 3


def test_contract_rejects_invented_or_out_of_range_changes_atomically(client):
    url = seed(client)
    before = read(client, url)
    assert configure(client, url, before, confirm_rules=False).status_code == 422
    assert configure(client, url, before, confirm_rules=1).status_code == 422
    assert configure(client, url, before, resources=[{'name': 'Rain', 'quantity': 3}]).status_code == 422
    assert configure(client, url, before, resources=[{'name': 'Rain', 'quantity': 3, 'per_hour': -1},
                                                     {'name': ' rain ', 'quantity': 1, 'per_hour': 2}]).status_code == 422
    assert read(client, url) == before
    setup = ok(configure(client, url, before))['simulation']
    assert mutate(client, url, setup, operation='advance', hours=7).status_code == 422
    assert mutate(client, url, setup, operation='advance', hours=169).status_code == 422
    assert mutate(client, url, setup, operation='advance', hours=1, resources=[]).status_code == 422
    assert read(client, url) == setup


@pytest.mark.parametrize('overrides', [
    {'plot_essentials': '## Economy rules\nCopper stock never depletes.'},
    {'opening': 'The harvest is stored.\n<resources>\nCopper: 10\n</resources>'},
])
def test_explicit_scenario_economy_takes_precedence(client, overrides):
    url = seed(client, **overrides)
    view = read(client, url)
    assert view['availability'] == 'authored' and not view['resources']
    assert configure(client, url, view).status_code == 409


def test_added_script_blocks_advances_without_overwriting_saved_setup(client):
    url = seed(client)
    setup = ok(configure(client, url, read(client, url)))['simulation']
    ok(client.post(url + '/mechanics', json={'name': 'Market rules', 'phase': 'input', 'source': 'state.market = 1;'}))
    view = read(client, url)
    assert view['availability'] == 'authored' and view['resources'] == setup['resources']
    assert mutate(client, url, setup, operation='advance', hours=1).status_code == 409
    assert mutate(client, url, view, operation='advance', hours=1).status_code == 409
    assert read(client, url) == view
