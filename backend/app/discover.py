"""Discover: browse community libraries, preview, and Import & Play.

Community provider requests are read-only and require `discover_online`.
Search terms, filters and provider item identifiers are sent to those sites.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import secrets
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from . import aidungeon, cards, providers
from .db import STORE_DIR, get_session
from .import_compatibility import Issue
from .models import Adventure, DiscoverMark, Scenario, WorldEntry
from .providers import PROVIDERS, ProviderError, TooLarge
from .schemas import AdventureOut, ScenarioOut, StartScenario
from .settings import all_settings, get_setting
from .transfer import _read_upload, import_bundle, scenario_from_card, scenario_from_lorebook

router = APIRouter(prefix="/discover")

THUMB_DIR = STORE_DIR / "discover-cache"
THUMB_HOSTS = {"avatars.charhub.io", "sv.risuai.xyz"}
THUMB_MAX = 8 * 1024 * 1024
THUMB_CACHE_FILES = 3000
_THUMB_KEY = secrets.token_bytes(32)
MAX_LOCAL_FILE = 200 * 1024 * 1024


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _mark_id(provider: str, kind: str, key: str) -> str:
    return f"{provider}:{kind}:{key}"


async def _settings_online():
    s = await all_settings()
    if not s.discover_online:
        raise HTTPException(409, "Discover is offline. Turn on “Browse online libraries” on the Discover page first.")
    return s


def _provider(pid: str):
    p = PROVIDERS.get(pid)
    if p is None:
        raise HTTPException(404, f"Unknown provider '{pid}'")
    return p


def _card_is_adult(card: cards.ParsedCard, listed_rating: str | None) -> bool:
    if listed_rating == "nsfw":
        return True
    tags = {t.strip().lower() for t in (card.character.get("tags") or "").split(",")}
    return bool(tags & providers._NSFW_TAGS)


async def _annotate(session: AsyncSession, items: list[dict]) -> list[dict]:
    if not items:
        return items
    ids = [_mark_id(i["provider"], i["kind"], i["key"]) for i in items]
    marks = {m.id: m for m in (await session.execute(select(DiscoverMark).where(DiscoverMark.id.in_(ids)))).scalars()}
    sc_ids = [m.scenario_id for m in marks.values() if m.scenario_id]
    alive = set()
    if sc_ids:
        alive = set((await session.execute(select(Scenario.id).where(Scenario.id.in_(sc_ids)))).scalars())
    out = []
    for i, mid in zip(items, ids):
        m = marks.get(mid)
        restricted = i.get("rating") == "nsfw"
        urls = {"thumb_url": _thumb_url(i.get("thumb"), restricted)}
        if "image_full" in i:
            urls["image_full_url"] = _thumb_url(i["image_full"], restricted)
        out.append({**i, **urls, "favorite": bool(m and m.favorite), "viewed": bool(m and m.viewed_at),
                    "imported_scenario_id": m.scenario_id if m and m.scenario_id in alive else None})
    return out


async def _mark(session: AsyncSession, item: dict, **fields) -> None:
    mid = _mark_id(item["provider"], item["kind"], item["key"])
    keep = {k: item.get(k) for k in ("provider", "key", "kind", "title", "tagline", "creator", "tags", "thumb",
                                     "rating", "stats", "created_at", "updated_at", "source_url", "license",
                                     "has_lore", "format")}
    changes = dict(fields)
    if keep.get("title"):
        changes['item'] = keep
    # A preview and a favorite/import can both be the first writer. Upsert
    # only the fields this request owns so neither action resets the other.
    values = dict(id=mid, provider=item['provider'], kind=item['kind'], key=item['key'], item={})
    values.update(changes)
    stmt = insert(DiscoverMark).values(**values)
    await session.execute(stmt.on_conflict_do_update(index_elements=[DiscoverMark.id], set_=changes)
                          if changes else stmt.on_conflict_do_nothing(index_elements=[DiscoverMark.id]))


# ---------------------------------------------------------------- meta / search


@router.get("/meta")
async def meta():
    s = await all_settings()
    return {
        "online": s.discover_online, "adult_mode": s.adult_mode, "blur_adult_thumbs": s.blur_adult_thumbs,
        "discover_adult_listings": s.discover_adult_listings,
        "max_mb": s.discover_max_mb,
        "providers": [{"id": p.id, "name": p.name, "site": p.site, "terms_url": p.terms_url, "note": p.note,
                       "tabs": [t for t in providers.TABS if t in p.tabs], "enabled": p.id in s.discover_providers}
                      for p in PROVIDERS.values()],
        "tabs": list(providers.TABS), "sorts": list(providers.SORTS),
        "genres": [{"id": k, "label": v[0]} for k, v in providers.GENRES.items()],
    }


@router.get("/search")
async def search(provider: str = "all", tab: str = "characters", q: str = Query("", max_length=200), genre: str = "",
                 sort: str = "popular", page: int = Query(1, ge=1, le=500), adult: bool | None = None,
                 session: AsyncSession = Depends(get_session)):
    s = await _settings_online()
    if tab not in providers.TABS:
        raise HTTPException(400, f"tab must be one of {', '.join(providers.TABS)}")
    if sort not in providers.SORTS:
        sort = "popular"
    if genre and genre not in providers.GENRES:
        genre = ""
    adult_on = s.discover_adult_listings and adult is not False
    if provider == "all":
        chosen = [p for p in PROVIDERS.values() if p.id in s.discover_providers]
    else:
        chosen = [_provider(provider)]
    errors: dict[str, str] = {}
    usable = []
    for p in chosen:
        if tab not in p.tabs:
            if provider != "all":
                errors[p.id] = f"{p.name} doesn't publish {tab}."
            continue
        usable.append(p)
    query = providers.Query(tab=tab, q=q, genre=genre, sort=sort, page=page, adult=adult_on)
    results = await asyncio.gather(*(p.search(query) for p in usable), return_exceptions=True)
    lists, has_more, totals = [], False, {}
    for p, r in zip(usable, results):
        if isinstance(r, ProviderError):
            errors[p.id] = f"{p.name}: {r}"
            continue
        if isinstance(r, Exception):
            errors[p.id] = f"{p.name}: unexpected error ({r.__class__.__name__})"
            continue
        items, more, total = r
        items = [i for i in items if adult_on or i["rating"] != "nsfw"]
        lists.append(items)
        has_more = has_more or more
        totals[p.id] = total
    merged = []
    for row in range(max((len(x) for x in lists), default=0)):  # interleave providers
        merged.extend(x[row] for x in lists if row < len(x))
    return {"items": await _annotate(session, merged), "has_more": has_more, "errors": errors,
            "adult": adult_on, "totals": totals, "page": page}


@router.get("/item")
async def item_detail(provider: str, kind: Literal["character", "lorebook"], key: str = Query(..., max_length=300),
                      session: AsyncSession = Depends(get_session)):
    s = await _settings_online()
    p = _provider(provider)
    try:
        d = await p.detail(kind, key)
    except ProviderError as exc:
        raise HTTPException(502, f"{p.name}: {exc}") from exc
    if d["rating"] == "nsfw" and not s.discover_adult_listings:
        raise HTTPException(403, "This listing is rated 18+. Enable Include adult (18+) listings in Discover to view it.")
    await _mark(session, d, viewed_at=_now())
    await session.commit()
    return (await _annotate(session, [d]))[0]


# ---------------------------------------------------------------- favorites / history


class FavoriteIn(BaseModel):
    item: dict
    favorite: bool = True


@router.post("/favorite")
async def set_favorite(body: FavoriteIn, session: AsyncSession = Depends(get_session)):
    it = body.item
    if not all(isinstance(it.get(k), str) and it.get(k) for k in ("provider", "kind", "key")):
        raise HTTPException(400, "item needs provider, kind and key")
    if it["provider"] != "aidungeon":  # AI Dungeon items come from the browser companion, not a provider adapter
        _provider(it["provider"])
    _validate_listing_cover(it)
    await _mark(session, it, favorite=body.favorite)
    await session.commit()
    return {"ok": True, "favorite": body.favorite}


@router.get("/saved")
async def saved(which: Literal["favorites", "recent", "imported"] = Query("favorites", alias="list"),
                session: AsyncSession = Depends(get_session)):
    s = await all_settings()
    q = select(DiscoverMark).where(DiscoverMark.kind != "link")  # saved AI Dungeon links have their own list
    if which == "favorites":
        q = q.where(DiscoverMark.favorite.is_(True)).order_by(DiscoverMark.viewed_at.desc().nullslast())
    elif which == "recent":
        q = q.where(DiscoverMark.viewed_at.is_not(None)).order_by(DiscoverMark.viewed_at.desc()).limit(60)
    else:
        q = q.where(DiscoverMark.imported_at.is_not(None)).order_by(DiscoverMark.imported_at.desc())
    rows = (await session.execute(q)).scalars().all()
    items = [m.item for m in rows if m.item and m.item.get("title")]
    items = [i for i in items if s.discover_adult_listings or i.get("rating") != "nsfw"]
    return {"items": await _annotate(session, items)}


@router.delete("/recent")
async def clear_recent(session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(DiscoverMark).where(DiscoverMark.viewed_at.is_not(None)))).scalars().all()
    for m in rows:
        m.viewed_at = None
    await session.execute(delete(DiscoverMark).where(DiscoverMark.viewed_at.is_(None), DiscoverMark.favorite.is_(False),
                                                     DiscoverMark.imported_at.is_(None)))
    await session.commit()
    return {"ok": True}


# ---------------------------------------------------------------- thumbnails


def _allowed_thumb(url: str) -> bool:
    try:
        p = urlparse(url)
        return p.scheme == "https" and p.hostname in THUMB_HOSTS and p.username is None and p.port is None
    except ValueError:
        return False


def _thumb_signature(url: str, adult: bool) -> str:
    return hmac.digest(_THUMB_KEY, f"{int(adult)}:{url}".encode(), "sha256").hex()


def _thumb_url(url: str | None, adult: bool) -> str:
    if not isinstance(url, str) or len(url) > 500 or not _allowed_thumb(url):
        return ""
    return "/api/discover/thumb?" + urlencode({"u": url, "adult": int(adult), "sig": _thumb_signature(url, adult)})


def _validate_listing_cover(item: dict) -> None:
    # Do not turn client-supplied cover metadata into a new signed URL via a mark.
    expected = _thumb_url(item.get("thumb"), item.get("rating") == "nsfw")
    if expected and item.get("thumb_url") != expected:
        raise HTTPException(400, "Refresh this Discover listing before saving its cover.")


def _thumb_file(url: str) -> Path:
    return THUMB_DIR / hashlib.sha256(url.encode()).hexdigest()


def _prune_thumbs() -> None:
    files = sorted(THUMB_DIR.glob("*"), key=lambda f: f.stat().st_mtime)
    for f in files[: max(0, len(files) - THUMB_CACHE_FILES)]:
        f.unlink(missing_ok=True)


@router.get("/thumb")
async def thumb(u: str = Query(..., max_length=500), adult: bool = False,
                sig: str = Query("", max_length=64, pattern=r"^[0-9a-f]*$")):
    """A listing's cover URL carries its rating; check it even for disk hits."""
    if not _allowed_thumb(u):
        raise HTTPException(400, "Not an allowed image address")
    if not hmac.compare_digest(sig, _thumb_signature(u, adult)):
        raise HTTPException(403, "Open the listing in Discover to load this cover.")
    if adult and await get_setting("discover_adult_listings") is not True:
        raise HTTPException(403, "Adult listing covers are turned off in Discover.")
    headers = {"Cache-Control": "no-store"}
    f = _thumb_file(u)
    if f.is_file():
        blob = f.read_bytes()
        return Response(blob, media_type=cards.image_mime(blob) or "image/png", headers=headers)
    if await get_setting("discover_online") is not True:
        raise HTTPException(409, "Discover is offline. This cover is not cached.")
    try:
        blob, _ = await providers.get_bytes(u, THUMB_MAX)
    except ProviderError as exc:
        raise HTTPException(502, str(exc)) from exc
    mime = cards.image_mime(blob)
    if not mime:
        raise HTTPException(502, "The site sent something that isn't an image")
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    f.write_bytes(blob)
    if len(list(THUMB_DIR.iterdir())) > THUMB_CACHE_FILES + 200:
        _prune_thumbs()
    # A user can disable listings while a fetch is in flight.
    if adult and await get_setting("discover_adult_listings") is not True:
        raise HTTPException(403, "Adult listing covers are turned off in Discover.")
    return Response(blob, media_type=mime, headers=headers)


