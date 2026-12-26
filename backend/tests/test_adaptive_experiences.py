"""Adaptive experience contracts through disposable SQLite and fake narration."""
import json
from contextlib import closing
import sqlite3
import zipfile
from io import BytesIO

import pytest

from app import backups
from app.schemas import AdventureOut
from tests.test_story import sse

STATS = '<stats>\nClass: [REDACTED]\nLevel: 1\nEXP: 0/10\n</stats>'


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def adventure(client, **data):
    row = ok(client.post('/api/adventures', json={'model_name': 'fake-model', **data}))
    url = f'/api/adventures/{row["id"]}'
    ok(client.patch(url, json={'track_state': False, 'auto_summarize': False}))
    return url, row


@pytest.mark.parametrize('experience,mode', [
    ('rpg_adventure', 'adventure'), ('standard_adventure', 'adventure'),
    ('character_roleplay', 'roleplay'), ('story_cowriting', 'story'), ('world_simulation', 'world'),
])
def test_manual_experience_binds_existing_mode_without_modifying_prompt(client, experience, mode):
    prompt = '  A deliberately custom instruction.\n '
    url, row = adventure(client, experience=experience, mode='story', system_prompt=prompt, opening='It began.')
    assert (row['experience'], row['effective_experience'], row['mode']) == (experience, experience, mode)
    assert row['system_prompt'] == prompt
    prior_story = ok(client.get(url + '/story'))
    row = ok(client.patch(url, json={'experience': 'character_roleplay'}))
    assert (row['mode'], row['system_prompt']) == ('roleplay', prompt)
    assert ok(client.get(url + '/story')) == prior_story


@pytest.mark.parametrize('payload,expected', [
    ({'opening': 'Rain fell.\n' + STATS}, 'rpg_adventure'),
    ({'system_prompt': 'Track character levels, classes, experience points, and inventory each turn.'}, 'rpg_adventure'),
    ({'characters': [{'name': 'Mara', 'personality': 'Wry', 'example_dialogue': 'Mara: I remember.', 'first_message': 'Hello.'}],
      'system_prompt': 'Focus on relationship development and character-driven dialogue.'}, 'character_roleplay'),
    ({'system_prompt': 'Co-write a novel manuscript with the author. Organize scenes into chapters.'}, 'story_cowriting'),
    ({'system_prompt': 'Manage the kingdom economy and track faction diplomacy and regional trade.'}, 'world_simulation'),
    ({'opening': 'The abandoned manor offers only rain and dread.', 'tags': 'survival horror, rpg'}, None),
    ({'opening': 'They took the next level of the car park and gold painted the sky.'}, None),
    ({'system_prompt': 'Co-write a novel manuscript with chapters. Manage the kingdom economy and faction diplomacy.'}, None),
])
def test_conservative_scenario_recommendation_and_start(client, payload, expected):
    sc = ok(client.post('/api/scenarios', json={'title': 'Mode fixture', **payload}))
    assert sc['recommended_experience'] == expected
    assert sc['effective_experience'] == (expected or 'standard_adventure')
    url = f'/api/scenarios/{sc["id"]}/start'
    adv = ok(client.post(url, json={}))
    assert adv['experience'] is None
    assert adv['effective_experience'] == sc['effective_experience']
    override = ok(client.post(url, json={'experience': 'standard_adventure'}))
    assert override['effective_experience'] == 'standard_adventure'
    restored = ok(client.patch(f'/api/adventures/{override["id"]}', json={'experience': None}))
    assert restored['effective_experience'] == sc['effective_experience']


