"""Adventure export/import, readable story exports, and character-card
import/export.

Archive format (`.nexus.zip`):
    adventure.json      — see export_bundle(); "format": "nexus-adventure"
    images/<id>.png     — finished images referenced by adventure.json

A bare `adventure.json` (no images) can be imported too. Imports always get
fresh IDs, so the same file can be imported twice without clashing.
Version 2 adds typed, branch-local RPG and world economy carries. Exports
without portable carries remain v1. Authored scripts and script state are
not portable archive data.
"""

import base64
import html
import io
import json
import math
import re
import struct
import uuid
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import cards, mechanics, turns
from .db import SCHEMA_VERSION, STORE_DIR, get_session
from .defaults import DEFAULT_NARRATION_TOKENS
from .experiences import EXPERIENCE_MODES, Experience, Mode
from .images import IMAGE_DIR
from .observations import MAX_PER_PASSAGE, Observation
from .models import CHARACTER_FIELDS, Adventure, Character, ImageAsset, Message, Scenario, StateSnapshot, Summary, WorldEntry
from .prompting import format_user_turn
from .routers.world_simulation import MAX_HOURS, MAX_STOCK, Resource as WorldResource
from .schemas import AdventureOut, CanonEntry, CharacterOut, ScenarioOut, WorldEntryOut
from .story import load_tree

router = APIRouter()

FORMAT = "nexus-adventure"
FORMAT_VERSION = 2
APP_VERSION = "0.5.0"
COVER_DIR = STORE_DIR / "covers"

MAX_UPLOAD = 1024 * 1024 * 1024  # 1 GB archive
MAX_JSON = 200 * 1024 * 1024
MAX_IMAGE = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED = 3 * 1024 * 1024 * 1024
MAX_MESSAGES = 250_000
MAX_JSON_DEPTH = 64
_IMG_NAME = re.compile(r"^images/([0-9a-fA-F-]{36})\.png$")

ADVENTURE_FIELDS = (
    "title", "mode", "model_name", "system_prompt", "description", "plot_essentials", "authors_note", "temperature",
    "max_tokens", "context_tokens", "track_state", "auto_summarize", "content_rating", "image_style",
    "auto_illustrate_every",
)
WORLD_FIELDS = ("name", "kind", "content", "keywords", "always_on")


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _parse_dt(v) -> datetime:
    if isinstance(v, str):
        try:
            dt = datetime.fromisoformat(v)
            return dt.replace(tzinfo=None) if dt.tzinfo is None else dt.astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            pass
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _png_size(png: bytes) -> tuple[int, int]:
    if png.startswith(cards.PNG_SIG) and len(png) >= 24 and png[12:16] == b"IHDR":
        return struct.unpack(">II", png[16:24])
    return 0, 0