# ---------------------------------------------------------------- import


class ImportIn(BaseModel):
    provider: str
    kind: Literal["character", "lorebook"]
    key: str = Field(max_length=300)
    item: dict | None = None  # the listing, for favorites/history and the adult check
    as_mode: Literal["roleplay", "adventure", "world"] | None = None
    greeting: int = Field(0, ge=0, le=100)
    play: bool = False
    adventure_id: str | None = None  # lorebooks: add the entries to this adventure instead


class ImportOut(BaseModel):
    scenario: ScenarioOut | None = None
    adventure: AdventureOut | None = None
    added_entries: int = 0
    adventure_id: str | None = None
    diagnostics: list[Issue] = Field(default_factory=list)


async def _start(session: AsyncSession, sc: Scenario, adult: bool) -> Adventure:
    from .routers.scenarios import start_scenario

    adv = await start_scenario(sc.id, StartScenario(), session)
    if adult:
        adv.content_rating = "explicit"
        await session.commit()
        await session.refresh(adv)
    return adv


async def _add_entries(session: AsyncSession, adventure_id: str, entries: list[dict]) -> int:
    if not await session.get(Adventure, adventure_id):
        raise HTTPException(404, "Adventure not found")
    existing = {w.name.strip().lower() for w in (await session.execute(
        select(WorldEntry).where(WorldEntry.adventure_id == adventure_id))).scalars()}
    n = 0
    for e in entries:
        if e["name"].strip().lower() in existing:
            continue
        session.add(WorldEntry(adventure_id=adventure_id, **e))
        existing.add(e["name"].strip().lower())
        n += 1
    await session.commit()
    return n


