"""Portable local ledgers through the real archive and branch HTTP APIs."""
import io
import json
import sqlite3
import zipfile
from contextlib import closing

import pytest

from app import mechanics
from app.db import DB_PATH
from app.transfer import IMAGE_DIR

from .test_rpg_state import QUOTE, change, initialize, make_rpg, ok, read as read_rpg
from .test_world_simulation import configure, mutate, read as read_world, seed


def export(client, url, format):
    response = client.get(f'{url}/export?format={format}')
    assert response.status_code == 200, response.text
    if format == 'archive':
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            return response.content, json.loads(archive.read('adventure.json'))
    return response.content, response.json()


def upload(client, content, format='json'):
    filename = 'mechanics.nexus.zip' if format == 'archive' else 'mechanics.nexus.json'
    return client.post('/api/adventures/import', files={'file': (filename, content)})


def imported_url(client, content, format='json'):
    return f'/api/adventures/{ok(upload(client, content, format))["id"]}'


@pytest.mark.parametrize('format', ['json', 'archive'])
def test_rpg_round_trip_remaps_passage_source_and_preserves_both_siblings(client, fake, format):
    source_url, _ = make_rpg(client)
    # Include canon in the original ancestor fingerprint.
    opening = read_rpg(client, source_url)['head_id']
    canon = client.post(source_url + '/canon', json={
        'head_id': opening, 'passage_id': opening, 'text': 'The ferry uses the eastern pier.',
    })
    assert canon.status_code == 201, canon.text
    initial = ok(initialize(client, source_url, read_rpg(client, source_url)))['rpg']
    first = ok(change(client, source_url, initial, operation='spend', amount=1))['rpg']
    ok(client.post(source_url + '/undo'))
    second = ok(change(client, source_url, read_rpg(client, source_url), operation='spend', amount=2))['rpg']
    ok(client.post(source_url + '/select', json={'message_id': first['head_id']}))

    content, _ = export(client, source_url, format)
    target_url = imported_url(client, content, format)
    _, original = export(client, source_url, 'json')
    _, restored = export(client, target_url, 'json')
    remap = dict(zip((m['id'] for m in original['messages']),
                     (m['id'] for m in restored['messages']), strict=True))
    assert set(remap).isdisjoint(remap.values())
    target = read_rpg(client, target_url)
    assert target['head_id'] == remap[first['head_id']]
    assert target['resource'] == {
        **first['resource'], 'source': {**first['resource']['source'], 'message_id': remap[opening]},
        'initialized_message_id': remap[initial['head_id']], 'updated_message_id': remap[first['head_id']],
    }
    ok(client.post(target_url + '/undo'))
    assert read_rpg(client, target_url)['resource']['quantity'] == 3
    ok(client.post(target_url + '/select', json={'message_id': remap[second['head_id']]}))
    sibling = read_rpg(client, target_url)
    assert sibling['resource']['quantity'] == 1
    assert sibling['resource']['updated_message_id'] == remap[second['head_id']]
    updated = ok(change(client, target_url, sibling, operation='spend', amount=1))['rpg']
    assert updated['resource']['quantity'] == 0
    assert read_rpg(client, source_url)['resource'] == first['resource']
    assert not fake.calls and not fake.background


@pytest.mark.parametrize('format', ['json', 'archive'])
def test_world_round_trip_restores_selected_branch_and_remapped_history(client, fake, format):
    url = seed(client)
    baseline = read_world(client, url)
    setup = ok(configure(client, url, baseline))['simulation']
    first = ok(mutate(client, url, setup, operation='advance', hours=2))['simulation']
    latest = ok(mutate(client, url, first, operation='advance', hours=1))['simulation']
    ok(client.post(url + '/undo'))
    ok(client.post(url + '/undo'))
    sibling = ok(mutate(client, url, read_world(client, url), operation='advance', hours=4))['simulation']
    ok(client.post(url + '/select', json={'message_id': latest['head_id']}))
    # Unlike RPG evidence, an edit to world prose must not retire saved numbers.
    ok(client.patch(url + f'/messages/{baseline["head_id"]}', json={'content': 'The harbor bell rings.'}))

    content, original = export(client, url, format)
    target_url = imported_url(client, content, format)
    _, restored = export(client, target_url, 'json')
    remap = dict(zip((m['id'] for m in original['messages']),
                     (m['id'] for m in restored['messages']), strict=True))
    assert set(remap).isdisjoint(remap.values())
    target = read_world(client, target_url)
    assert target['head_id'] == remap[latest['head_id']]
    assert target['resources'] == latest['resources']
    assert target['elapsed_hours'] == 3
    assert target['history'] == [{**event, 'message_id': remap[event['message_id']]}
                                 for event in latest['history']]
    ok(client.post(target_url + '/undo'))
    assert read_world(client, target_url)['history'] == target['history'][:-1]
    ok(client.post(target_url + '/undo'))
    assert read_world(client, target_url)['resources'] == setup['resources']
    ok(client.post(target_url + '/select', json={'message_id': remap[sibling['head_id']]}))
    restored_sibling = read_world(client, target_url)
    assert restored_sibling['elapsed_hours'] == 4
    assert restored_sibling['history'] == [{**sibling['history'][0], 'message_id': remap[sibling['head_id']]}]
    ok(mutate(client, target_url, restored_sibling, operation='advance', hours=1))
    assert read_world(client, url)['history'] == latest['history']
    assert not fake.calls and not fake.background


