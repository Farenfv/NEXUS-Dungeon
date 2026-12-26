"""Ask detail eligibility at the selected visual beat, without inference."""
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Base
from app.illustration_context import build_visual_context, load_source
from app.models import Adventure, Character, Message
from app.observations import branch_origins


def observed(node, origin, subject, trait, scope, detail):
    node.observations = [*(node.observations or []), dict(question='What can I see?', origin=origin,
        subject=subject, trait=trait, scope=scope, detail=detail)]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_observation_scope_and_precedence(tmp_path):
    engine = create_async_engine(f'sqlite+aiosqlite:///{(tmp_path / "visual.db").as_posix()}')
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            adv = Adventure(id='adv', title='Synthetic lighthouse', head_id='future')
            mara = Character(id='mara', adventure_id=adv.id, name='Mara', description='An adult keeper.')
            tobin = Character(id='tobin', adventure_id=adv.id, name='Tobin', description='An adult sailor.')
            def beat(key, parent, prose):
                return Message(id=key, adventure_id=adv.id, parent_id=parent, role='assistant',
                               action_type='continue', content=prose, observations=[], canon=[])
            first = beat('first', None, 'Mara holds a lantern beside the cake.')
            selected = beat('selected', 'first', 'Mara sits beside the cake, holding the lantern and a bowl. "Tobin has a compass," she says.')
            future = beat('future', 'selected', 'Mara steps onto the train platform.')
            sibling = beat('sibling', 'first', 'Mara walks into a different room.')
            s.add_all([adv, mara, tobin, first, selected, future, sibling])
            await s.commit()
            uid = dict((m.id, digest) for m, digest in branch_origins([first, selected, future]))
            observed(first, uid['first'], 'Mara', 'eye color', 'lasting', 'Mara has amber irises.')
            observed(first, uid['first'], 'lantern', 'material', 'lasting', 'The lantern is made of pewter.')
            observed(first, uid['first'], 'cake', 'frosting', 'scene', 'The cake has violet frosting.')
            observed(first, uid['first'], None, None, None, 'The bowl is square.')
            observed(selected, uid['selected'], 'Tobin', 'scar', 'lasting', 'Tobin has a jagged scar.')
            observed(selected, uid['selected'], 'cake', 'frosting', 'scene', 'The cake has white frosting.')
            observed(selected, uid['selected'], 'Mara', 'pose', 'scene', 'Mara stands up.')
            observed(selected, uid['selected'], 'compass', 'material', 'scene', 'The compass is iron.')
            observed(selected, uid['selected'], None, None, None, 'The bowl is smooth.')
            observed(selected, 'a'*64, 'Mara', 'skin', 'lasting', 'Mara has green skin.')
            observed(future, uid['future'], 'Mara', 'freckles', 'lasting', 'Mara has silver freckles.')
            future.canon = [{'text': 'Mara has blue eyes.', 'excerpt': 'Mara steps onto the train platform.'}]
            sib_origin = list(branch_origins([first, sibling]))[-1][1]
            observed(sibling, sib_origin, 'Mara', 'face', 'lasting', 'Mara has a silver face.')
            await s.commit()

            async def context(focus=None):
                return build_visual_context(await load_source(s, adv, selected.id, focus), 6000)

            text = await context()
            for expected in ('amber irises', 'pewter', 'white frosting', 'bowl is smooth'):
                assert text.count(expected) == 1
            for excluded in ('violet frosting', 'jagged scar', 'green skin', 'silver freckles', 'silver face', 'blue eyes', 'train platform'):
                assert excluded not in text
            for excluded in ('stands up', 'compass is iron', 'bowl is square'):
                assert excluded not in text
            portrait = await context(mara.id)
            assert 'amber irises' in portrait
            assert 'pewter' not in portrait and 'white frosting' not in portrait

            # New description and selected-prefix player canon both outrank Ask.
            mara.appearance = 'An adult with dark brown eyes.'
            selected.canon = [{'text': 'The lantern is copper, not pewter.', 'excerpt': 'Mara raises the lantern.'}]
            await s.commit()
            text = await context()
            assert 'dark brown eyes' in text
            assert 'amber irises' not in text and 'pewter' not in text

            # Editing an ancestor invalidates its own observation and later ones.
            first.content = 'Mara holds a lantern by the bedroom door.'
            await s.commit()
            assert 'white frosting' not in await context()
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_no_observations_does_not_fetch_historical_bodies(tmp_path):
    engine = create_async_engine(f'sqlite+aiosqlite:///{(tmp_path / "visual.db").as_posix()}')
    queries = []
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            adv = Adventure(id='a', title='Synthetic', head_id='m39')
            s.add(adv)
            s.add_all(Message(id=f'm{i}', adventure_id=adv.id, parent_id=f'm{i-1}' if i else None,
                              role='assistant', action_type='continue', content=f'Passage {i}') for i in range(40))
            await s.commit()
            @event.listens_for(engine.sync_engine, 'before_cursor_execute')
            def capture(_cn, _cu, sql, params, *_):
                if 'messages.content' in sql:
                    queries.append(params)
            source = await load_source(s, adv)
            assert len(source.ancestry) == 40 and len(source.recent) == 12
            assert len(queries) <= 2
            assert all(len(params) <= 13 and 'm0' not in params for params in queries)
    finally:
        await engine.dispose()