@router.post("/import", response_model=ImportOut)
async def import_item(body: ImportIn, session: AsyncSession = Depends(get_session)):
    s = await _settings_online()
    p = _provider(body.provider)
    listed = body.item or {}
    if listed.get("rating") == "nsfw" and not s.discover_adult_listings:
        raise HTTPException(403, "This listing is rated 18+. Enable Include adult (18+) listings in Discover to import it.")
    _validate_listing_cover(listed)
    try:
        got = await p.fetch(body.kind, body.key, s.discover_max_mb * 1024 * 1024)
    except TooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(502, f"{p.name}: {exc}") from exc

    item = {**listed, "provider": body.provider, "kind": body.kind, "key": body.key}
    source = {"provider": body.provider, "key": body.key, "kind": body.kind, "url": listed.get("source_url", ""),
              "creator": listed.get("creator", ""), "license": listed.get("license", "")}
    adult = False
    if got.card is not None:
        adult = _card_is_adult(got.card, listed.get("rating"))
        if adult and not s.discover_adult_listings:
            raise HTTPException(403, "This card is rated 18+. Enable Include adult (18+) listings in Discover to import it.")
        if adult:
            item["rating"] = "nsfw"
        if not item.get("title"):
            item["title"] = got.card.character["name"]
        mode = body.as_mode or "roleplay"
        sc = await scenario_from_card(session, got.card, mode=mode, greeting=body.greeting, source=source)
    else:
        entries = got.lore_entries or []
        if body.adventure_id:
            n = await _add_entries(session, body.adventure_id, entries)
            await _mark(session, item, imported_at=_now())
            await session.commit()
            return ImportOut(added_entries=n, adventure_id=body.adventure_id)
        if not item.get("title"):
            item["title"] = got.lore_name
        sc = await scenario_from_lorebook(session, got.lore_name, got.lore_description, entries, source)
    await _mark(session, item, imported_at=_now(), scenario_id=sc.id)
    await session.commit()
    report = got.card.compatibility if got.card is not None else {}
    out = ImportOut(scenario=ScenarioOut.model_validate(sc), diagnostics=report.get("diagnostics", []))
    if body.play:
        adv = await _start(session, sc, adult)
        out.adventure = AdventureOut.model_validate(adv)
    return out


