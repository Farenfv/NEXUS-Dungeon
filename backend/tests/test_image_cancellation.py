"""Worker cancellation contracts with inert providers; no real inference."""
import asyncio
import time

from app import images
from app.gpu import gpu
from tests.test_images import FakeComfy, wait_job
from tests.test_story import new_adv


def wait_status(client, adv, job_id, status):
    for _ in range(200):
        rows = client.get(f"/api/adventures/{adv}/images").json()
        row = next(j for j in rows if j["id"] == job_id)
        if row["status"] == status:
            return row
        time.sleep(.01)
    raise AssertionError(f"expected {status}, got {row}")


def test_cancel_queued_job_never_prompts_or_renders(client, fake, monkeypatch):
    client.portal.call(images.stop_worker)
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    adv = new_adv(client, opening="A sailboat in the harbor.")
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    response = client.post(f"/api/images/{job['id']}/cancel")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert client.post(f"/api/images/{job['id']}/cancel").json()["status"] == "cancelled"
    client.portal.call(images.start_worker)
    assert wait_status(client, adv, job["id"], "cancelled")
    assert not fake.background


def test_cancel_prompting_closes_owned_completion_and_keeps_worker_alive(client, fake, monkeypatch):
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    entered, cleaned = asyncio.Event(), asyncio.Event()
    async def slow_complete(*a, **k):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()
    monkeypatch.setattr(fake, "complete", slow_complete)
    adv = new_adv(client, opening="A sailor watches the harbor.")
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    client.portal.call(asyncio.wait_for, entered.wait(), 2)
    response = client.post(f"/api/images/{job['id']}/cancel")
    assert response.status_code == 200, response.text
    client.portal.call(asyncio.wait_for, cleaned.wait(), 2)
    wait_status(client, adv, job["id"], "cancelled")
    following = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A blue sailboat."}).json()
    assert wait_job(client, adv, following["id"])["status"] == "done"
    assert not gpu.status()["exclusive"] and gpu.status()["text_jobs"] == 0


def test_cancel_waiting_batch_releases_writer_without_waiting_for_reader(client, monkeypatch):
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    entered, release = asyncio.Event(), asyncio.Event()
    async def hold_text():
        async with gpu.text():
            entered.set()
            await release.wait()
    holder = client.portal.start_task_soon(hold_text)
    client.portal.call(asyncio.wait_for, entered.wait(), 2)
    try:
        adv = new_adv(client, opening="An ordinary harbor.")
        job = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A red sailboat."}).json()
        wait_status(client, adv, job["id"], "waiting_gpu")
        response = client.post(f"/api/images/{job['id']}/cancel")
        assert response.status_code == 200, response.text
        for _ in range(100):
            if gpu.status()["exclusive_waiting"] == 0:
                break
            time.sleep(.01)
        assert gpu.status()["exclusive_waiting"] == 0 and gpu.status()["text_jobs"] == 1
    finally:
        client.portal.call(release.set)
        holder.result(2)


def test_cancel_rendering_drains_owned_work_before_releasing_gpu(client, monkeypatch):
    entered, cancelled, drain = asyncio.Event(), asyncio.Event(), asyncio.Event()
    class OwnedComfy(FakeComfy):
        async def render(self, prompt, width, height, seed=None, steps=None, *, cancel_event=None, progress=None):
            if prompt == "A red sailboat.":
                assert cancel_event is not None
                entered.set()
                await cancel_event.wait()
                cancelled.set()
                await drain.wait()
            return await super().render(prompt, width, height, seed, steps)
    monkeypatch.setattr(images, "Comfy", OwnedComfy)
    adv = new_adv(client, opening="An ordinary harbor.")
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A red sailboat."}).json()
    try:
        client.portal.call(asyncio.wait_for, entered.wait(), 2)
        response = client.post(f"/api/images/{job['id']}/cancel")
        assert response.status_code == 200, response.text
        client.portal.call(asyncio.wait_for, cancelled.wait(), 2)
        assert gpu.status()["exclusive"], "must not overlap text with still-running remote work"
        assert response.json()["status"] == "cancelled"
    finally:
        client.portal.call(drain.set)
    following = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A blue sailboat."}).json()
    assert wait_job(client, adv, following["id"])["status"] == "done"
    old = wait_status(client, adv, job["id"], "cancelled")
    assert not old.get("filename")
    assert client.get(f"/api/images/{job['id']}/file").status_code == 404


def test_cancelled_job_rejects_late_success_and_has_terminal_diagnostics(client):
    client.portal.call(images.stop_worker)
    adv = new_adv(client, opening="An ordinary harbor.")
    char = client.post(f"/api/adventures/{adv}/characters", json={"name": "Mara", "description": "Adult sailor in blue."}).json()
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "portrait", "character_id": char["id"]}).json()
    assert client.post(f"/api/images/{job['id']}/cancel").status_code == 200
    async def late_result():
        return await images._set(job["id"], portrait_look="old-recipe", status="done", filename="not-created.png")
    assert client.portal.call(late_result) is False
    assert client.get(f"/api/adventures/{adv}/characters").json()[0]["portrait_id"] is None
    diagnostics = client.get(f"/api/images/{job['id']}/diagnostics").json()
    assert diagnostics["status"] == "cancelled"
    assert "phase_elapsed_seconds" not in diagnostics["metrics"], "terminal cancellation must not report an endlessly growing phase"