def _download(content: bytes, filename: str, media_type: str) -> Response:
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    return Response(content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{ascii_name}"'})


async def _adv(session: AsyncSession, adventure_id: str) -> Adventure:
    adv = await session.get(Adventure, adventure_id)
    if not adv:
        raise HTTPException(404, "Adventure not found")
    return adv


async def _read_upload(file: UploadFile, limit: int) -> bytes:
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File too large ({limit // (1024 * 1024)} MB max)")
    if not data:
        raise HTTPException(400, "The file is empty")
    return data


# ================================================================ export


def _matches_rpg_snapshot(message, data, parents, fingerprints) -> bool:
    """Check the complete ancestry and exact content before remapping IDs."""
    if mechanics.text_hash(message.content) != data["canon_hash"]:
        return False
    current = parents[message.id]
    for item in reversed(data["anchors"]):
        if current is None or item != fingerprints.get(current):
            return False
        current = parents[current]
    return current is None


def _portable_anchor(message, message_id, parent_id) -> dict:
    # Normalize canon using the archive reader's schema. Dict key order in
    # locally saved canon can differ from newly created/imported CanonEntry.
    node = Message(id=message_id, parent_id=parent_id, role=message.role, action_type=message.action_type,
                   seq=message.seq, content=message.content,
                   canon=[CanonEntry.model_validate(c).model_dump() for c in message.canon or []])
    return turns.anchor(node, include_remember=False)


async def _export_carries(session, adventure_id, messages) -> list[dict]:
    rows = (await session.scalars(select(mechanics.MechanicsCarry).where(
        mechanics.MechanicsCarry.adventure_id == adventure_id))).all()
    if not rows:
        return []
    by_id = {m.id: m for m in messages}
    parents = {m.id: m.parent_id for m in messages}
    fingerprints = {}
    portable = {}
    result = []
    for row in rows:
        message = by_id.get(row.message_id)
        if not message or (message.role, message.action_type) != ("user", "continue"):
            continue
        data = row.data
        # Never export authored scripts or their state. Forks may have both
        # scripted and local carry rows in this same table.
        if mechanics.WORLD_ECONOMY_CARRY in data:
            result.append({"kind": mechanics.WORLD_ECONOMY_CARRY, "message_id": row.message_id,
                           "economy": data[mechanics.WORLD_ECONOMY_CARRY]})
        elif "rpg_resource" in data:
            for item in data["anchors"]:
                aid = item["id"]
                if aid in by_id and aid not in fingerprints:
                    fingerprints[aid] = turns.anchor(by_id[aid], include_remember=False)
            if not _matches_rpg_snapshot(message, data, parents, fingerprints):
                continue
            for item in data["anchors"]:
                aid = item["id"]
                if aid not in portable:
                    portable[aid] = _portable_anchor(by_id[aid], aid, parents[aid])
            result.append({"kind": "rpg_resource", "message_id": row.message_id,
                           "resource": data["rpg_resource"], "anchors": [portable[a["id"]] for a in data["anchors"]],
                           "canon_hash": data["canon_hash"]})
    return sorted(result, key=lambda row: row["message_id"])


async def export_bundle(session: AsyncSession, adv: Adventure) -> tuple[dict, dict[str, bytes]]:
    """The full adventure as a JSON-able dict, plus image files by archive path."""
    q = lambda model: select(model).where(model.adventure_id == adv.id)  # noqa: E731
    messages = (await session.execute(q(Message).order_by(Message.created_at))).scalars().all()
    chars = (await session.execute(q(Character).order_by(Character.created_at))).scalars().all()
    world = (await session.execute(q(WorldEntry).order_by(WorldEntry.created_at))).scalars().all()
    summaries = (await session.execute(q(Summary).order_by(Summary.created_at))).scalars().all()
    snaps = (await session.execute(q(StateSnapshot).order_by(StateSnapshot.created_at))).scalars().all()
    imgs = (await session.execute(q(ImageAsset).where(ImageAsset.status == "done").order_by(ImageAsset.created_at))).scalars().all()
    carries = await _export_carries(session, adv.id, messages)

    files: dict[str, bytes] = {}
    image_rows = []
    for im in imgs:
        path = (IMAGE_DIR / im.filename) if im.filename else None
        arc = None
        if path and path.is_file():
            arc = f"images/{im.id}.png"
            files[arc] = path.read_bytes()
        image_rows.append({
            "id": im.id, "kind": im.kind, "message_id": im.message_id, "character_id": im.character_id,
            "user_prompt": im.user_prompt, "prompt": im.prompt, "width": im.width, "height": im.height, "seed": im.seed,
            "steps": im.steps, "nsfw": im.nsfw, "seconds": im.seconds, "created_at": _iso(im.created_at), "file": arc,
        })

    bundle = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION if carries else 1,
        "app_version": APP_VERSION,
        "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "adventure": {**{f: getattr(adv, f) for f in ADVENTURE_FIELDS}, "id": adv.id, "head_id": adv.head_id,
                      **({"experience": adv.experience} if adv.experience is not None else {}),
                      **({"recommended_experience": adv.recommended_experience} if adv.recommended_experience is not None else {}),
                      **({"experience_base_mode": adv.experience_base_mode} if adv.experience_base_mode is not None else {}),
                      "created_at": _iso(adv.created_at), "updated_at": _iso(adv.updated_at)},
        "messages": [{"id": m.id, "parent_id": m.parent_id, "role": m.role, "action_type": m.action_type,
                      "content": m.content, "seq": m.seq, "created_at": _iso(m.created_at),
                      **({"canon": m.canon} if m.canon else {}),
                      **({"observations": m.observations} if m.observations else {})} for m in messages],
        "characters": [{"id": c.id, "portrait_id": c.portrait_id, "created_at": _iso(c.created_at),
                        "seen_in": c.seen_in, **{f: getattr(c, f) for f in CHARACTER_FIELDS}} for c in chars],
        "world_entries": [{f: getattr(w, f) for f in WORLD_FIELDS} for w in world],
        "summaries": [{"start_id": s.start_id, "end_id": s.end_id, "covered_ids": s.covered_ids or [], "level": s.level,
                       "content": s.content, "edited": s.edited} for s in summaries],
        "state_snapshots": [{"message_id": s.message_id, "state": s.state or {}, "source": s.source,
                             "created_at": _iso(s.created_at)} for s in snaps],
        "images": image_rows,
        **({"mechanics_carries": carries} if carries else {}),
    }
    return bundle, files


def _safe_stem(title: str) -> str:
    return re.sub(r"[^A-Za-z0-9 _-]+", "", title).strip().replace(" ", "_")[:60] or "adventure"


async def _active_path(session: AsyncSession, adv: Adventure) -> list[Message]:
    tree = await load_tree(session, adv.id)
    return tree.path_to(adv.head_id)


def _player(chars) -> str | None:
    for c in chars:
        if c.is_player and c.name.strip():
            return c.name.strip()
    return None


def _readable_turn(m: Message, player: str | None) -> tuple[str, str]:
    """(kind, text) for a passage: kind is 'action' for player do/say, else 'prose'."""
    if m.role == "user" and m.action_type in ("do", "say"):
        return "action", format_user_turn(m.action_type, m.content, player).lstrip("> ").strip()
    return "prose", m.content.strip()


async def export_markdown(session: AsyncSession, adv: Adventure) -> str:
    path = await _active_path(session, adv)
    chars = (await session.execute(select(Character).where(Character.adventure_id == adv.id))).scalars().all()
    player = _player(chars)
    out = [f"# {adv.title}", ""]
    if adv.description.strip():
        out += [f"*{adv.description.strip()}*", ""]
    out += [f"Mode: {adv.mode} · Exported {datetime.now().strftime('%Y-%m-%d %H:%M')} · {len(path)} passages", ""]
    named = [c for c in chars if c.name.strip()]
    if named:
        out += ["## Characters", ""]
        for c in named:
            desc = c.description.strip().replace("\n", " ")
            out.append(f"- **{c.name.strip()}**" + (" (player)" if c.is_player else "") + (f" — {desc}" if desc else ""))
        out.append("")
    out += ["## Story", ""]
    for m in path:
        kind, text = _readable_turn(m, player)
        if not text:
            continue
        if kind == "action":
            out += ["> " + text.replace("\n", "\n> "), ""]
        else:
            out += [text, ""]
    return "\n".join(out).rstrip() + "\n"


_HTML_STYLE = """
body{background:#111318;color:#e5e7eb;font:18px/1.7 Georgia,'Times New Roman',serif;margin:0}
main{max-width:46rem;margin:0 auto;padding:3rem 1.5rem 6rem}
h1{font-size:2.2rem;margin:0 0 .3rem;color:#e9d5ff}
.meta{color:#9ca3af;font:14px system-ui,sans-serif;margin-bottom:2rem}
.desc{font-style:italic;color:#c4b5fd}
h2{font:600 1rem system-ui,sans-serif;text-transform:uppercase;letter-spacing:.08em;color:#a78bfa;margin-top:2.5rem}
.chars li{margin:.3rem 0}
p.prose{margin:0 0 1.1rem;white-space:pre-wrap}
p.action{margin:0 0 1.1rem;color:#c4b5fd;font-style:italic;border-left:3px solid #7c3aed;padding-left:.8rem;white-space:pre-wrap}
figure{margin:0 0 1.5rem}
figure img{max-width:100%;border-radius:8px;display:block}
"""


async def export_html(session: AsyncSession, adv: Adventure, include_images: bool = True) -> str:
    path = await _active_path(session, adv)
    chars = (await session.execute(select(Character).where(Character.adventure_id == adv.id))).scalars().all()
    player = _player(chars)
    pics: dict[str, list[ImageAsset]] = {}
    if include_images:
        rows = (await session.execute(select(ImageAsset).where(
            ImageAsset.adventure_id == adv.id, ImageAsset.status == "done", ImageAsset.kind == "scene",
        ).order_by(ImageAsset.created_at))).scalars().all()
        for im in rows:
            if im.message_id:
                pics.setdefault(im.message_id, []).append(im)
    e = html.escape
    body = [f"<h1>{e(adv.title)}</h1>",
            f'<div class="meta">{e(adv.mode)} · exported {e(datetime.now().strftime("%Y-%m-%d %H:%M"))} · {len(path)} passages</div>']
    if adv.description.strip():
        body.append(f'<p class="desc">{e(adv.description.strip())}</p>')
    named = [c for c in chars if c.name.strip()]
    if named:
        body.append("<h2>Characters</h2><ul class=\"chars\">")
        for c in named:
            body.append(f"<li><strong>{e(c.name.strip())}</strong>{' (player)' if c.is_player else ''}"
                        + (f" — {e(c.description.strip())}" if c.description.strip() else "") + "</li>")
        body.append("</ul>")
    body.append("<h2>Story</h2>")
    for m in path:
        kind, text = _readable_turn(m, player)
        if text:
            body.append(f'<p class="{kind}">{e(text)}</p>')
        for im in pics.get(m.id, []):
            f = IMAGE_DIR / im.filename if im.filename else None
            if f and f.is_file():
                b64 = base64.b64encode(f.read_bytes()).decode("ascii")
                body.append(f'<figure><img alt="{e(im.prompt[:200])}" src="data:image/png;base64,{b64}"></figure>')
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>{e(adv.title)}</title>"
            f"<style>{_HTML_STYLE}</style></head><body><main>{''.join(body)}</main></body></html>")


