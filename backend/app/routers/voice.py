"""Read-only voice endpoints.

Story audio is addressed by saved passage IDs. Two bounded exceptions take
text: a fixed preview sample per preset, and Ask Narrator answers (which are
never saved), both capped and chunked exactly like story passages.
"""

import asyncio
import hashlib
import logging

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import aliased

from .. import db, voice
from ..models import Adventure, Message, Turn

router = APIRouter(tags=["voice"])
log = logging.getLogger("nexus.voice")
_NO_STORE = {"Cache-Control": "no-store"}


PREVIEW_TEXT = ("The lantern light trembled as the old door groaned open. “You took your time,” came a voice from "
                "the dark, low and amused. Somewhere below, the sea kept its slow and patient rhythm.")
MAX_TEXT = 4000


async def _preset() -> str:
    from ..settings import get_setting
    key = await get_setting("voice_preset", voice.DEFAULT_PRESET)
    return key if key in voice.PRESETS else voice.DEFAULT_PRESET


class CastPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    speakers: dict[str, str] = Field(max_length=voice.MAX_SPEAKERS)

    def assignments(self) -> voice.Assignments:
        if any(not voice.valid_speaker_name(name) or key not in voice.PRESETS
               for name, key in self.speakers.items()):
            raise HTTPException(422, "Use exact speaker names and installed voice preset keys.")
        return tuple(sorted(self.speakers.items()))


async def _saved_plan(aid: str, passage_id: str, assignments: voice.Assignments = ()) -> tuple[tuple[str, ...], str, str]:
    # Walk just the active ancestor IDs in SQLite. UNION (not UNION ALL) also
    # terminates if an imported/manually repaired tree happens to have a cycle.
    ancestors = select(Adventure.head_id.label("id")).where(Adventure.id == aid).cte(recursive=True)
    child = aliased(Message)
    ancestors = ancestors.union(select(child.parent_id).join(ancestors, child.id == ancestors.c.id)
                                .where(child.adventure_id == aid, child.parent_id.is_not(None)))
    saved_turn = (select(Turn.id).where(Turn.adventure_id == aid, Turn.message_id == Message.id)
                  .order_by(Turn.updated_at.desc(), Turn.id.desc()).limit(1).correlate(Message).scalar_subquery())
    stmt = (select(Message.content, Turn.status, Turn.result).outerjoin(
        Turn, (Turn.id == saved_turn) & (Turn.partial_text == Message.content))
        .where(Message.adventure_id == aid, Message.id == passage_id, Message.role == "ai",
               Message.id.in_(select(ancestors.c.id))))
    async with db.SessionLocal() as session:
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise HTTPException(404, "Saved AI passage not found on the active branch.")
    text, status, result = row
    result = result or {}
    interrupted = (status in {"stopped", "error", "interrupted"} or bool(result.get("stopped"))
                   or result.get("finish_reason") in {"length", "max_tokens", "cancelled", "error", "stream_interrupted"})
    key = await _preset()
    return (voice.split_chunks(text, interrupted=interrupted),
            voice.plan_version(aid, passage_id, text, interrupted, key, assignments), key)


