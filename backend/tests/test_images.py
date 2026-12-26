import time

import pytest

from app import images
from app.gpu import gpu
from tests.test_story import new_adv, sse

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class FakeComfy:
    renders: list = []
    unloaded_before_render: list = []

    def __init__(self, cfg):
        self.cfg = cfg

    async def is_up(self):
        return True

    async def ensure_running(self):
        return None

    async def check_models(self):
        return []

    async def render(self, prompt, width, height, seed=None, steps=None, *, cancel_event=None, progress=None):
        # must hold the exclusive GPU slot while rendering
        assert gpu.status()["exclusive"] and gpu.status()["text_jobs"] == 0
        FakeComfy.renders.append((prompt, width, height))
        return PNG, seed or 1

    async def free(self):
        return None


@pytest.fixture()
def comfy(monkeypatch, fake):
    FakeComfy.renders = []
    monkeypatch.setattr(images, "Comfy", FakeComfy)

    async def unload_all():
        FakeComfy.unloaded_before_render.append(True)
        return ["fake-model"]

    monkeypatch.setattr(fake, "unload_owned", unload_all, raising=False)
    return FakeComfy


def wait_job(client, adv, job_id, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        jobs = {j["id"]: j for j in client.get(f"/api/adventures/{adv}/images").json()}
        if jobs[job_id]["status"] in ("done", "error"):
            return jobs[job_id]
        time.sleep(0.05)
    raise AssertionError("image job did not finish")


def test_scene_image_end_to_end(client, fake, comfy):
    adv = new_adv(client, opening="You stand at the gates of a burning city.")
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "do", "content": "draw my sword"}))
    client.wait_memory()
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    assert job["status"] == "queued" and job["width"] == 1216 and job["height"] == 832
    done = wait_job(client, adv, job["id"])
    assert done["status"] == "done", done["error"]
    # Illustration context is deliberately independent of the narrator prefix.
    task = fake.background[-1]
    assert "illustration task" in task[-1]["content"]
    assert task[0]["content"] != fake.calls[-1][0]["content"]
    assert comfy.renders and comfy.unloaded_before_render
    r = client.get(f"/api/images/{job['id']}/file")
    assert r.status_code == 200 and r.content == PNG
    assert client.delete(f"/api/images/{job['id']}").json()["ok"]
    assert client.get(f"/api/images/{job['id']}/file").status_code == 404


def test_portrait_sets_character_portrait(client, fake, comfy):
    adv = new_adv(client, opening="Start.")
    ch = client.post(f"/api/adventures/{adv}/characters", json={"name": "Ilse", "description": "scarred mercenary captain"}).json()
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "portrait", "character_id": ch["id"]}).json()
    assert (job["width"], job["height"]) == (832, 1216)
    assert wait_job(client, adv, job["id"])["status"] == "done"
    chars = client.get(f"/api/adventures/{adv}/characters").json()
    assert chars[0]["portrait_id"] == job["id"]


def test_explicit_rating_needs_no_global_gate(client):
    from app.settings import set_setting

    adv = new_adv(client, opening="Start.")
    client.portal.call(set_setting, "adult_mode", False)  # existing database
    response = client.patch(f"/api/adventures/{adv}", json={"content_rating": "explicit"})
    assert response.status_code == 200, response.text
    assert client.get(f"/api/adventures/{adv}").json()["content_rating"] == "explicit"


@pytest.mark.parametrize("rating", ["standard", "mature", "explicit"])
def test_legacy_ratings_do_not_limit_instructions(client, fake, rating):
    adv = new_adv(client, opening="Start.")
    assert client.patch(f"/api/adventures/{adv}", json={"content_rating": rating}).status_code == 200
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "continue"}))
    system = fake.calls[-1][0]["content"]
    assert "PG-13" not in system and "fade to black" not in system
    assert "verified adult" not in system
    # No bulk rewrite of existing adventure metadata is needed.
    assert client.get(f"/api/adventures/{adv}").json()["content_rating"] == rating


