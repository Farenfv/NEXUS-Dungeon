"""Playwright ASGI entry point: exercise the app without live providers."""
import os
from pathlib import Path

root = Path(os.environ.get("NEXUS_E2E_DIR", "")).resolve()
if (not root.name.startswith("nexus-e2e-") or not root.is_dir()
        or Path(os.environ.get("NEXUS_DB_PATH", "")).resolve() != root / "e2e.db"
        or os.environ.get("NEXUS_FAKE_MODEL") != "1"
        or os.environ.get("NEXUS_FAKE_DISCOVER") != "1"):
    raise RuntimeError("Playwright requires a disposable database and fake providers")

from app import images
from app.comfy import ComfyError
from app.main import app


class OfflineComfy:
    def __init__(self, _config):
        pass

    async def is_up(self):
        return False

    async def ensure_running(self):
        raise ComfyError("ComfyUI is disabled during Playwright tests")


# Background portraits can enqueue without going through browser route mocks.
images.Comfy = OfflineComfy
