"""Ollama adapter: sentence-finish continuation must continue, not start a new reply."""
import asyncio
import json

import httpx

from app.adapters import ollama_adapter

REAL_CLIENT = httpx.AsyncClient
from app.adapters.ollama_adapter import OllamaAdapter, render_gemma4_continuation

MSGS = [{"role": "system", "content": "Narrate."}, {"role": "user", "content": "> You climb."},
        {"role": "assistant", "content": "The stairs wind up, and above you"}]


def run(monkeypatch, renderer, messages):
    seen = []

    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"renderer": renderer} if renderer else {"template": "x"})
        key = "response" if request.url.path == "/api/generate" else "message"
        frames = [{key: " a bell tolls." if key == "response" else {"content": " a bell tolls."}},
                  {"done": True, "done_reason": "stop", "eval_count": 4}]
        return httpx.Response(200, content="\n".join(json.dumps(f) for f in frames) + "\n")

    real = REAL_CLIENT
    monkeypatch.setattr(ollama_adapter.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def go():
        adapter = OllamaAdapter()
        return [e async for e in adapter.chat_events(messages, "m", max_tokens=48, num_ctx=4096)]
    return asyncio.run(go()), seen


def test_gemma4_renderer_continuation_uses_open_raw_turn(monkeypatch):
    events, seen = run(monkeypatch, "gemma4-large", MSGS)
    assert [p for p, _ in seen] == ["/api/show", "/api/generate"]
    body = seen[1][1]
    assert body["raw"] is True and body["options"]["num_predict"] == 48 and body["options"]["num_ctx"] == 4096
    assert body["prompt"].endswith("<|turn>model\n<|channel>thought\n<channel|>The stairs wind up, and above you")
    assert "<|turn>user\n> You climb.<turn|>\n" in body["prompt"]
    assert "".join(e.text for e in events) == " a bell tolls."
    assert events[-1].done and events[-1].finish_reason == "stop"


def test_other_templates_keep_chat_prefill_and_normal_turns_skip_show(monkeypatch):
    _, seen = run(monkeypatch, None, MSGS)
    assert [p for p, _ in seen] == ["/api/show", "/api/chat"]
    assert seen[1][1]["messages"][-1] == MSGS[-1]
    _, seen = run(monkeypatch, "gemma4-large", MSGS[:-1])
    assert [p for p, _ in seen] == ["/api/chat"], "ordinary turns must not change path or add a request"


def test_render_maps_assistant_history_to_model_role():
    text = render_gemma4_continuation([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
                                       {"role": "user", "content": "c"}, {"role": "assistant", "content": "d"}])
    assert text == ("<bos><|turn>user\na<turn|>\n<|turn>model\nb<turn|>\n<|turn>user\nc<turn|>\n"
                    "<|turn>model\n<|channel>thought\n<channel|>d")
