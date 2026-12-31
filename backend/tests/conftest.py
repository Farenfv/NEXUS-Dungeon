import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import pytest

# Point the app at a throwaway DB *before* it is imported.
_tmp = Path(tempfile.mkdtemp(prefix="nexus-test-"))
os.environ["NEXUS_DB_PATH"] = str(_tmp / "test.db")
os.environ["NEXUS_NO_AUTO_BACKUP"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import generation, memory  # noqa: E402
from app.adapters.base import ModelAdapter  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ImageAsset  # noqa: E402


class FakeAdapter(ModelAdapter):
    name = "fake"

    def __init__(self):
        self.calls: list[list[dict]] = []
        self.background: list[list[dict]] = []
        self.counter = 0
        self.ctx_seen: set = set()
        self.reply_text: str | None = None
        self.state_reply = {"location": "Old Mill", "inventory": ["torch"], "npcs": [{"name": "Vex", "status": "wary"}], "facts": "The mill is haunted"}

    async def is_available(self):
        return True

    async def list_models(self):
        return ["fake-model"]

    async def chat_stream(self, messages, model, temperature=0.9, top_p=0.95, max_tokens=512, num_ctx=None):
        self.calls.append(messages)
        self.ctx_seen.add(num_ctx)
        self.counter += 1
        text = self.reply_text or f"Reply {self.counter} from the narrator."
        for index, word in enumerate(text.split(" ")):
            yield (" " if index else "") + word

    async def complete(self, messages, model, temperature=0.3, max_tokens=512, num_ctx=None, json_mode=False):
        self.background.append(messages)
        self.ctx_seen.add(num_ctx)
        if json_mode:
            return json.dumps(self.state_reply)
        if "Combine" in messages[-1]["content"]:
            return f"MERGED SUMMARY {len(self.background)}"
        return f"SUMMARY {len(self.background)}"


@pytest.fixture()
def fake():
    adapter = FakeAdapter()
    generation.set_adapter(adapter)
    return adapter


class _OfflineComfy:
    """Default image backend in tests: never touches a real ComfyUI. Tests
    that exercise rendering monkeypatch their own fake over this one."""

    def __init__(self, cfg):
        self.cfg = cfg

    async def is_up(self):
        return False

    async def ensure_running(self):
        raise RuntimeError("offline test ComfyUI")

    async def check_models(self):
        return []

    async def render(self, *args, **kwargs):
        raise RuntimeError("offline test ComfyUI")

    async def free(self):
        return None


@pytest.fixture(autouse=True)
def _no_real_comfy(monkeypatch):
    from app import images
    monkeypatch.setattr(images, "Comfy", _OfflineComfy)


def _drop_unfinished_images():
    """All tests share one database, and the image worker resumes unfinished
    jobs at startup. Without this, a picture left by an earlier test runs
    ahead of the current test's own job."""
    with closing(sqlite3.connect(os.environ["NEXUS_DB_PATH"])) as db, db:
        table = ImageAsset.__tablename__
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone():
            db.execute(f"DELETE FROM {table} WHERE status IN ('queued', 'prompting', 'waiting_gpu', 'rendering')")


@pytest.fixture()
def client(fake):
    _drop_unfinished_images()
    with TestClient(app) as c:
        c.wait_memory = lambda: c.portal.call(memory.wait_idle)
        yield c


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", default=False,
                     help="also run tests that hit real online services (Discover providers)")
