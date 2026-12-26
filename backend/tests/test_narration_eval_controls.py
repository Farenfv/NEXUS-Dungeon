"""Request-local, explicitly opted-in evaluator controls; no real provider."""
import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/evaluate_narration.py"


def module():
    spec = importlib.util.spec_from_file_location("nexus_eval_controls", SCRIPT)
    assert spec and spec.loader
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_explicit_controls_are_sent_and_recorded_without_settings_writes(tmp_path):
    ev = module()
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "fixture"}]})
        return httpx.Response(200, content=json.dumps({"message": {"content": "The lamp glows."}, "done": True, "done_reason": "stop", "eval_count": 4}) + "\n")

    result = asyncio.run(ev.run_evaluation(ev.build_cases()[:1], model="fixture", output=tmp_path / "run.json",
        context_tokens=4096, batch_tokens=128, temperature=0.9, thinking=False,
        transport=httpx.MockTransport(handler)))
    assert [request.url.path for request in seen] == ["/api/tags", "/api/chat"]
    payload = json.loads(seen[1].content)
    assert payload["options"] == {"num_predict": 160, "temperature": 0.9, "top_p": 0.95, "num_ctx": 4096, "num_batch": 128}
    assert payload["think"] is False
    assert "keep_alive" not in payload
    assert result["generation_controls"] == {"context_tokens": 4096, "batch_tokens": 128, "temperature": 0.9, "thinking": False}
    assert result["cases"][0]["raw_output"] == "The lamp glows."


@pytest.mark.parametrize("control", [{"context_tokens": 100}, {"batch_tokens": 0}, {"temperature": 3}, {"thinking": "false"}])
def test_invalid_controls_fail_before_network_and_output(tmp_path, control):
    ev = module()
    def denied(request):
        raise AssertionError("Invalid controls must not reach the provider")
    with pytest.raises(ValueError):
        asyncio.run(ev.run_evaluation(ev.build_cases()[:1], model="fixture", output=tmp_path / "bad.json",
            transport=httpx.MockTransport(denied), **control))
    assert not (tmp_path / "bad.json").exists()


def test_hidden_reasoning_is_counted_not_recorded_as_story(tmp_path):
    ev = module()
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "fixture"}]})
        frames = [{"message": {"thinking": "synthetic private planning"}}, {"message": {"content": "The lamp glows."}, "done": True, "done_reason": "stop"}]
        return httpx.Response(200, content="\n".join(json.dumps(f) for f in frames) + "\n")
    result = asyncio.run(ev.run_evaluation(ev.build_cases()[:1], model="fixture", output=tmp_path / "hidden.json", transport=httpx.MockTransport(handler)))
    row = result["cases"][0]
    assert row["raw_output"] == "The lamp glows."
    assert row["thinking_characters"] == len("synthetic private planning")
    assert "synthetic private planning" not in (tmp_path / "hidden.json").read_text()
