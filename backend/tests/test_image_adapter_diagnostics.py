"""Provider responses are mocked; no sockets, models or GPU are used."""
import asyncio
import json

import httpx

from app.adapters.ollama_adapter import OllamaAdapter
from tests.conftest import FakeAdapter


def test_completion_diagnostics_are_request_local_and_legacy_compatible(monkeypatch):
    legacy = FakeAdapter()
    assert callable(getattr(legacy, "complete_with_diagnostics", None)), "missing backward-compatible completion result seam"
    result = asyncio.run(legacy.complete_with_diagnostics([{"role": "user", "content": "A sailboat."}], "fake"))
    assert result.text and result.diagnostics == {}
    original_client = httpx.AsyncClient
    async def respond(request):
        body = json.loads(request.content)
        count = 11 if body["model"] == "first" else 22
        await asyncio.sleep(0 if count == 22 else .01)
        return httpx.Response(200, json={"message": {"content": body["model"]}, "done": True,
            "done_reason": "stop", "total_duration": 2_000_000_000, "load_duration": 300_000_000,
            "prompt_eval_duration": 500_000_000, "eval_duration": 1_000_000_000,
            "prompt_eval_count": count, "eval_count": count + 3})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs))
    async def check():
        adapter = OllamaAdapter()
        first, second = await asyncio.gather(*[
            adapter.complete_with_diagnostics([{"role": "user", "content": "A lighthouse."}], model, num_ctx=32768)
            for model in ("first", "second")])
        assert first.text == "first" and second.text == "second"
        assert first.diagnostics["prompt_eval_count"] == 11
        assert second.diagnostics["prompt_eval_count"] == 22
        assert first.diagnostics["provider_total_seconds"] == 2.0
        assert first.diagnostics["load_seconds"] == .3
        assert first.diagnostics["prompt_eval_seconds"] == .5
        assert first.diagnostics["eval_seconds"] == 1.0
        assert first.diagnostics["finish_reason"] == "stop"
        assert await adapter.complete([], "first") == "first", "string-only public API must survive"
    asyncio.run(check())


def test_unload_owned_never_ejects_an_unrelated_model(monkeypatch):
    adapter = OllamaAdapter()
    assert callable(getattr(adapter, "unload_owned", None)), "image batches need a scoped unload seam"
    original_client = httpx.AsyncClient
    posts = []
    loaded = ["nexus-model:latest", "unrelated-server:latest"]
    async def respond(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "A harbor."}})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": x} for x in loaded]})
        body = json.loads(request.content)
        posts.append(body)
        loaded.remove(body["model"])
        return httpx.Response(200, json={"done": True})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs))
    async def check_owned():
        await adapter.complete([], "nexus-model")
        assert await adapter.unload_owned() == ["nexus-model:latest"]
        assert loaded == ["unrelated-server:latest"]
        assert posts == [{"model": "nexus-model:latest", "keep_alive": 0}]
    asyncio.run(check_owned())