# ---------------------------------------------------------------- local files


class FileImportOut(BaseModel):
    detected: str
    scenarios: list[ScenarioOut] = []
    adventures: list[AdventureOut] = []
    message: str = ""


async def _import_json_obj(session: AsyncSession, obj, filename: str, out: FileImportOut, mode: str | None) -> bool:
    """Handle one decoded JSON document. Returns False if the shape isn't recognised."""
    src = {"provider": "file", "file": filename[:200]}
    for kind, payload in aidungeon.items(obj):
        if kind == "adventure":
            adv = await import_bundle(session, aidungeon.adventure_bundle(payload), {})
            out.adventures.append(AdventureOut.model_validate(adv))
        elif kind == "scenario":
            from .aid_wizard import scenario_compatibility  # the wizard shares Discover's clock helper
            sc = Scenario(**aidungeon.scenario_fields(payload), builtin=False, source={
                **src, "provider": "aidungeon-file", "import_compatibility": scenario_compatibility(payload, filename),
            })
            session.add(sc)
            await session.commit()
            await session.refresh(sc)
            out.scenarios.append(ScenarioOut.model_validate(sc))
        elif kind == "story_cards":
            entries = aidungeon.story_card_entries(payload)
            sc = await scenario_from_lorebook(session, Path(filename).stem or "AI Dungeon story cards", "", entries,
                                              {**src, "provider": "aidungeon-file"})
            out.scenarios.append(ScenarioOut.model_validate(sc))
    if out.adventures or out.scenarios:
        out.detected = out.detected or "aidungeon"
        return True
    try:
        card = cards.card_from_json(obj)
    except cards.CardError:
        card = None
    if card is not None:
        sc = await scenario_from_card(session, card, mode=mode or "roleplay", source=src)
        out.scenarios.append(ScenarioOut.model_validate(sc))
        out.detected = out.detected or f"card-{card.spec}"
        return True
    if isinstance(obj, dict) and isinstance(obj.get("entries"), (dict, list)):
        entries = cards.lorebook_entries(obj)
        if entries:
            name = str(obj.get("name") or Path(filename).stem or "Imported lorebook")
            sc = await scenario_from_lorebook(session, name, str(obj.get("description") or ""), entries, src)
            out.scenarios.append(ScenarioOut.model_validate(sc))
            out.detected = out.detected or "lorebook"
            return True
    return False