def test_visual_context_budget_and_history_preserved(client, fake, comfy):
    opening = "An adult cartographer in a blue cloak studies a brass compass. " + "Old travel records. " * 9000 + " Now a silver lighthouse shines over the harbor."
    adv = new_adv(client, opening=opening)
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    assert wait_job(client, adv, job["id"])["status"] == "done"
    sent = "\n".join(m["content"] for m in fake.background[-1])
    assert len(sent) <= 3072 * 4
    assert "silver lighthouse" in sent
    assert fake.ctx_seen == {122880}  # compact input, stable story allocation
    from app.db import SessionLocal
    from app.models import Message
    async def original():
        async with SessionLocal() as session:
            msg = await session.get(Message, job["message_id"])
            return msg.content
    assert client.portal.call(original) == opening


def test_image_diagnostics_and_config(client, fake, comfy):
    assert client.get("/api/images/prompt-settings").json()["context_tokens"] == 3072
    assert client.put("/api/images/prompt-settings", json={"context_tokens": 2048}).status_code == 200
    assert client.put("/api/images/prompt-settings", json={"context_tokens": 1}).status_code == 422
    adv = new_adv(client, opening="An adult sailor watches a lighthouse.")
    try:
        job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
        assert wait_job(client, adv, job["id"])["status"] == "done"
        diag = client.get(f"/api/images/{job['id']}/diagnostics").json()
        assert diag["status"] == "done"
        assert diag["metrics"]["input_tokens_approx"] <= 2048
        assert diag["metrics"]["num_ctx"] == 122880
        assert diag["metrics"]["num_ctx_strategy"] == "reuse_story"
        assert diag["metrics"]["prompt_seconds"] >= 0
        assert diag["metrics"]["rendering_seconds"] >= 0
        assert "prompt" not in diag["metrics"]  # no content in telemetry
        direct = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": "a red sailboat"}).json()
        assert wait_job(client, adv, direct["id"])["status"] == "done"
        diag = client.get(f"/api/images/{direct['id']}/diagnostics").json()
        assert diag["metrics"]["prompt_source"] == "direct"
        assert "input_tokens_approx" not in diag["metrics"]
    finally:
        client.put("/api/images/prompt-settings", json={"context_tokens": 3072})


def test_portrait_uses_visual_card_not_personality_or_story_instructions(client, fake, comfy):
    adv = new_adv(client, opening="An adult explorer enters a lighthouse.")
    client.patch(f"/api/adventures/{adv}", json={"system_prompt": "STORY_ONLY_INSTRUCTION", "context_tokens": 122880})
    ch = client.post(f"/api/adventures/{adv}/characters", json={
        "name": "Mara", "description": "Adult explorer with copper hair and a blue coat. " * 500,
        "personality": "PRIVATE_PERSONALITY_NOT_VISUAL"}).json()
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "portrait", "character_id": ch["id"], "prompt": "warm lighting " * 1000}).json()
    assert wait_job(client, adv, job["id"])["status"] == "done"
    sent = "\n".join(m["content"] for m in fake.background[-1])
    assert "copper hair" in sent and "blue coat" in sent
    assert "PRIVATE_PERSONALITY_NOT_VISUAL" not in sent
    assert "STORY_ONLY_INSTRUCTION" not in sent
    assert len(sent) <= 3072 * 4


def test_diagnostics_are_bounded_and_missing_jobs_are_404(client):
    for i in range(300):
        images._metric(f"synthetic-{i}", phase="done")
    assert len(images._diagnostics) == 256
    assert "synthetic-0" not in images._diagnostics
    assert client.get("/api/images/not-a-job/diagnostics").status_code == 404
    assert client.put("/api/images/prompt-settings", json={"context_tokens": 4097}).status_code == 422


def test_batch_renders_in_one_gpu_swap(client, fake, comfy, monkeypatch):
    adv = new_adv(client, opening="Start.")
    unloads = []

    async def unload_all():
        unloads.append(1)
        return []

    monkeypatch.setattr(fake, "unload_owned", unload_all, raising=False)
    # hold the worker in prompting so three jobs pile up, then let it go
    gate = __import__("asyncio").Event()
    real = images.write_prompt

    async def slow_prompt(*a, **k):
        await gate.wait()
        return await real(*a, **k)

    monkeypatch.setattr(images, "write_prompt", slow_prompt)
    ids = [client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()["id"] for _ in range(3)]
    client.portal.call(gate.set)
    for i in ids:
        assert wait_job(client, adv, i)["status"] == "done"
    assert len(unloads) == 1  # one unload for the whole batch
