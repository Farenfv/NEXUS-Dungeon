"""Narrator configuration uses existing weights and verifies actual readback."""
import importlib.util
from pathlib import Path
import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/configure_narrator.py"


def load():
    spec = importlib.util.spec_from_file_location("configure_narrator_test", SCRIPT)
    assert spec and spec.loader
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def manifest():
    return {"layers": [
        {"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:" + "a" * 64},
        {"mediaType": "application/vnd.ollama.image.projector", "digest": "sha256:" + "b" * 64},
    ]}


def test_plan_reuses_exact_weights_and_skips_unused_vision_projector():
    m = load()
    plan = m.build_plan(manifest(), "nexus-orion-story")
    assert plan["files"] == {"narrator.gguf": "sha256:" + "a" * 64}
    assert "from" not in plan
    assert plan["model"] == "nexus-orion-story"
    assert plan["parameters"]["num_predict"] == 160
    assert ".Messages" in plan["template"]
    assert ".IsThinkSet" in plan["template"] and ".Think" in plan["template"]
    assert "<|channel>thought\n<channel|>" in plan["template"]
    # A trailing assistant message must stay open for prefill continuation.
    assert '{{ if and $last (eq $m.Role "assistant") }}' in plan["template"]


@pytest.mark.parametrize("digest", ["sha256:bad", "../escape", "A" * 64])
def test_bad_source_digest_is_not_repaired(digest):
    m = load()
    data = manifest()
    data["layers"][0]["digest"] = digest
    with pytest.raises(ValueError):
        m.build_plan(data, "nexus-orion-story")


def test_existing_alias_is_never_overwritten():
    m = load()
    seen = []
    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"models": [{"name": "nexus-orion-story:latest"}]})
    with httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="already exists"):
            m.apply_plan(client, m.build_plan(manifest(), "nexus-orion-story"))
    assert seen == ["/api/tags"]


def test_creation_is_not_success_until_exact_template_is_read_back():
    m = load()
    paths = []
    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/create":
            return httpx.Response(200, json={"status": "success"})
        return httpx.Response(200, json={"template": "wrong", "details": {"family": "gemma4"}})
    with httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="readback"):
            m.apply_plan(client, m.build_plan(manifest(), "nexus-orion-story"))
    assert paths == ["/api/tags", "/api/create", "/api/show"]


def test_creation_is_not_success_until_exact_weight_digest_is_read_back():
    m = load()
    plan = m.build_plan(manifest(), "nexus-orion-story")
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/create":
            return httpx.Response(200, json={"status": "success"})
        return httpx.Response(200, json={"template": plan["template"],
            "details": {"family": "gemma4", "format": "gguf"}, "capabilities": ["completion", "thinking"],
            "modelfile": "FROM C:/fixture/blobs/sha256-" + "b" * 64})
    with httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="readback"):
            m.apply_plan(client, plan)