@router.get("/adventures/{adventure_id}/export")
async def export_adventure(adventure_id: str, format: str = "archive", images: bool = True,
                           session: AsyncSession = Depends(get_session)):
    if format in ("archive", "json"):
        # SQLite's legacy SELECT does not start a read transaction. Read the
        # head, passage tree and ledger from the same committed snapshot.
        await session.execute(text("BEGIN"))
    adv = await _adv(session, adventure_id)
    stem = _safe_stem(adv.title)
    if format == "archive":
        bundle, files = await export_bundle(session, adv)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("adventure.json", json.dumps(bundle, ensure_ascii=False, indent=1))
            for arc, data in files.items():
                zf.writestr(zipfile.ZipInfo(arc, date_time=(2020, 1, 1, 0, 0, 0)), data, compress_type=zipfile.ZIP_STORED)
        return _download(buf.getvalue(), f"{stem}.nexus.zip", "application/zip")
    if format == "json":
        bundle, _ = await export_bundle(session, adv)
        return _download(json.dumps(bundle, ensure_ascii=False, indent=1).encode("utf-8"), f"{stem}.nexus.json",
                         "application/json")
    if format == "markdown":
        return _download((await export_markdown(session, adv)).encode("utf-8"), f"{stem}.md", "text/markdown; charset=utf-8")
    if format == "html":
        return _download((await export_html(session, adv, images)).encode("utf-8"), f"{stem}.html", "text/html; charset=utf-8")
    raise HTTPException(400, "format must be archive, json, markdown or html")


# ================================================================ import


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class _MsgIn(_Lenient):
    id: str = Field(max_length=100)
    parent_id: str | None = Field(default=None, max_length=100)
    role: str = Field(default="ai", pattern="^(user|ai)$")
    action_type: str = Field(default="continue", pattern="^(do|say|story|continue|opening)$")
    content: str = ""
    seq: int = 0
    created_at: str | None = None
    canon: list[CanonEntry] = Field(default_factory=list, max_length=32)
    observations: list[Observation] = Field(default_factory=list, max_length=MAX_PER_PASSAGE)