def test_rpg_archives_do_not_revive_spending_invalidated_by_a_prose_edit(client):
    url, _ = make_rpg(client)
    initial = ok(initialize(client, url, read_rpg(client, url)))['rpg']
    spend = ok(change(client, url, initial, operation='spend', amount=1))['rpg']
    ok(change(client, url, spend, operation='spend', amount=1))
    ok(client.patch(url + f'/messages/{spend["head_id"]}', json={'content': 'An amended journal entry.'}))
    assert read_rpg(client, url)['resource'] == initial['resource']
    content, archive = export(client, url, 'json')
    assert [row['message_id'] for row in archive['mechanics_carries']] == [initial['head_id']]
    restored = read_rpg(client, imported_url(client, content))
    assert restored['resource']['quantity'] == 3
    assert restored['head_id'] != restored['resource']['updated_message_id']


def test_rpg_setup_source_and_explicit_empty_head_survive_round_trip(client):
    url, _ = make_rpg(client, opening='', description=QUOTE)
    source = {'kind': 'setup', 'field': 'description', 'quote': QUOTE}
    initial = ok(initialize(client, url, read_rpg(client, url), source=source))['rpg']
    ok(client.patch(url, json={'description': 'The locker is empty.'}))
    ok(client.post(url + '/undo'))
    content, _ = export(client, url, 'archive')
    target = imported_url(client, content, 'archive')
    assert read_rpg(client, target)['head_id'] is None
    ok(client.post(target + '/redo'))
    assert read_rpg(client, target)['resource'] is None  # source quote still absent
    ok(client.patch(target, json={'description': QUOTE}))
    restored = read_rpg(client, target)
    assert restored['resource']['source'] == source
    assert restored['resource']['initialized_message_id'] == restored['head_id'] != initial['head_id']
    assert restored['resource']['quantity'] == 3


def test_legacy_v1_archive_reads_without_a_ledger(client):
    data = {'format': 'nexus-adventure', 'format_version': 1,
            'adventure': {'experience': 'rpg_adventure'},
            'messages': [{'id': 'old-opening', 'role': 'ai', 'action_type': 'opening', 'content': QUOTE}]}
    target = imported_url(client, json.dumps(data))
    assert read_rpg(client, target)['availability'] == 'available'
    assert read_rpg(client, target)['resource'] is None
    assert ok(client.get(target + '/story'))['path'][0]['content'] == QUOTE
    _, restored = export(client, target, 'json')
    assert restored['format_version'] == 1
    assert 'mechanics_carries' not in restored


def test_switching_experience_does_not_drop_the_inactive_ledger_from_archive(client):
    url, _ = make_rpg(client)
    rpg = ok(initialize(client, url, read_rpg(client, url)))['rpg']
    ok(client.patch(url, json={'experience': 'world_simulation'}))
    setup = ok(configure(client, url, read_world(client, url)))['simulation']
    world = ok(mutate(client, url, setup, operation='advance', hours=1))['simulation']
    content, archive = export(client, url, 'json')
    assert {row['kind'] for row in archive['mechanics_carries']} == {'rpg_resource', 'world_economy_v1'}
    target = imported_url(client, content)
    assert read_world(client, target)['resources'] == world['resources']
    ok(client.patch(target, json={'experience': 'rpg_adventure'}))
    assert read_rpg(client, target)['resource']['quantity'] == rpg['resource']['quantity']


def test_archives_neither_export_nor_import_enabled_scripts(client, monkeypatch):
    async def unexpected_script(*args, **kwargs):
        pytest.fail('archive operation tried to execute a script')

    monkeypatch.setattr(mechanics, 'execute', unexpected_script)
    url, _ = make_rpg(client)
    initial = ok(initialize(client, url, read_rpg(client, url)))['rpg']
    script = ok(client.post(url + '/mechanics', json={
        'name': 'Synthetic test rule', 'phase': 'input', 'source': 'state.archive_test = true;',
    }))
    enabled = ok(client.patch(url + '/mechanics/' + script['id'], json={'enabled': True, 'consent': True}))
    assert enabled['enabled'] is True
    content, archive = export(client, url, 'json')
    assert enabled['source'].encode() not in content
    archive['mechanics_scripts'] = [enabled]
    archive['scripts'] = [enabled]
    archive['turns'] = [{'message_id': initial['head_id'], 'result': {'mechanics': {'state': {'dummy': 1}}}}]
    target = imported_url(client, json.dumps(archive))
    state = ok(client.get(target + '/mechanics'))
    assert state['scripts'] == [] and state['state'] == {}
    assert read_rpg(client, target)['resource']['quantity'] == 3
    assert ok(client.get(url + '/mechanics'))['scripts'] == [enabled]


