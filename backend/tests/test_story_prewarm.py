"""Offline automatic model warming; no provider/GPU inference."""
import asyncio
import threading

import pytest

from app import memory


def test_story_open_prewarm_is_nonblocking_and_deduplicated(client, fake, monkeypatch):
    entered = threading.Event()
    cancelled = threading.Event()
    calls = []

    async def warm(self, messages, model, num_ctx=None):
        calls.append((messages, model, num_ctx))
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(type(fake), "prewarm", warm)
    fake.name = "offline-prewarm"
    adv = client.post('/api/adventures', json={
        'title': 'Warm on open', 'opening': 'At the gate.',
        'model_name': 'fake-model', 'context_tokens': 122880,
    }).json()
    assert client.get(f"/api/adventures/{adv['id']}/story").status_code == 200
    assert entered.wait(2), 'opening the story must start model prewarm'
    assert client.get(f"/api/adventures/{adv['id']}/story").status_code == 200
    assert len(calls) == 1
    assert calls[0][1:] == ('fake-model', 122880)
    assert any('At the gate.' in m['content'] for m in calls[0][0])
    client.portal.call(memory.stop_prewarm)
    assert cancelled.wait(2)


def test_shutdown_drains_prewarm_sqlite_checkout_before_cancelling(client, fake, monkeypatch, tmp_path):
    import aiosqlite
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    calls = []

    async def warm(self, *args, **kwargs):
        calls.append('inference')

    monkeypatch.setattr(type(fake), 'prewarm', warm)
    fake.name = 'offline-prewarm'
    # A freshly opened file-backed DB exercises the driver thread rather than
    # SQLAlchemy's pool. Gate the real connector after it is queued.
    db = create_async_engine(f'sqlite+aiosqlite:///{(tmp_path / "warm-shutdown.db").as_posix()}', poolclass=NullPool)
    from app.db import Base

    async def probe():
        async with db.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        connect = aiosqlite.connect
        release = threading.Event()
        entered = asyncio.Event()
        loop = asyncio.get_running_loop()
        workers = []

        def delayed_connect(*args, **kwargs):
            worker = connect(*args, **kwargs)
            connector = worker._connector

            def open_driver():
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(5):
                    raise TimeoutError('fixture did not release SQLite connector')
                return connector()

            worker._connector = open_driver
            workers.append(worker)
            return worker

        monkeypatch.setattr(aiosqlite, 'connect', delayed_connect)
        monkeypatch.setattr(memory, 'SessionLocal', async_sessionmaker(db, expire_on_commit=False))
        memory.request_prewarm('missing-adventure')
        await asyncio.wait_for(entered.wait(), 2)
        stop = asyncio.create_task(memory.stop_prewarm())
        try:
            done, _ = await asyncio.wait({stop}, timeout=0.1)
            assert not done, 'shutdown returned while the prewarm SQLite checkout was still running'
        finally:
            release.set()
            await asyncio.wait_for(stop, 3)
            await db.dispose()
            for worker in workers:
                await asyncio.to_thread(worker.join, 0.2)
                if worker.is_alive():  # reclaim the deliberately broken pre-fix path
                    worker._stop_running()
                    await asyncio.to_thread(worker.join, 1)
        assert not calls

    client.portal.call(probe)