class _CharIn(_Lenient):
    id: str | None = None
    portrait_id: str | None = None
    name: str = Field(default="", max_length=200)
    description: str = ""
    personality: str = ""
    speech_style: str = ""
    is_player: bool = False
    scenario: str = ""
    first_message: str = ""
    example_dialogue: str = ""
    creator_notes: str = ""
    tags: str = ""
    card_extra: dict | None = None
    appearance: str = ""
    story_role: str = ""
    relationships: str = ""
    memories: str = ""
    auto_created: bool = False
    seen_in: list[str] | None = None
    created_at: str | None = None


class _WorldIn(_Lenient):
    name: str = Field(default="", max_length=200)
    kind: str = Field(default="lore", pattern="^(location|faction|item|lore|other)$")
    content: str = ""
    keywords: str = ""
    always_on: bool = False


class _SummaryIn(_Lenient):
    start_id: str
    end_id: str
    covered_ids: list[str] = []
    level: int = 0
    content: str = ""
    edited: bool = False


class _SnapIn(_Lenient):
    message_id: str
    state: dict = {}
    source: str = "auto"
    created_at: str | None = None


class _ImageIn(_Lenient):
    id: str
    kind: str = Field(default="scene", pattern="^(scene|portrait|custom)$")
    message_id: str | None = None
    character_id: str | None = None
    user_prompt: str = ""
    prompt: str = ""
    width: int = 0
    height: int = 0
    seed: int = 0
    steps: int = 25
    nsfw: bool = False
    seconds: float = 0.0
    created_at: str | None = None
    file: str | None = None


class _AdvIn(_Lenient):
    title: str = Field(default="Imported Adventure", max_length=300)
    mode: str = Field(default="adventure", pattern="^(adventure|story|roleplay|world)$")
    experience: Experience | None = None
    recommended_experience: Experience | None = None
    experience_base_mode: Mode | None = None
    model_name: str = ""
    system_prompt: str = ""
    description: str = ""
    plot_essentials: str = ""
    authors_note: str = ""
    temperature: float = Field(default=0.9, ge=0.0, le=2.0)
    max_tokens: int = Field(default=DEFAULT_NARRATION_TOKENS, ge=16, le=4096)
    context_tokens: int = Field(default=122880, ge=2048, le=262144)
    track_state: bool = True
    auto_summarize: bool = True
    content_rating: str = Field(default="mature", pattern="^(standard|mature|explicit)$")
    image_style: str = ""
    auto_illustrate_every: int = Field(default=0, ge=0, le=50)
    head_id: str | None = None
    created_at: str | None = None


class _LedgerIn(BaseModel):
    model_config = {"extra": "forbid", "strict": True}


_LedgerId = Annotated[str, Field(min_length=1, max_length=100)]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Quote = Annotated[str, Field(min_length=1, max_length=600)]
_RpgQuantity = Annotated[int, Field(ge=0, le=1_000_000)]


class _PassageSourceIn(_LedgerIn):
    kind: Literal["passage"]
    message_id: _LedgerId
    quote: _Quote


class _SetupSourceIn(_LedgerIn):
    kind: Literal["setup"]
    field: Literal["description", "plot_essentials", "system_prompt", "authors_note"]
    quote: _Quote


class _RpgResourceIn(_LedgerIn):
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\r\n]+$")
    quantity: _RpgQuantity
    initial_quantity: _RpgQuantity
    source: Annotated[_PassageSourceIn | _SetupSourceIn, Field(discriminator="kind")]
    initialized_message_id: _LedgerId
    updated_message_id: _LedgerId


class _AnchorIn(_LedgerIn):
    id: _LedgerId
    hash: _Digest


class _RpgCarryIn(_LedgerIn):
    kind: Literal["rpg_resource"]
    message_id: _LedgerId
    resource: _RpgResourceIn
    anchors: list[_AnchorIn] = Field(max_length=MAX_MESSAGES)
    canon_hash: _Digest


_Stock = Annotated[int, Field(ge=0, le=MAX_STOCK)]
_Elapsed = Annotated[int, Field(ge=0, le=MAX_HOURS * MAX_MESSAGES)]


class _WorldDeltaIn(_LedgerIn):
    name: str = Field(min_length=1, max_length=80)
    before: _Stock
    after: _Stock


class _WorldAdvanceIn(_LedgerIn):
    hours: int = Field(ge=1, le=MAX_HOURS)
    elapsed_hours: _Elapsed
    changes: list[_WorldDeltaIn] = Field(max_length=12)


class _WorldEconomyIn(_LedgerIn):
    resources: list[WorldResource] = Field(min_length=1, max_length=12)
    elapsed_hours: _Elapsed
    advance: _WorldAdvanceIn | None


class _WorldCarryIn(_LedgerIn):
    kind: Literal["world_economy_v1"]
    message_id: _LedgerId
    economy: _WorldEconomyIn


_CarryIn = Annotated[_RpgCarryIn | _WorldCarryIn, Field(discriminator="kind")]


class _BundleIn(_Lenient):
    format: str
    format_version: int = Field(default=1, strict=True, ge=1)
    adventure: _AdvIn
    messages: list[_MsgIn] = []
    characters: list[_CharIn] = []
    world_entries: list[_WorldIn] = []
    summaries: list[_SummaryIn] = []
    state_snapshots: list[_SnapIn] = []
    images: list[_ImageIn] = []
    mechanics_carries: list[_CarryIn] = Field(default_factory=list, max_length=MAX_MESSAGES)