def saved_counts():
    # This is the disposable conftest database and sibling asset directory.
    with closing(sqlite3.connect(DB_PATH)) as db:
        counts = tuple(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in
                       ('adventures', 'messages', 'mechanics_carries', 'mechanics_scripts'))
    return counts, set(IMAGE_DIR.iterdir()) if IMAGE_DIR.exists() else set()


def test_zip_with_duplicate_manifest_is_rejected_without_writes(client):
    url, _ = make_rpg(client)
    ok(initialize(client, url, read_rpg(client, url)))
    content, _ = export(client, url, 'json')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('adventure.json', content)
        with pytest.warns(UserWarning, match='Duplicate name'):
            archive.writestr('adventure.json', b'{}')
    before = saved_counts()
    assert upload(client, buffer.getvalue(), 'archive').status_code == 400
    assert saved_counts() == before


@pytest.mark.parametrize('case', ['boolean-balance', 'unknown-kind', 'nested-script', 'duplicate-event',
                                 'missing-ancestor', 'sibling-source', 'cross-adventure-event',
                                 'stale-digest', 'legacy-version', 'missing-head', 'duplicate-key',
                                 'malformed-version', 'deep-json', 'nonfinite-json'])
def test_malformed_rpg_import_returns_400_without_writes(client, case):
    url, _ = make_rpg(client)
    initial = ok(initialize(client, url, read_rpg(client, url)))['rpg']
    sibling = other = None
    if case == 'sibling-source':
        ok(client.post(url + '/undo'))
        sibling = ok(initialize(client, url, read_rpg(client, url)))['rpg']
        ok(client.post(url + '/select', json={'message_id': initial['head_id']}))
    if case == 'cross-adventure-event':
        _, other = make_rpg(client)
    _, archive = export(client, url, 'json')
    row = next(row for row in archive['mechanics_carries'] if row['message_id'] == initial['head_id'])
    if case == 'boolean-balance':
        row['resource']['quantity'] = True
    elif case == 'unknown-kind':
        row['kind'] = 'script_state'
    elif case == 'nested-script':
        row['resource']['state'] = {'enabled': True}
    elif case == 'duplicate-event':
        archive['mechanics_carries'].append(row)
    elif case == 'missing-ancestor':
        row['anchors'] = []
    elif case == 'sibling-source':
        assert sibling is not None
        row['resource']['source']['message_id'] = sibling['head_id']
    elif case == 'cross-adventure-event':
        assert other is not None
        row['message_id'] = other['head_id']
    elif case == 'stale-digest':
        row['canon_hash'] = '0' * 64
    elif case == 'legacy-version':
        archive['format_version'] = 1
    elif case == 'missing-head':
        del archive['adventure']['head_id']
    elif case == 'malformed-version':
        archive['format_version'] = {'value': 2}
    raw = json.dumps(archive)
    if case == 'duplicate-key':
        raw = raw.replace('"quantity": 3', '"quantity": 999, "quantity": 3', 1)
    elif case == 'deep-json':
        raw = raw[:-1] + ', "oversized_nesting": ' + ('[' * 1200) + 'null' + (']' * 1200) + '}'
    elif case == 'nonfinite-json':
        raw = raw[:-1] + ', "nonfinite": NaN}'
    before = saved_counts()
    error = upload(client, raw)
    assert error.status_code == 400, error.text
    assert saved_counts() == before


@pytest.mark.parametrize('case', ['wrong-stock', 'wrong-time', 'wrong-delta', 'missing-setup', 'negative-stock',
                                 'duplicate-resource', 'advance-too-long', 'boolean-hours'])
def test_malformed_world_import_returns_400_without_writes(client, case):
    url = seed(client)
    setup = ok(configure(client, url, read_world(client, url)))['simulation']
    advanced = ok(mutate(client, url, setup, operation='advance', hours=2))['simulation']
    _, archive = export(client, url, 'json')
    row = next(row for row in archive['mechanics_carries'] if row['message_id'] == advanced['head_id'])
    economy = row['economy']
    if case == 'wrong-stock':
        economy['resources'][0]['quantity'] += 1
    elif case == 'wrong-time':
        economy['elapsed_hours'] += 1
    elif case == 'wrong-delta':
        economy['advance']['changes'][0]['before'] += 1
    elif case == 'missing-setup':
        archive['mechanics_carries'] = [row]
    elif case == 'negative-stock':
        economy['resources'][0]['quantity'] = -1
    elif case == 'duplicate-resource':
        initial = next(row for row in archive['mechanics_carries'] if row['message_id'] == setup['head_id'])
        initial['economy']['resources'][1]['name'] = 'cOPPER'
    elif case == 'advance-too-long':
        economy['advance']['hours'] = 169
    elif case == 'boolean-hours':
        economy['advance']['hours'] = True
    before = saved_counts()
    error = upload(client, json.dumps(archive))
    assert error.status_code == 400, error.text
    assert saved_counts() == before