async def _disconnect(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


@router.get("/voice/status")
async def status(response: Response):
    response.headers.update(_NO_STORE)
    ready, detail = voice.readiness(db.STORE_DIR)
    chosen = voice.preset(await _preset())
    return {"ready": ready, "preset": chosen.name, "preset_key": chosen.key, "detail": detail}


@router.get("/voice/presets")
async def presets():
    current = await _preset()
    return [{"key": p.key, "name": p.name, "description": p.description, "selected": p.key == current}
            for p in voice.PRESETS.values()]


@router.get("/adventures/{aid}/voice/{passage_id}")
async def plan(aid: str, passage_id: str, response: Response):
    return await _manifest(aid, passage_id, response)


@router.post("/adventures/{aid}/voice/{passage_id}/cast")
async def cast_plan(aid: str, passage_id: str, body: CastPreferences, response: Response):
    return await _manifest(aid, passage_id, response, body.assignments())


async def _manifest(aid: str, passage_id: str, response: Response, assignments: voice.Assignments = ()):
    response.headers.update(_NO_STORE)
    chunks, version, _ = await _saved_plan(aid, passage_id, assignments)
    return {"chunks": len(chunks), "version": version}


@router.get("/adventures/{aid}/voice/{passage_id}/{index}", response_class=Response,
            responses={200: {"content": {"audio/wav": {}}}})
async def audio(aid: str, passage_id: str, index: int, request: Request,
                version: str = Query(max_length=128)):
    return await _saved_audio(aid, passage_id, index, request, version)


@router.post("/adventures/{aid}/voice/{passage_id}/cast/{index}", response_class=Response,
             responses={200: {"content": {"audio/wav": {}}}})
async def cast_audio(aid: str, passage_id: str, index: int, body: CastPreferences, request: Request,
                     version: str = Query(max_length=128)):
    return await _saved_audio(aid, passage_id, index, request, version, body.assignments())


async def _saved_audio(aid: str, passage_id: str, index: int, request: Request, version: str,
                       assignments: voice.Assignments = ()) -> Response:
    disconnect = asyncio.create_task(_disconnect(request))
    try:
        # Let an already-buffered http.disconnect win before SQL or native work.
        await asyncio.sleep(0)
        if disconnect.done():
            raise voice.VoiceCancelled
        chunks, current, key = await _saved_plan(aid, passage_id, assignments)
        if current != version:
            raise HTTPException(409, "Passage changed. Request a new voice plan.")
        if not 0 <= index < len(chunks):
            raise HTTPException(404, "Voice chunk not found.")
        service: voice.VoiceService = request.app.state.voice_service
        data = await service.synthesize(chunks[index], disconnect, key, assignments=assignments,
                                        cache_key=(current, index))
        _, current, _ = await _saved_plan(aid, passage_id, assignments)
        if disconnect.done():
            raise voice.VoiceCancelled
        if current != version:
            raise HTTPException(409, "Passage changed. Request a new voice plan.")
        return Response(data, media_type="audio/wav", headers=_NO_STORE)
    except voice.VoiceCancelled:
        raise HTTPException(499, "Voice request cancelled.") from None
    except voice.VoiceUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except (RuntimeError, OSError, ValueError, ImportError) as exc:
        # Native errors may include story text or filesystem paths. Don't emit
        # the message or a traceback in the HTTP response or server log.
        log.warning("Offline voice failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Offline voice synthesis failed.") from None
    finally:
        disconnect.cancel()
        await asyncio.gather(disconnect, return_exceptions=True)



async def _render(request: Request, text: str, key: str) -> Response:
    disconnect = asyncio.create_task(_disconnect(request))
    try:
        await asyncio.sleep(0)
        if disconnect.done():
            raise voice.VoiceCancelled
        service: voice.VoiceService = request.app.state.voice_service
        data = await service.synthesize(text, disconnect, key)
        return Response(data, media_type="audio/wav", headers=_NO_STORE)
    except voice.VoiceCancelled:
        raise HTTPException(499, "Voice request cancelled.") from None
    except voice.VoiceUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except (RuntimeError, OSError, ValueError, ImportError) as exc:
        log.warning("Offline voice failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Offline voice synthesis failed.") from None
    finally:
        disconnect.cancel()
        await asyncio.gather(disconnect, return_exceptions=True)


@router.get("/voice/preview/{key}/{index}", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
async def preview(key: str, index: int, request: Request):
    if key not in voice.PRESETS:
        raise HTTPException(404, "Unknown voice preset.")
    chunks = voice.split_chunks(PREVIEW_TEXT)
    if not 0 <= index < len(chunks):
        raise HTTPException(404, "Voice chunk not found.")
    return await _render(request, chunks[index], key)


@router.get("/voice/preview/{key}")
async def preview_plan(key: str):
    if key not in voice.PRESETS:
        raise HTTPException(404, "Unknown voice preset.")
    return {"chunks": len(voice.split_chunks(PREVIEW_TEXT)), "version": key}


class SpeakText(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)


def _text_plan(text: str, key: str) -> tuple[tuple[str, ...], str]:
    chunks = voice.split_chunks(voice.speakable(voice.speech_source(text)))
    digest = hashlib.sha256(f"{voice.PLAN_REV}\0{key}\0{text}".encode("utf-8")).hexdigest()
    return chunks, digest


@router.post("/voice/text")
async def text_plan(body: SpeakText):
    chunks, version = _text_plan(body.text, await _preset())
    return {"chunks": len(chunks), "version": version}


@router.post("/voice/text/{index}", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
async def text_audio(index: int, body: SpeakText, request: Request, version: str = Query(max_length=128)):
    key = await _preset()
    chunks, current = _text_plan(body.text, key)
    if current != version:
        raise HTTPException(409, "Voice changed. Request a new voice plan.")
    if not 0 <= index < len(chunks):
        raise HTTPException(404, "Voice chunk not found.")
    return await _render(request, chunks[index], key)
