"""GET /state: the cheap read-only branch snapshot used by the experience workspaces."""


def ok(response):
    assert response.is_success, response.text
    return response.json()


def test_branch_state_follows_selected_ancestry_and_matches_memory(client):
    adv = ok(client.post('/api/adventures', json={'title': 'Branch state', 'model_name': 'fake-model',
                                                  'opening': 'The quay is quiet.', 'experience': 'world_simulation'}))
    root = f"/api/adventures/{adv['id']}"
    ok(client.patch(root, json={'track_state': False, 'auto_summarize': False}))
    empty = ok(client.get(f'{root}/state'))
    assert empty == {'head_id': adv['head_id'], 'state': None, 'state_message_id': None,
                     'state_source': None, 'pending': False}

    ok(client.put(f'{root}/state', json={'time': 'Dawn', 'factions': {'Alder Council': 'administers the quay'}}))
    saved = ok(client.get(f'{root}/state'))
    assert saved['state_message_id'] == adv['head_id'] and saved['state_source'] == 'user'
    assert saved['state']['time'] == 'Dawn'
    assert saved['state']['factions'] == {'Alder Council': 'administers the quay'}
    memory = ok(client.get(f'{root}/memory'))
    assert memory['state'] == saved['state'] and memory['state_message_id'] == saved['state_message_id']

    # A later passage without its own snapshot inherits the ancestor's snapshot.
    r = client.post(f'{root}/actions', json={'action_type': 'story', 'content': 'Gulls circle.'})
    assert r.status_code == 200, r.text
    story = ok(client.get(f'{root}/story'))
    later = ok(client.get(f'{root}/state'))
    assert later['head_id'] == story['head_id'] != adv['head_id']
    assert later['state_message_id'] == adv['head_id']

    # A snapshot saved on the later passage disappears again once Undo leaves that passage.
    ok(client.put(f'{root}/state', json={'time': 'Noon'}))
    assert ok(client.get(f'{root}/state'))['state']['time'] == 'Noon'
    ok(client.post(f'{root}/undo'))
    undone = ok(client.get(f'{root}/state'))
    assert undone['head_id'] == adv['head_id'] and undone['state']['time'] == 'Dawn'
    assert client.get('/api/adventures/missing/state').status_code == 404


def test_branch_state_read_does_not_write(client):
    adv = ok(client.post('/api/adventures', json={'title': 'No writes', 'model_name': 'fake-model', 'opening': 'Rain.'}))
    root = f"/api/adventures/{adv['id']}"
    before = ok(client.get(f'{root}/story'))
    for _ in range(3):
        ok(client.get(f'{root}/state'))
    assert ok(client.get(f'{root}/story')) == before
