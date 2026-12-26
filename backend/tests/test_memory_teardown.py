"""Completed asyncio tasks must not starve their queued cleanup callbacks."""
import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize(('registry', 'waiter'), [('_tasks', 'wait_idle'), ('_warm_tasks', 'wait_semantic_idle')])
def test_idle_drains_completed_task_before_its_done_callback(registry, waiter):
    # The old loop spins synchronously; an in-loop timeout cannot interrupt it.
    script = f'''
import asyncio
from app import memory

async def run():
    done = asyncio.create_task(asyncio.sleep(0))
    await done
    registry = memory.{registry}
    registry.add(done)
    done.add_done_callback(registry.discard)
    assert done in registry
    print('entered reproducer', flush=True)
    await memory.{waiter}()
    assert not registry

asyncio.run(run())
'''
    result = subprocess.run([sys.executable, '-E', '-B', '-c', script],
                            env=dict(os.environ), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert 'entered reproducer' in result.stdout


def test_app_drains_memory_jobs_and_late_prewarm_before_disposing_database(fake, monkeypatch):
    import asyncio

    from app import memory
    from app.db import engine
    from app.main import app
    from fastapi.testclient import TestClient

    dispose = type(engine).dispose
    tasks_at_disposal = []

    async def record_disposal(self, *args, **kwargs):
        if self is engine:
            tasks_at_disposal.append((len(memory._warm_tasks), len(memory._prewarm_tasks)))
        await dispose(self, *args, **kwargs)

    monkeypatch.setattr(type(engine), "dispose", record_disposal)

    async def schedule_worker():
        start = asyncio.Event()
        wait_idle = memory.wait_idle

        async def begin_drain():
            start.set()
            await wait_idle()

        monkeypatch.setattr(memory, "wait_idle", begin_drain)
        task = asyncio.create_task(asyncio.sleep(0.4))
        memory._warm_tasks.add(task)
        task.add_done_callback(memory._warm_tasks.discard)
        async def late_prewarm():
            await start.wait()
            memory._prewarm_tasks['shutdown-fixture'] = asyncio.create_task(asyncio.sleep(60))
        task = asyncio.create_task(late_prewarm())
        memory._tasks.add(task)
        task.add_done_callback(memory._tasks.discard)

    with TestClient(app) as client:
        assert client.portal is not None
        client.portal.call(schedule_worker)

    try:
        assert tasks_at_disposal == [(0, 0)]
    finally:
        memory._prewarm_tasks.pop('shutdown-fixture', None)