@router.post("/import-file", response_model=FileImportOut)
async def import_file(file: UploadFile = File(...), as_mode: str | None = Form(None),
                      session: AsyncSession = Depends(get_session)):
    """Import local files — no network: character cards (PNG/JSON/CHARX),
    lorebooks / SillyTavern World Info, and your own AI Dungeon exports
    (a JSON file, or a .zip of them)."""
    if as_mode not in (None, "", "roleplay", "adventure", "world"):
        raise HTTPException(400, "as_mode must be roleplay, adventure or world")
    data = await _read_upload(file, MAX_LOCAL_FILE)
    name = file.filename or "file"
    out = FileImportOut(detected="")
    if data.startswith(cards.PNG_SIG) or cards._looks_like_zip(data):
        try:
            card = cards.parse_card(data, name)
        except cards.CardError as exc:
            card = None
            if not cards._looks_like_zip(data):
                raise HTTPException(400, str(exc)) from exc
        if card is not None:
            sc = await scenario_from_card(session, card, mode=as_mode or "roleplay",
                                          source={"provider": "file", "file": name[:200]})
            out.scenarios.append(ScenarioOut.model_validate(sc))
            out.detected = f"card-{card.spec}"
            return out
        # A plain zip: a folder of exported JSON files (e.g. AIDungeon_Exporter output).
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise HTTPException(400, "Not a valid zip file") from exc
        with zf:
            members = [i for i in zf.infolist() if i.filename.lower().endswith(".json") and i.file_size < 50 * 1024 * 1024]
            if len(members) > 500:
                raise HTTPException(400, "Too many files in the zip (500 JSON files max)")
            for i in members:
                try:
                    obj = json.loads(zf.read(i).decode("utf-8-sig"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                await _import_json_obj(session, obj, Path(i.filename).name, out, as_mode)
        if not (out.scenarios or out.adventures):
            raise HTTPException(400, "Nothing importable in this zip (no AI Dungeon exports, cards or lorebooks).")
        out.detected = out.detected or "zip"
        out.message = f"Imported {len(out.adventures)} adventures and {len(out.scenarios)} scenarios."
        return out
    try:
        obj = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Not a card, lorebook, or AI Dungeon export (expected PNG, CHARX, JSON or zip)") from exc
    if isinstance(obj, dict) and obj.get("format") == "nexus-adventure":
        adv = await import_bundle(session, obj, {})
        out.adventures.append(AdventureOut.model_validate(adv))
        out.detected = "nexus"
        return out
    if not await _import_json_obj(session, obj, name, out, as_mode):
        raise HTTPException(400, "Didn't recognise this JSON (expected a character card, lorebook / World Info, "
                                 "or an AI Dungeon adventure, scenario or story-card export).")
    return out