def _unique_json_object(pairs) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        key.encode("utf-8")  # Reject escaped unpaired surrogates.
        result[key] = value
    return result


def _check_json_values(value, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ValueError("JSON nesting is too deep")
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("JSON numbers must be finite")
    elif isinstance(value, (dict, list)):
        for item in (value.values() if isinstance(value, dict) else value):
            _check_json_values(item, depth + 1)


def _read_archive(data: bytes) -> tuple[dict, dict[str, bytes]]:
    """Return (bundle json, {old image id: png bytes}) from a .zip or bare .json."""
    if data[:2] == b"PK":
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise HTTPException(400, "Not a valid .zip file") from exc
        with zf:
            infos = zf.infolist()
            if sum(i.file_size for i in infos) > MAX_TOTAL_UNCOMPRESSED:
                raise HTTPException(400, "Archive unpacks too large")
            manifests = [i for i in infos if i.filename == "adventure.json"]
            if not manifests:
                raise HTTPException(400, "The archive has no adventure.json — is it a NEXUS Dungeon export?")
            if len(manifests) != 1:
                raise HTTPException(400, "The archive contains more than one adventure.json")
            meta = manifests[0]
            if meta.file_size > MAX_JSON:
                raise HTTPException(400, "adventure.json is too large")
            raw = zf.read(meta)
            images: dict[str, bytes] = {}
            for i in infos:
                m = _IMG_NAME.match(i.filename)  # only our own names; nothing is written to disk by archive path
                if not m or i.file_size > MAX_IMAGE:
                    continue
                blob = zf.read(i)
                if cards.image_mime(blob):  # imported card art may be WebP/JPEG
                    images[m.group(1)] = blob
    else:
        if len(data) > MAX_JSON:
            raise HTTPException(400, "JSON file is too large")
        raw, images = data, {}
    try:
        bundle = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_json_object)
        _check_json_values(bundle)
        return bundle, images
    except (ValueError, RecursionError) as exc:
        raise HTTPException(400, "adventure.json isn't valid, unambiguous JSON") from exc


def _break_cycles(parent: dict[str, str | None]) -> None:
    """Make every parent chain end at a root (a malformed file could loop)."""
    visited = set()
    for start in parent:
        seen = set()
        cur = start
        while cur is not None and cur not in visited:
            if cur in seen:
                parent[cur] = None
                break
            seen.add(cur)
            cur = parent.get(cur)
        visited.update(seen)


def _invalid_ledger(reason: str) -> HTTPException:
    return HTTPException(400, f"Invalid mechanics_carries: {reason}")


def _validate_world_carries(rows, parents) -> None:
    """Replay only the deterministic arithmetic on each imported ancestry."""
    if not rows:
        return
    children = defaultdict(list)
    for message_id, parent_id in parents.items():
        children[parent_id].append(message_id)
    pending = [(None, None)]
    while pending:
        mid, prior = pending.pop()
        economy = rows.get(mid)
        if economy is not None:
            advance = economy.advance
            if prior is None:
                names = {" ".join(row.name.casefold().split()) for row in economy.resources}
                if advance is not None or economy.elapsed_hours != 0 or len(names) != len(economy.resources):
                    raise _invalid_ledger("invalid world setup or an advance without a setup on its branch")
            else:
                if advance is None or len(economy.resources) != len(prior.resources):
                    raise _invalid_ledger("world setup repeated on its branch or resource list changed")
                expected_changes = []
                for old, saved in zip(prior.resources, economy.resources):
                    expected = old.quantity + old.per_hour * advance.hours
                    if (saved.name, saved.per_hour, saved.quantity) != (old.name, old.per_hour, expected):
                        raise _invalid_ledger("world stock does not match the configured rate")
                    if expected != old.quantity:
                        expected_changes.append(_WorldDeltaIn(name=old.name, before=old.quantity, after=expected))
                if (economy.elapsed_hours != prior.elapsed_hours + advance.hours
                        or advance.elapsed_hours != economy.elapsed_hours or advance.changes != expected_changes):
                    raise _invalid_ledger("world advance time or change history does not match its branch")
            prior = economy
        pending.extend((child, prior) for child in children.get(mid, ()))