def test_scenario_setting_is_inherited_and_survives_legacy_update(client):
    payload = {'title': 'Mode setting', 'opening': STATS, 'experience': 'standard_adventure'}
    sc = ok(client.post('/api/scenarios', json=payload))
    url = f'/api/scenarios/{sc["id"]}'
    updated = ok(client.put(url, json={'title': 'Renamed', 'opening': STATS, 'mode': 'adventure'}))
    assert updated['experience'] == sc['experience']
    assert ok(client.post(url + '/start', json={}))['effective_experience'] == 'standard_adventure'
    assert ok(client.post(url + '/start', json={'experience': None}))['effective_experience'] == 'rpg_adventure'
    assert client.post(url + '/start', json={'experience': 'rpg'}).status_code == 422
    saved = ok(client.post(f'/api/adventures/{ok(client.post(url + "/start", json={}))["id"]}/save-as-scenario'))
    assert saved['experience'] == 'standard_adventure'


def test_legacy_nondefault_mode_is_not_overridden_by_recommendation(client):
    url, row = adventure(client, mode='world', opening=STATS)
    assert row['recommended_experience'] == 'rpg_adventure'
    assert row['effective_experience'] == 'world_simulation'
    assert ok(client.patch(url, json={'experience': 'standard_adventure'}))['mode'] == 'adventure'
    cleared = ok(client.patch(url, json={'experience': None}))
    assert cleared['effective_experience'] == 'world_simulation'
    assert cleared['mode'] == 'world'


def test_start_keeps_legacy_fallback_through_an_inherited_manual_choice(client):
    sc = ok(client.post('/api/scenarios', json={'mode': 'world', 'opening': STATS, 'experience': 'story_cowriting'}))
    start = f'/api/scenarios/{sc["id"]}/start'
    assert ok(client.post(start, json={'experience': None}))['effective_experience'] == 'world_simulation'
    adv = ok(client.post(start, json={}))
    assert adv['effective_experience'] == 'story_cowriting'
    assert ok(client.patch(f'/api/adventures/{adv["id"]}', json={'experience': None}))['mode'] == 'world'


def test_native_export_import_preserves_metadata_and_raw_branches(client, fake):
    raw = 'Prelude.\r\n\r\n' + STATS
    url, row = adventure(client, opening=raw, experience='story_cowriting')
    fake.reply_text = 'Left.\n<stats>\nGold: 1G\n</stats>'
    left = sse(client.post(url + '/actions', json={}))[-1]['message_id']
    fake.reply_text = 'Right.\n<stats>\nGold: 2G\n</stats>'
    right = sse(client.post(url + '/retry'))[-1]['message_id']
    assert left != right
    exported = client.get(url + '/export')
    with zipfile.ZipFile(BytesIO(exported.content)) as archive:
        bundle = json.loads(archive.read('adventure.json'))
    assert bundle['adventure']['experience'] == 'story_cowriting'
    assert bundle['adventure']['recommended_experience'] == 'rpg_adventure'
    assert bundle['messages'][0]['content'] == raw
    assert {m['id'] for m in bundle['messages']} == {row['head_id'], left, right}
    imported = ok(client.post('/api/adventures/import', files={'file': ('roundtrip.zip', exported.content)}))
    assert imported['mode'] == 'story'
    assert imported['effective_experience'] == 'story_cowriting'
    assert imported['recommended_experience'] == 'rpg_adventure'
    restored = ok(client.get(f'/api/adventures/{imported["id"]}/story'))
    assert restored['path'][0]['content'] == raw
    assert restored['path'][-1]['content'] == fake.reply_text
    assert len(restored['path'][-1]['sibling_ids']) == 2
    # An old native export didn't opt in to metadata or a different narrator mode.
    for key in ('experience', 'recommended_experience', 'experience_base_mode'):
        bundle['adventure'].pop(key)
    bundle['schema_version'] = 8
    old = ok(client.post('/api/adventures/import', files={'file': ('v8.json', json.dumps(bundle))}))
    assert old['mode'] == 'story' and old['experience'] is None
    assert old['effective_experience'] == 'story_cowriting'
    assert old['recommended_experience'] is None


