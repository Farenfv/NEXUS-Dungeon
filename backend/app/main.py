import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import aid_bridge, aid_wizard, backups, discover, generation, images, transfer
from .db import STORE_DIR, SessionLocal, init_db
from .routers.adventures import router as adventures_router
from .routers.lore import router as lore_router
from .routers.manuscript import router as manuscript_router
from .routers.mechanics import router as mechanics_router
from .routers.memory import router as memory_router
from .routers.scenarios import router as scenarios_router
from .routers.voice import router as voice_router
from .routers.ask import router as ask_router
from .seed import seed_scenarios
from .settings import router as settings_router
from .voice import VoiceService


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.environ.get("NEXUS_FAKE_MODEL") == "1":
        from .adapters.fake_adapter import FakeAdapter

        generation.set_adapter(FakeAdapter())
        logging.getLogger("nexus").warning("NEXUS_FAKE_MODEL=1: using the deterministic test model")
    if os.environ.get("NEXUS_FAKE_DISCOVER") == "1":
        from . import fake_discover

        fake_discover.install()
        logging.getLogger("nexus").warning("NEXUS_FAKE_DISCOVER=1: Discover uses canned test data, not the real sites")
    migrated = await init_db()
    from . import turns
    await turns.reconcile_interrupted()
    if migrated["from"] != migrated["to"]:
        logging.getLogger("nexus").warning("database schema v%s -> v%s (backup: %s)", migrated["from"], migrated["to"],
                                           migrated["backup"])
    async with SessionLocal() as session:
        await seed_scenarios(session)
    await images.start_worker()
    from sqlalchemy import select
    from . import memory
    from .models import Adventure

    async with SessionLocal() as session:
        latest_id = await session.scalar(select(Adventure.id).order_by(Adventure.updated_at.desc()).limit(1))
    if latest_id:
        memory.request_prewarm(latest_id)
    if os.environ.get("NEXUS_NO_AUTO_BACKUP") != "1":
        await backups.start_scheduler()
    app.state.voice_service = VoiceService(STORE_DIR)
    try:
        yield
    finally:
        await app.state.voice_service.close()
    await backups.stop_scheduler()
    await images.stop_worker()
    await memory.stop_prewarm()
    await memory.stop_updates()
    # Finishing memory may schedule another speculative story prefill.
    await memory.stop_prewarm()
    # Embedding workers also own SQLite sessions; let them finish before
    # disposing the engine so a quick close cannot strand a checked-out handle.
    await memory.wait_semantic_idle()
    from .db import engine

    await engine.dispose()


app = FastAPI(title="NEXUS Dungeon", version="1.1.3", lifespan=lifespan)

# Timestamped diagnostics in logs/backend.log (previously bare messages).
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for _name in ("app", "nexus"):
    logging.getLogger(_name).setLevel(logging.INFO)


@app.exception_handler(Exception)
async def _unexpected(request, exc):
    """No bare 'Internal Server Error': say what happened and where to look."""
    import uuid as _uuid
    from datetime import datetime as _dt
    from fastapi.responses import JSONResponse
    from sqlalchemy.exc import OperationalError

    ref = _uuid.uuid4().hex[:8]
    stamp = _dt.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(exc, OperationalError) and "locked" in str(exc).lower():
        logging.getLogger("nexus").warning("[%s] %s %s: database busy: %s", ref, request.method, request.url.path, exc)
        return JSONResponse({"detail": f"The story database was busy (ref {ref}, {stamp}). Nothing was lost; try again in a moment."},
                            status_code=503, headers={"Retry-After": "3"})
    logging.getLogger("nexus").exception("[%s] %s %s failed", ref, request.method, request.url.path)
    return JSONResponse({"detail": f"Unexpected server error (ref {ref}, {stamp}): {type(exc).__name__}. "
                                   "Details are in logs/backend.log under this reference."}, status_code=500)

# Local-first: only the Vite dev server (and same-origin prod build) may call this.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(adventures_router, prefix="/api")
app.include_router(lore_router, prefix="/api")
app.include_router(scenarios_router, prefix="/api")
app.include_router(memory_router, prefix="/api")
app.include_router(settings_router, prefix="/api")
app.include_router(images.router, prefix="/api")
app.include_router(transfer.router, prefix="/api")
app.include_router(backups.router, prefix="/api")
app.include_router(discover.router, prefix="/api")
app.include_router(aid_wizard.router, prefix="/api")
app.include_router(aid_bridge.router, prefix="/api")
app.include_router(mechanics_router, prefix="/api")
app.include_router(voice_router, prefix="/api")
app.include_router(ask_router, prefix="/api")
app.include_router(manuscript_router, prefix="/api")
from .aid_repair import router as aid_repair_router  # noqa: E402
app.include_router(aid_repair_router, prefix="/api")


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/build-info")
async def build_identity():
    from .build_info import build_info
    return build_info()