def _import_carries(carries, messages, parents, new_id) -> list[tuple[str, dict]]:
    """Validate only inert local ledgers against this file's own passage tree."""
    if not carries:
        return []
    rows = {row.message_id: row for row in carries}
    if len(rows) != len(carries):
        raise _invalid_ledger("duplicate event")
    world_rows = {mid: row.economy for mid, row in rows.items() if isinstance(row, _WorldCarryIn)}
    _validate_world_carries(world_rows, parents)
    old_fingerprints = {}
    new_fingerprints = {}
    result = []
    for mid, row in rows.items():
        message = messages.get(mid)
        if not message or (message.role, message.action_type) != ("user", "continue"):
            raise _invalid_ledger("the event must reference a saved standalone passage")
        if isinstance(row, _WorldCarryIn):
            result.append((new_id[mid], {mechanics.WORLD_ECONOMY_CARRY: row.economy.model_dump()}))
            continue
        # Compute each passage hash once for both its archived and remapped IDs.
        for item in row.anchors:
            if item.id not in messages:
                raise _invalid_ledger("missing ancestor passage")
            if item.id not in old_fingerprints:
                old = messages[item.id]
                old_fingerprints[item.id] = _portable_anchor(old, old.id, old.parent_id)
                new_fingerprints[item.id] = _portable_anchor(old, new_id[old.id], new_id.get(old.parent_id))
        snapshot = row.model_dump()
        if not _matches_rpg_snapshot(message, snapshot, parents, old_fingerprints):
            raise _invalid_ledger("RPG passage fingerprint or ancestry does not match")

        resource = row.resource
        ancestor_ids = {item.id for item in row.anchors}
        source = resource.source
        start = rows.get(resource.initialized_message_id)
        if (resource.updated_message_id != mid or not isinstance(start, _RpgCarryIn)
                or (start.message_id != mid and start.message_id not in ancestor_ids)
                or start.resource.initialized_message_id != start.message_id
                or (resource.name, resource.initial_quantity, source) != (
                    start.resource.name, start.resource.initial_quantity, start.resource.source)
                or resource.name.strip() != resource.name
                or not re.search(rf"(?<!\w){re.escape(resource.name)}(?!\w)", source.quote, re.I)
                or (resource.quantity != resource.initial_quantity if start.message_id == mid
                    else resource.quantity >= resource.initial_quantity)):
            raise _invalid_ledger("invalid RPG resource or initialization reference")
        if start.message_id != mid:
            previous = next((event.resource for item in reversed(row.anchors) if
                             isinstance(event := rows.get(item.id), _RpgCarryIn)
                             and event.resource.initialized_message_id == start.message_id), None)
            if previous is None or resource.quantity >= previous.quantity:
                raise _invalid_ledger("RPG spending must decrease the previous balance on its branch")
        if isinstance(source, _PassageSourceIn):
            evidence = messages.get(source.message_id)
            if (evidence is None or source.message_id not in {item.id for item in start.anchors}
                    or not (evidence.role == "ai" or evidence.action_type == "story")
                    or source.quote not in evidence.content):
                raise _invalid_ledger("RPG source is not a quoted ancestor of initialization")
        # Setup quotes may have been edited since initialization. The existing
        # RPG read gate keeps these dormant until the exact quote is restored.
        data = resource.model_dump()
        data["initialized_message_id"] = new_id[resource.initialized_message_id]
        data["updated_message_id"] = new_id[mid]
        if isinstance(source, _PassageSourceIn):
            data["source"]["message_id"] = new_id[source.message_id]
        result.append((new_id[mid], {"rpg_resource": data, "canon_hash": row.canon_hash,
                                     "anchors": [new_fingerprints[item.id] for item in row.anchors]}))
    return result