def test_shutdown_cancellation_is_not_swallowed_by_job_cancellation(monkeypatch):
    async def check():
        entered = asyncio.Event()
        async def prepare(*args):
            entered.set()
            await asyncio.Event().wait()
        async def no_db(*args, **kwargs):
            return True
        monkeypatch.setattr(images, "_prepare", prepare)
        monkeypatch.setattr(images, "_set", no_db)
        task = asyncio.create_task(images._run_prepare("shutdown-race", time.monotonic()))
        await entered.wait()
        images._cancels["shutdown-race"].set()
        task.cancel()  # the worker itself is stopping, not just its child
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        assert isinstance(result, asyncio.CancelledError), "worker shutdown must propagate even when the job was also cancelled"
    asyncio.run(check())


def test_cleanup_failure_does_not_kill_worker_or_leak_gpu(client, monkeypatch):
    class CleanupFailure(FakeComfy):
        calls = 0
        async def free(self):
            CleanupFailure.calls += 1
            if CleanupFailure.calls == 1:
                raise RuntimeError("synthetic cleanup failure")
    monkeypatch.setattr(images, "Comfy", CleanupFailure)
    adv = new_adv(client, opening="An ordinary harbor.")
    first = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A red sailboat."}).json()
    assert wait_job(client, adv, first["id"])["status"] == "done"
    second = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A blue sailboat."}).json()
    assert wait_job(client, adv, second["id"], timeout=2)["status"] == "done"
    assert not gpu.status()["exclusive"]


def test_one_cancelled_job_does_not_cancel_its_waiting_batch_neighbor(client, monkeypatch):
    FakeComfy.renders = []
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    client.portal.call(images.stop_worker)
    adv = new_adv(client, opening="An ordinary harbor.")
    first = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A red sailboat."}).json()
    second = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "A blue sailboat."}).json()
    entered, release = asyncio.Event(), asyncio.Event()
    async def hold_text():
        async with gpu.text():
            entered.set()
            await release.wait()
    holder = client.portal.start_task_soon(hold_text)
    client.portal.call(asyncio.wait_for, entered.wait(), 2)
    try:
        client.portal.call(images.start_worker)
        wait_status(client, adv, first["id"], "waiting_gpu")
        wait_status(client, adv, second["id"], "waiting_gpu")
        assert client.post(f"/api/images/{first['id']}/cancel").status_code == 200
    finally:
        client.portal.call(release.set)
        holder.result(2)
    assert wait_job(client, adv, second["id"])["status"] == "done"
    assert not any(prompt == "A red sailboat." for prompt, _, _ in FakeComfy.renders)


def test_cancel_while_building_prompt_drains_source_io_without_dispatching_model(client, fake, monkeypatch):
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real = images.load_source
    async def slow_source(*args, **kwargs):
        entered.set()
        try:
            await release.wait()
            return await real(*args, **kwargs)
        finally:
            finished.set()
    monkeypatch.setattr(images, "load_source", slow_source)
    adv = new_adv(client, opening="A white lighthouse beside a harbor.")
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    try:
        client.portal.call(asyncio.wait_for, entered.wait(), 2)
        assert client.post(f"/api/images/{job['id']}/cancel").status_code == 200
        assert not finished.is_set(), "read-only source work must drain before the owning DB session is closed"
    finally:
        client.portal.call(release.set)
    client.portal.call(asyncio.wait_for, finished.wait(), 2)
    assert not fake.background, "cancelled source construction must never advance to model inference"


def test_cancelling_batch_setup_drains_settings_io(monkeypatch):
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()
        async def settings():
            from types import SimpleNamespace
            entered.set()
            await release.wait()
            return SimpleNamespace(comfy_url="http://unused", comfy_dir="unused", image_steps=25)
        monkeypatch.setattr(images, "all_settings", settings)
        task = asyncio.create_task(images._render_batch([], {}))
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        try:
            task.cancel()  # user cancellation followed by server shutdown
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not task.done(), "settings DB read must finish even after repeated cancellation"
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(check())


def test_cancelling_queue_scan_drains_database_io_before_shutdown(monkeypatch):
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()
        class Session:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def execute(self, query):
                entered.set()
                await release.wait()
                return []
        monkeypatch.setattr(images, "SessionLocal", Session)
        scan = asyncio.create_task(images._queued_ids())
        await entered.wait()
        scan.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        try:
            assert not scan.done(), "cancelled scan must drain its DB work before engine/event-loop shutdown"
        finally:
            release.set()
            await asyncio.gather(scan, return_exceptions=True)
    asyncio.run(check())