def test_v8_restore_adds_nullable_metadata_and_preserves_real_v8_copy(client, tmp_path):
    url, row = adventure(client, mode='roleplay', opening='Exact opening.', system_prompt='Custom v8 prompt')
    sc = ok(client.post('/api/scenarios', json={'title': 'Legacy setup', 'mode': 'world'}))
    db_file = backups.BACKUP_DIR / backups.create_backup_sync('manual')['name']
    with closing(sqlite3.connect(db_file)) as conn:
        for table in ('adventures', 'scenarios'):
            cols = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
            for col in ('experience', 'recommended_experience', 'experience_base_mode'):
                if col in cols:
                    conn.execute(f'ALTER TABLE {table} DROP COLUMN {col}')
        conn.execute('PRAGMA user_version = 8')
        conn.commit()
    result = ok(client.post(f'/api/backups/{db_file.name}/restore'))['migrated']
    assert (result['from'], result['to']) == (8, 9)
    with closing(sqlite3.connect(backups.BACKUP_DIR / result['backup'])) as pre:
        assert pre.execute('PRAGMA user_version').fetchone() == (8,)
        assert 'experience' not in {r[1] for r in pre.execute('PRAGMA table_info(adventures)')}
        assert pre.execute('SELECT content FROM messages WHERE id=?', (row['head_id'],)).fetchone() == ('Exact opening.',)
    restored = AdventureOut.model_validate(ok(client.get(url)))
    assert (restored.experience, restored.effective_experience, restored.system_prompt) == (None, 'character_roleplay', 'Custom v8 prompt')
    assert ok(client.get(f'/api/scenarios/{sc["id"]}'))['effective_experience'] == 'world_simulation'
    assert ok(client.get(url + '/story'))['head_id'] == row['head_id']


@pytest.mark.parametrize('builtin', [False, True])
def test_v8_scenario_only_library_backs_up_authored_content(tmp_path, monkeypatch, builtin):
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app import db
    from app.models import Scenario

    path = tmp_path / 'scenario-only.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{path.as_posix()}')
    monkeypatch.setattr(db, 'engine', engine)
    monkeypatch.setattr(backups, 'DB_PATH', path)
    monkeypatch.setattr(backups, 'BACKUP_DIR', tmp_path / 'backups')

    async def upgrade():
        try:
            assert (await db.init_db())['backup'] is None
            async with AsyncSession(engine) as session:
                session.add(Scenario(id='legacy', title='Harbor of Glass', opening='The tide returns.', builtin=builtin))
                await session.commit()
            async with engine.begin() as conn:
                for table, columns in (
                    ('adventures', ('experience', 'experience_base_mode', 'recommended_experience')),
                    ('scenarios', ('experience', 'experience_base_mode')),
                ):
                    for column in columns:
                        await conn.execute(text(f'ALTER TABLE {table} DROP COLUMN {column}'))
                await conn.execute(text('PRAGMA user_version = 8'))
            result = await db.init_db()
            async with AsyncSession(engine) as session:
                scenario = await session.get(Scenario, 'legacy')
                assert (scenario.opening, scenario.experience) == ('The tide returns.', None)
            return result
        finally:
            await engine.dispose()

    result = asyncio.run(upgrade())
    assert (result['from'], result['to']) == (8, 9)
    if builtin:
        assert result['backup'] is None  # Bundled templates alone are not user data.
    else:
        assert result['backup'], 'An authored scenario needs a pre-migration backup even with no adventures'
        backup = backups.BACKUP_DIR / result['backup']
        with closing(sqlite3.connect(backup.as_uri() + '?mode=ro', uri=True)) as pre:
            assert pre.execute('PRAGMA user_version').fetchone() == (8,)
            assert pre.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            assert pre.execute('SELECT COUNT(*) FROM adventures').fetchone() == (0,)
            assert pre.execute('SELECT title, opening FROM scenarios').fetchall() == [('Harbor of Glass', 'The tide returns.')]
            assert 'experience' not in {column[1] for column in pre.execute('PRAGMA table_info(scenarios)')}
