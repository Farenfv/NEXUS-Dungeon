import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from app import generation, settings


def test_automatic_narrator(monkeypatch):
    adapter = generation.OllamaAdapter()
    monkeypatch.setattr(generation, "_adapter", adapter)
    monkeypatch.setattr(settings, "get_setting", AsyncMock(return_value="default:7b"))
    adapter.list_models = AsyncMock(return_value=["default:7b", "active:latest", "nomic-embed-text:latest"])
    adapter.loaded_narrators = AsyncMock(return_value=["nomic-embed-text:latest", "active"])
    story = SimpleNamespace(model_name="missing:latest")
    def resolve(requested=None):
        return asyncio.run(generation.resolve_model(requested, story))
    assert resolve() == "active:latest"
    assert story.model_name == "missing:latest"
    assert resolve("default:7b") == "default:7b"
    assert resolve("missing:latest") is None
    story.model_name = "default:7b"
    assert resolve() == "default:7b"
    story.model_name = ""
    assert resolve() == "active:latest"
    adapter.loaded_narrators.return_value = []
    assert resolve() == "default:7b"
    adapter.list_models.return_value = ["nomic-embed-text:latest"]
    assert resolve() is None
    adapter.list_models.return_value = []
    assert resolve() is None
