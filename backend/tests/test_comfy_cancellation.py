"""Actual Comfy transport exercised against httpx.MockTransport, not a service."""
import asyncio
import inspect
import json

import httpx
import pytest

from app.comfy import Comfy, ComfyError


@pytest.mark.parametrize("running", [False, True])
def test_cancel_is_prompt_scoped_and_running_work_drains(monkeypatch, running):
    assert "cancel_event" in inspect.signature(Comfy.render).parameters, "render needs request-owned cancellation"
    original_client = httpx.AsyncClient
    event = asyncio.Event()
    calls, progress = [], []
    history_polls = 0
    removed = False
    async def respond(request):
        nonlocal history_polls, removed
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        calls.append((path, body))
        if path == "/prompt":
            event.set()  # cancellation races the submission acknowledgement
            return httpx.Response(200, json={"prompt_id": "owned-prompt"})
        if path == "/queue" and request.method == "GET":
            own = [[1, "owned-prompt", {}]] if not removed else []
            return httpx.Response(200, json={"queue_running": own if running else [],
                "queue_pending": [[2, "unrelated-prompt", {}]] + ([] if running else own)})
        if path == "/queue" and request.method == "POST":
            assert body == {"delete": ["owned-prompt"]}
            removed = True
            return httpx.Response(200, json={})
        if path == "/history/owned-prompt":
            history_polls += 1
            if running and history_polls > 1:
                return httpx.Response(200, json={"owned-prompt": {"status": {"completed": True, "status_str": "success"},
                    "outputs": {"9": {"images": [{"filename": "discard.png", "subfolder": "", "type": "temp"}]}}}})
            return httpx.Response(200, json={})
        raise AssertionError(f"unexpected request {request.method} {path}")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs))
    async def check():
        comfy = Comfy({})
        with pytest.raises(ComfyError, match="[Cc]ancel"):
            await comfy.render("An adult sailor beside a lighthouse.", 832, 1216, seed=7,
                cancel_event=event, progress=lambda **row: progress.append(row), poll_interval=.001)
        await comfy.free()  # must not free models for unrelated queued work
    asyncio.run(check())
    assert not any(path in ("/interrupt", "/free", "/view") for path, _ in calls)
    assert removed is (not running)
    if running:
        assert history_polls >= 2
        assert any(row.get("cancellation_draining") for row in progress)


def test_cancel_missing_remote_prompt_does_not_wait_forever(monkeypatch):
    original_client = httpx.AsyncClient
    event = asyncio.Event()
    async def respond(request):
        if request.url.path == "/prompt":
            event.set()
            return httpx.Response(200, json={"prompt_id": "lost-prompt"})
        if request.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        return httpx.Response(200, json={})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs))
    async def check():
        with pytest.raises(ComfyError, match="[Cc]ancel"):
            await asyncio.wait_for(Comfy({}).render("A sailboat.", 1024, 1024, cancel_event=event, poll_interval=.001), .1)
    asyncio.run(check())


def test_cancel_before_submission_has_no_remote_side_effect(monkeypatch):
    assert "cancel_event" in inspect.signature(Comfy.render).parameters
    event = asyncio.Event()
    event.set()
    async def check():
        with pytest.raises(ComfyError, match="[Cc]ancel"):
            await Comfy({}).render("A sailboat.", 1024, 1024, cancel_event=event)
    asyncio.run(check())


def test_cancel_during_reference_upload_does_not_submit_or_upload_the_next_portrait(monkeypatch):
    original_client = httpx.AsyncClient
    event = asyncio.Event()
    calls = []

    async def respond(request):
        calls.append(request.url.path)
        if request.url.path == "/upload/image":
            event.set()
            return httpx.Response(200, json={"name": "uploaded.png", "subfolder": "nexus"})
        return httpx.Response(400, text="unexpected prompt submission")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original_client(transport=httpx.MockTransport(respond), **kw))

    async def check():
        with pytest.raises(ComfyError, match="Cancelled before ComfyUI submission"):
            await Comfy({}).render("Two people in an inn.", 1024, 1024, references=[b"one", b"two"], cancel_event=event)

    asyncio.run(check())
    assert calls == ["/upload/image"]


@pytest.mark.parametrize(("image", "ext", "mime"), [
    (b"\xff\xd8\xff\xe0fixture", b"jpg", b"image/jpeg"),
    (b"RIFF\x00\x00\x00\x00WEBPfixture", b"webp", b"image/webp"),
])
def test_reference_upload_preserves_imported_image_formats(monkeypatch, image, ext, mime):
    async def respond(request):
        body = await request.aread()
        assert image in body and mime in body and b'.' + ext + b'"' in body
        return httpx.Response(200, json={"name": "fixture." + ext.decode(), "subfolder": "nexus"})

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            name = await Comfy({}).upload_reference(client, image)
        assert name == "nexus/fixture." + ext.decode() + " [temp]"

    asyncio.run(check())
