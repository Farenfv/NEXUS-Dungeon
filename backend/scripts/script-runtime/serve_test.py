"""Isolated test-only router registration. Never invoke against production data."""
import os
from pathlib import Path
import sys

backend = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(backend))
assert os.environ.get("NEXUS_FAKE_MODEL") == "1"
assert "nexus-mechanics-ui-" in os.environ.get("NEXUS_DB_PATH", "")
from app.main import app
from app.routers.mechanics import router
app.include_router(router, prefix="/api")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8441)