async def import_bundle(session: AsyncSession, obj: dict, images: dict[str, bytes]) -> Adventure:
    if not isinstance(obj, dict) or obj.get("format") != FORMAT:
        raise HTTPException(400, "Not a NEXUS Dungeon adventure export")
    try:
        b = _BundleIn.model_validate(obj)
    except ValidationError as exc:
        first = exc.errors(include_url=False, include_context=False, include_input=False)[0]
        loc = ".".join(str(x) for x in first["loc"])
        raise HTTPException(400, f"Invalid adventure file at {loc}: {first['msg']}") from exc
    if b.format_version > FORMAT_VERSION:
        raise HTTPException(400, "This export was made by a newer version of NEXUS Dungeon")
    if b.mechanics_carries and b.format_version < 2:
        raise _invalid_ledger("portable ledgers require archive version 2")
    if len(b.messages) > MAX_MESSAGES:
        raise HTTPException(400, "Too many messages in this export")

    new_id: dict[str, str] = {}
    msgs = {}
    for m in b.messages:
        if m.id in msgs:
            continue
        msgs[m.id] = m
        new_id[m.id] = str(uuid.uuid4())
    parent = {mid: (m.parent_id if m.parent_id in msgs else None) for mid, m in msgs.items()}
    _break_cycles(parent)

    a = b.adventure
    if b.mechanics_carries and ("head_id" not in a.model_fields_set or len(msgs) != len(b.messages)
                               or any(parent[mid] != message.parent_id for mid, message in msgs.items())
                               or (a.head_id is not None and a.head_id not in msgs)):
        raise _invalid_ledger("the passage tree must have unique IDs, valid parents and a valid head")
    try:
        carries = _import_carries(b.mechanics_carries, msgs, parent, new_id)
    except UnicodeError as exc:
        raise _invalid_ledger("invalid Unicode in the ledger or its referenced passages") from exc
    title = a.title.strip() or "Imported Adventure"
    if (await session.execute(select(Adventure.id).where(Adventure.title == title))).first():
        title = f"{title} (imported)"
    adv = Adventure(**{f: getattr(a, f) for f in ADVENTURE_FIELDS if f != "title"}, title=title,
                    experience=a.experience, recommended_experience=a.recommended_experience,
                    experience_base_mode=a.experience_base_mode if a.experience is not None else None,
                    created_at=_parse_dt(a.created_at))
    if a.experience is not None:
        adv.mode = EXPERIENCE_MODES[a.experience]
    session.add(adv)
    await session.flush()

    for mid, m in msgs.items():
        session.add(Message(id=new_id[mid], adventure_id=adv.id, parent_id=new_id.get(parent[mid]) if parent[mid] else None,
                            role=m.role, action_type=m.action_type, content=m.content, seq=m.seq,
                            created_at=_parse_dt(m.created_at), canon=[row.model_dump() for row in m.canon],
                            observations=[row.model_dump() for row in m.observations]))
    if a.head_id in new_id:
        adv.head_id = new_id[a.head_id]
    elif msgs and (a.head_id is not None or "head_id" not in a.model_fields_set):
        newest = max(msgs.values(), key=lambda m: _parse_dt(m.created_at))
        adv.head_id = new_id[newest.id]
    if carries:
        await session.flush()
        session.add_all([mechanics.MechanicsCarry(adventure_id=adv.id, message_id=mid, data=data)
                         for mid, data in carries])

    char_id: dict[str, str] = {}
    char_rows: list[tuple[Character, str | None]] = []
    for c in b.characters:
        ch = Character(adventure_id=adv.id, created_at=_parse_dt(c.created_at),
                       seen_in=[new_id[i] for i in (c.seen_in or []) if i in new_id] or None,
                       **{f: getattr(c, f) for f in CHARACTER_FIELDS})
        session.add(ch)
        await session.flush()
        if c.id:
            char_id[c.id] = ch.id
        char_rows.append((ch, c.portrait_id))
    for w in b.world_entries:
        session.add(WorldEntry(adventure_id=adv.id, **w.model_dump()))
    for s in b.summaries:
        if s.start_id in new_id and s.end_id in new_id:
            session.add(Summary(adventure_id=adv.id, start_id=new_id[s.start_id], end_id=new_id[s.end_id],
                                covered_ids=[new_id[c] for c in s.covered_ids if c in new_id], level=s.level,
                                content=s.content, edited=s.edited))
    for s in b.state_snapshots:
        if s.message_id in new_id:
            session.add(StateSnapshot(adventure_id=adv.id, message_id=new_id[s.message_id], state=s.state,
                                      source=s.source if s.source in ("auto", "user") else "auto",
                                      created_at=_parse_dt(s.created_at)))

    img_id: dict[str, str] = {}
    (IMAGE_DIR / adv.id).mkdir(parents=True, exist_ok=True)
    for im in b.images:
        blob = images.get(im.id)
        if blob is None:
            continue  # metadata without a file (e.g. a bare .json export) — skip
        nid = str(uuid.uuid4())
        fname = f"{adv.id}/{nid}.png"
        (IMAGE_DIR / fname).write_bytes(blob)
        w, h = _png_size(blob)
        session.add(ImageAsset(
            id=nid, adventure_id=adv.id, kind=im.kind, message_id=new_id.get(im.message_id) if im.message_id else None,
            character_id=char_id.get(im.character_id) if im.character_id else None, user_prompt=im.user_prompt,
            prompt=im.prompt, width=w or im.width or 1024, height=h or im.height or 1024, seed=im.seed, steps=im.steps,
            status="done", filename=fname, nsfw=im.nsfw, seconds=im.seconds, created_at=_parse_dt(im.created_at),
        ))
        img_id[im.id] = nid
    for ch, old_portrait in char_rows:
        if old_portrait and old_portrait in img_id:
            ch.portrait_id = img_id[old_portrait]
    await session.commit()
    await session.refresh(adv)
    return adv


@router.post("/adventures/import", response_model=AdventureOut)
async def import_adventure(file: UploadFile = File(...), session: AsyncSession = Depends(get_session)):
    data = await _read_upload(file, MAX_UPLOAD)
    obj, images = _read_archive(data)
    return await import_bundle(session, obj, images)


# ================================================================ character cards


async def _save_portrait(session: AsyncSession, adv_id: str, ch: Character, png: bytes, note: str) -> None:
    nid = str(uuid.uuid4())
    fname = f"{adv_id}/{nid}.png"
    (IMAGE_DIR / adv_id).mkdir(parents=True, exist_ok=True)
    (IMAGE_DIR / fname).write_bytes(png)
    w, h = _png_size(png)
    session.add(ImageAsset(id=nid, adventure_id=adv_id, kind="portrait", character_id=ch.id, user_prompt=note,
                           prompt=note, width=w or 400, height=h or 600, status="done", filename=fname))
    ch.portrait_id = nid


def _parse_card_or_400(data: bytes, filename: str) -> cards.ParsedCard:
    try:
        return cards.parse_card(data, filename)
    except cards.CardError as exc:
        raise HTTPException(400, str(exc)) from exc


def _lore_with_macros(card: cards.ParsedCard) -> list[dict]:
    name = card.character["name"]
    return [{**w, "content": cards.fill_macros(w["content"], name, "you")} for w in card.world_entries]


class CardImportOut(BaseModel):
    character: CharacterOut
    world_entries: list[WorldEntryOut]
    spec: str


@router.post("/adventures/{adventure_id}/characters/import", response_model=CardImportOut)
async def import_character_card(adventure_id: str, file: UploadFile = File(...), session: AsyncSession = Depends(get_session)):
    await _adv(session, adventure_id)
    card = _parse_card_or_400(await _read_upload(file, cards.MAX_CHARX_BYTES), file.filename or "")
    ch = Character(adventure_id=adventure_id, **card.character)
    session.add(ch)
    await session.flush()
    if card.image_png:
        await _save_portrait(session, adventure_id, ch, card.image_png, "Imported from character card")
    added = []
    existing = {w.name.strip().lower() for w in (await session.execute(
        select(WorldEntry).where(WorldEntry.adventure_id == adventure_id))).scalars()}
    for w in _lore_with_macros(card):
        if w["name"].strip().lower() in existing:
            continue
        we = WorldEntry(adventure_id=adventure_id, **w)
        session.add(we)
        added.append(we)
    await session.commit()
    await session.refresh(ch)
    for we in added:
        await session.refresh(we)
    if not ch.portrait_id:
        # The card had no picture: draw one so the character has a reference image.
        from . import images
        await images.queue_portraits(adventure_id, [ch.id])
    return CardImportOut(character=CharacterOut.model_validate(ch),
                         world_entries=[WorldEntryOut.model_validate(w) for w in added], spec=card.spec)