def test_startup_warms_only_latest_story_and_cancels_on_shutdown(fake, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as setup:
        setup.post('/api/adventures', json={'title': 'Older', 'opening': 'Old shore.'})
        latest = setup.post('/api/adventures', json={
            'title': 'Latest', 'opening': 'Newest shore.',
            'model_name': 'fake-model',
        }).json()
    calls = []
    entered = threading.Event()
    cancelled = threading.Event()

    async def warm(self, messages, model, num_ctx=None):
        calls.append(messages)
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(type(fake), 'prewarm', warm)
    fake.name = 'offline-prewarm'
    with TestClient(app) as running:
        assert entered.wait(2), 'startup must warm the latest adventure'
        assert len(calls) == 1
        assert any('Newest shore.' in m['content'] for m in calls[0])
        assert running.get(f"/api/adventures/{latest['id']}/story").status_code == 200
        assert len(calls) == 1
    assert cancelled.wait(2), 'shutdown must cancel speculative inference'


def test_headless_story_can_load_selected_model(client, fake, monkeypatch):
    calls = []

    async def warm(self, messages, model, num_ctx=None):
        calls.append((messages, model, num_ctx))
        return True

    monkeypatch.setattr(type(fake), 'prewarm', warm)
    fake.name = 'offline-prewarm'
    adv = client.post('/api/adventures', json={
        'title': 'Not started', 'model_name': 'fake-model',
    }).json()
    updated = client.patch(f"/api/adventures/{adv['id']}", json={'context_tokens': 196608})
    assert updated.status_code == 200
    assert client.portal.call(memory.prewarm, adv['id']) is True
    assert len(calls) == 1
    assert calls[0][1:] == ('fake-model', 196608)
    assert calls[0][0], 'even a new story has its narrator instructions'


def test_image_and_open_prewarm_do_not_duplicate_provider_work(client, fake, monkeypatch):
    async def probe():
        entered = asyncio.Event()

        async def warm(self, messages, model, num_ctx=None):
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(type(fake), 'prewarm', warm)
        fake.name = 'offline-prewarm'
        task = asyncio.create_task(memory.prewarm(adv['id']))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert await asyncio.wait_for(memory.prewarm(adv['id']), 0.1) is False
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    adv = client.post('/api/adventures', json={'title': 'Image race', 'opening': 'Gate.'}).json()
    client.portal.call(probe)


def test_prewarm_yields_to_turn_started_while_waiting_for_gpu(client, fake, monkeypatch):
    from app import generation
    from app.gpu import gpu
    calls = []

    async def warm(self, messages, model, num_ctx=None):
        calls.append(model)
        return True

    monkeypatch.setattr(type(fake), 'prewarm', warm)
    fake.name = 'offline-prewarm'
    adv = client.post('/api/adventures', json={'title': 'GPU wait'}).json()

    async def probe():
        async with gpu.exclusive('offline fixture'):
            memory.request_prewarm(adv['id'])
            task = memory._prewarm_tasks[adv['id']]
            await asyncio.sleep(0)
            assert calls == []
            monkeypatch.setattr(generation, 'is_busy', lambda _: True)
        await task
        assert calls == [], 'a real turn already loads the model; skip stale speculative work'

    client.portal.call(probe)

@pytest.mark.parametrize('mode', ['fake', 'unsupported', 'missing_model'])
def test_unavailable_or_test_backend_is_not_warmed(client, fake, monkeypatch, mode):
    calls = []

    async def warm(self, messages, model, num_ctx=None):
        calls.append(model)
        return True

    if mode != 'unsupported':
        monkeypatch.setattr(type(fake), 'prewarm', warm)
    if mode != 'fake':
        fake.name = 'offline-prewarm'
    adv = client.post('/api/adventures', json={
        'title': 'Skip unsupported', 'model_name': 'not-installed' if mode == 'missing_model' else 'fake-model',
    }).json()

    async def probe():
        memory.request_prewarm(adv['id'])
        tasks = list(memory._prewarm_tasks.values())
        if mode != 'missing_model':
            assert tasks == []
        await asyncio.gather(*tasks)
        assert calls == []

    client.portal.call(probe)


def test_failed_warm_is_best_effort_and_can_be_retried(client, fake, monkeypatch):
    calls = []

    async def warm(self, messages, model, num_ctx=None):
        calls.append(model)
        if len(calls) == 1:
            raise RuntimeError('offline simulated provider failure')
        return True

    monkeypatch.setattr(type(fake), 'prewarm', warm)
    fake.name = 'offline-prewarm'
    adv = client.post('/api/adventures', json={'title': 'Retry warm'}).json()

    async def probe():
        memory.request_prewarm(adv['id'])
        assert await memory._prewarm_tasks[adv['id']] is False
        await asyncio.sleep(0)
        assert adv['id'] not in memory._prewarm_tasks
        memory.request_prewarm(adv['id'])
        assert await memory._prewarm_tasks[adv['id']] is True
        assert len(calls) == 2

    client.portal.call(probe)