@router.get("/adventures/{adventure_id}/characters/{character_id}/card")
async def export_character_card(adventure_id: str, character_id: str, format: str = "png",
                                session: AsyncSession = Depends(get_session)):
    ch = await session.get(Character, character_id)
    if not ch or ch.adventure_id != adventure_id:
        raise HTTPException(404, "Character not found")
    if format == "json":
        return _download(cards.export_json(ch), cards.safe_filename(ch.name, "json"), "application/json")
    if format != "png":
        raise HTTPException(400, "format must be png or json")
    base = None
    if ch.portrait_id:
        im = await session.get(ImageAsset, ch.portrait_id)
        if im and im.status == "done" and im.filename and (IMAGE_DIR / im.filename).is_file():
            base = (IMAGE_DIR / im.filename).read_bytes()
    return _download(cards.export_png(ch, base), cards.safe_filename(ch.name, "png"), "image/png")


def cover_path(scenario_id: str):
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", scenario_id):
        return None
    return COVER_DIR / f"{scenario_id}.png"


def with_cover(sc: Scenario) -> Scenario:
    p = cover_path(sc.id)
    sc.has_cover = bool(p and p.is_file())  # transient attribute read by ScenarioOut
    return sc


def card_greetings(card: cards.ParsedCard) -> list[str]:
    """The card's first message followed by its alternate greetings."""
    c = card.character
    alts = (c.get("card_extra") or {}).get("alternate_greetings") or []
    return [g for g in [c["first_message"], *[str(a) for a in alts if isinstance(a, str)]] if g.strip()]


async def scenario_from_card(session: AsyncSession, card: cards.ParsedCard, *, mode: str = "roleplay",
                             greeting: int = 0, source: dict | None = None) -> Scenario:
    """Turn a character card into a scenario.

    roleplay  — the card is a character you talk to (its greeting opens the story).
    adventure / world — the card is treated as a setting/narrator card (common
    for "RPG", "scenario" and "simulator" cards): its description, personality
    and scenario become the plot essentials and there is no separate NPC.
    """
    c = card.character
    name = c["name"]
    greetings = card_greetings(card)
    opening = greetings[greeting] if 0 <= greeting < len(greetings) else (greetings[0] if greetings else "")
    blurb = (c["creator_notes"] or c["description"]).strip()
    # Setting/simulation cards do not keep a Character row. Preserve the
    # bounded parser report with source metadata, never in the prompt.
    if mode in ("adventure", "world") and card.compatibility:
        source = {**(source or {}), "import_compatibility": card.compatibility}
    fields = dict(title=name, description=cards.fill_macros(blurb, name, "you")[:600], tags=c["tags"],
                  world_entries=_lore_with_macros(card), builtin=False, source=source)
    if mode in ("adventure", "world"):
        premise = "\n\n".join(p.strip() for p in (c["scenario"], c["description"], c["personality"]) if p.strip())
        sc = Scenario(**fields, mode=mode, opening=cards.fill_macros(opening, name, "you"),
                      plot_essentials=cards.fill_macros(premise, name, "you")[:8000], characters=[])
    else:
        sc = Scenario(**fields, mode="roleplay", opening=opening, plot_essentials="", characters=[c])
    session.add(sc)
    await session.commit()
    await session.refresh(sc)
    if card.image_png:
        COVER_DIR.mkdir(parents=True, exist_ok=True)
        cover_path(sc.id).write_bytes(card.image_png)
    return with_cover(sc)


async def scenario_from_lorebook(session: AsyncSession, name: str, description: str, entries: list[dict],
                                 source: dict | None = None) -> Scenario:
    """A world-simulation scenario whose world is the lorebook (no opening: the AI begins)."""
    sc = Scenario(title=(name or "Imported lorebook")[:300], description=description[:600], mode="world",
                  tags="lorebook", opening="", plot_essentials="", characters=[], world_entries=entries,
                  builtin=False, source=source)
    session.add(sc)
    await session.commit()
    await session.refresh(sc)
    return with_cover(sc)


@router.post("/scenarios/import-card", response_model=ScenarioOut)
async def import_card_as_scenario(file: UploadFile = File(...), session: AsyncSession = Depends(get_session)):
    """Turn a character card into a roleplay scenario: the character, its
    lorebook as world entries, its greeting as the opening, and its art as
    the cover (and the character's portrait when the scenario is started)."""
    card = _parse_card_or_400(await _read_upload(file, cards.MAX_CHARX_BYTES), file.filename or "")
    return await scenario_from_card(session, card, source={"provider": "file", "file": (file.filename or "")[:200]})


@router.get("/scenarios/{scenario_id}/cover")
async def scenario_cover(scenario_id: str):
    p = cover_path(scenario_id)
    if not p or not p.is_file():
        raise HTTPException(404, "No cover")
    blob = p.read_bytes()
    return Response(blob, media_type=cards.image_mime(blob) or "image/png", headers={"Cache-Control": "no-cache"})
