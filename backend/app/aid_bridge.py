"""AI Dungeon browser bridge (`/api/aidungeon/bridge/*`).

NEXUS never talks to AI Dungeon itself. Google blocks the site's sign-in key
for anything that is not an aidungeon.com page, and NEXUS does not forge that.
Instead the optional browser companion (`companion/`, an unpacked extension)
runs inside the user's own AI Dungeon tab and uses the session that tab
already has:

    NEXUS UI ──► /bridge/search ──► job queue ──► companion long-poll (/poll)
                                                   │ runs a fixed, read-only
                                                   ▼ query in the AI Dungeon tab
    NEXUS UI ◄── normalised items ◄── /result ◄────┘

The companion only knows two job kinds (`search`, `scenario`) and builds the
GraphQL itself, so nothing here can make the user's session do anything else.
Companion-facing routes only accept requests whose Origin is a browser
extension (a web page cannot forge that header).
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
import uuid
from collections import OrderedDict, deque
from typing import Any, Awaitable, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from . import aid_wizard, cards, providers
from .aid_wizard import SCRIPT_FIELDS, Draft, SaveIn, SaveOut
from .db import STORE_DIR, get_session
from .discover import _annotate, _mark, _now
from .providers import ProviderError
from .settings import all_settings

router = APIRouter(prefix="/aidungeon/bridge")

SCRIPT_DIR = STORE_DIR / "aid-scripts"
COMPANION_VERSION = 1
POLL_SECONDS = 25.0
JOB_TIMEOUT = 30.0
ONLINE_WINDOW = POLL_SECONDS + 15  # a companion that polled this recently counts as connected
CACHE_SECONDS = 300
PAGE_SIZE = 24
IMAGE_HOSTS = {"images.aidungeon.com"}
SORTS = {"trending": "trending", "popular": "popular", "newest": "new", "random": "random"}
RATINGS = ("Everyone", "Teen", "Mature", "Unrated")
ADULT_RATINGS = {"Mature", "Unrated"}
_SHORT = re.compile(r"^[A-Za-z0-9_-]{3,40}$")
# AI Dungeon pre-fills every hook with a no-op template; those are not "scripts".
_BOILERPLATE_MAX = 400
_SCRIPT_KEYS = {"onInput": "gameCodeOnInput", "onOutput": "gameCodeOnOutput", "onModelContext": "gameCodeOnModelContext",
                "sharedLibrary": "gameCodeSharedLibrary"}


# ---------------------------------------------------------------- job queue


class _Job:
    def __init__(self, kind: str, vars: dict):
        self.id = uuid.uuid4().hex
        self.kind = kind
        self.vars = vars
        self.done = asyncio.Event()
        self.ok = False
        self.data: Any = None
        self.error = ""


_pending: deque[_Job] = deque()
_running: dict[str, _Job] = {}
_companion = {"seen": 0.0, "version": 0, "page": ""}
_cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
_inbox: OrderedDict[str, dict] = OrderedDict()  # scenarios pushed with "Send to NEXUS"
# Tests (and NEXUS_FAKE_DISCOVER=1) install a function that answers jobs directly.
_fake_runner: Callable[[str, dict], Awaitable[Any]] | None = None


def set_fake_runner(fn: Callable[[str, dict], Awaitable[Any]] | None) -> None:
    global _fake_runner
    _fake_runner = fn
    reset()


def reset() -> None:
    _pending.clear()
    _running.clear()
    _cache.clear()
    _inbox.clear()
    _companion.update(seen=0.0, version=0, page="")


def connected() -> bool:
    return _fake_runner is not None or time.monotonic() - _companion["seen"] < ONLINE_WINDOW


async def _run(kind: str, vars: dict, *, cache: bool = True) -> Any:
    key = kind + ":" + json.dumps(vars, sort_keys=True)
    hit = _cache.get(key)
    if cache and hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    if _fake_runner is not None:
        data = await _fake_runner(kind, vars)
    else:
        if not connected():
            raise HTTPException(409, "The browser companion isn't connected. Open AI Dungeon in a tab with the NEXUS "
                                     "companion installed.")
        job = _Job(kind, vars)
        _pending.append(job)
        try:
            await asyncio.wait_for(job.done.wait(), JOB_TIMEOUT)
        except asyncio.TimeoutError:
            raise HTTPException(504, "The browser companion didn't answer in time. Is the AI Dungeon tab still open?") from None
        finally:
            _running.pop(job.id, None)
            if job in _pending:
                _pending.remove(job)
        if not job.ok:
            raise HTTPException(502, f"AI Dungeon: {job.error or 'request failed'}"[:300])
        data = job.data
    _cache[key] = (time.monotonic(), data)
    while len(_cache) > 200:
        _cache.popitem(last=False)
    return data


def _ext_only(request: Request) -> None:
    if _fake_runner is not None:
        return
    origin = request.headers.get("origin", "")
    if not origin.startswith(("chrome-extension://", "moz-extension://")):
        raise HTTPException(403, "Only the NEXUS browser companion may call this")


class PollIn(BaseModel):
    version: int = 0
    page: str = Field("", max_length=300)
    wait: float = Field(POLL_SECONDS, ge=0, le=POLL_SECONDS)


@router.post("/poll")
async def poll(body: PollIn, request: Request):
    """Companion long-poll: returns as soon as there is work, else after `wait` seconds."""
    _ext_only(request)
    deadline = time.monotonic() + body.wait
    while True:
        _companion.update(seen=time.monotonic(), version=body.version, page=body.page)
        if _pending:
            jobs = []
            while _pending and len(jobs) < 4:
                j = _pending.popleft()
                _running[j.id] = j
                jobs.append({"id": j.id, "kind": j.kind, "vars": j.vars})
            return {"jobs": jobs}
        if time.monotonic() >= deadline or await request.is_disconnected():
            return {"jobs": []}
        await asyncio.sleep(0.2)


class ResultIn(BaseModel):
    id: str
    ok: bool
    data: Any = None
    error: str = Field("", max_length=1000)


@router.post("/result")
async def result(body: ResultIn, request: Request):
    _ext_only(request)
    _companion["seen"] = time.monotonic()
    job = _running.pop(body.id, None)
    if job is None:
        return {"ok": False}
    job.ok, job.data, job.error = body.ok, body.data, body.error
    job.done.set()
    return {"ok": True}


class PushIn(BaseModel):
    scenario: dict


@router.post("/push")
async def push(body: PushIn, request: Request):
    """“Send to NEXUS” on an AI Dungeon scenario page."""
    _ext_only(request)
    sc = body.scenario
    short = str(sc.get("shortId") or "")
    if not _SHORT.match(short) or not isinstance(sc.get("state"), dict):
        raise HTTPException(400, "Not a scenario")
    _inbox[short] = sc
    _inbox.move_to_end(short)
    while len(_inbox) > 30:
        _inbox.popitem(last=False)
    _cache["scenario:" + json.dumps({"shortId": short}, sort_keys=True)] = (time.monotonic(), sc)
    return {"ok": True, "title": str(sc.get("title") or "")[:200]}


@router.get("/status")
async def status():
    s = await all_settings()
    adult = s.discover_adult_listings
    return {
        "connected": connected(), "companion_version": _companion["version"], "wanted_version": COMPANION_VERSION,
        "page": _companion["page"], "adult": adult,
        "sorts": list(SORTS), "ratings": [r for r in RATINGS if adult or r not in ADULT_RATINGS],
        "inbox": [_item(sc) for sc in reversed(_inbox.values()) if adult or _rating(sc) != "nsfw"],
    }


@router.delete("/inbox/{short}")
async def drop_inbox(short: str):
    _inbox.pop(short, None)
    return {"ok": True}


# ---------------------------------------------------------------- normalising


def _s(v) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _rating(sc: dict) -> str:
    r = _s(sc.get("contentRating"))
    if r in ADULT_RATINGS or sc.get("nsfw"):
        return "nsfw"
    return "sfw" if r in ("Everyone", "Teen") else "unknown"


def _image(url) -> str:
    url = _s(url)
    try:
        from urllib.parse import urlparse

        p = urlparse(url)
    except ValueError:
        return ""
    return url if p.scheme == "https" and p.hostname in IMAGE_HOSTS and not p.port and not p.username else ""


def _item(sc: dict) -> dict:
    user = sc.get("user") if isinstance(sc.get("user"), dict) else {}
    short = _s(sc.get("shortId"))
    return providers._item(
        provider="aidungeon", key=short, kind="scenario", title=_s(sc.get("title")),
        tagline=providers._strip_md(re.sub(r"[_\-—=*~]{4,}", " ", _s(sc.get("description"))), 400), creator=_s(user.get("username")),
        tags=[t for t in (_s(t).strip() for t in sc.get("tags") or []) if t][:12], thumb=_image(sc.get("image")),
        rating=_rating(sc),
        stats={"votes": sc.get("voteCount") or 0, "plays": sc.get("adventuresPlayed") or 0, "saves": sc.get("saveCount") or 0,
               "aid_rating": _s(sc.get("contentRating"))},
        created_at=sc.get("publishedAt") or sc.get("createdAt"), updated_at=sc.get("editedAt") or sc.get("updatedAt"),
        source_url=f"https://play.aidungeon.com/scenario/{short}", format=_s(sc.get("type")) or "scenario",
    )


def _real_scripts(sc: dict) -> dict[str, str]:
    """The scenario's script sources by wizard field name, minus AI Dungeon's no-op templates."""
    state = sc.get("state") if isinstance(sc.get("state"), dict) else {}
    scripts = state.get("scripts") if isinstance(state.get("scripts"), dict) else {}
    if sc.get("scriptsEnabled") is False:
        return {}
    def real(code: str) -> bool:
        return len(code.strip()) > _BOILERPLATE_MAX and "Checkout the repo examples" not in code

    code = {dst: _s(scripts.get(src)) for src, dst in _SCRIPT_KEYS.items()}
    if real(code["gameCodeSharedLibrary"]):  # with a real library, the short hooks that call into it matter too
        return {k: v for k, v in code.items() if v.strip()}
    return {k: v for k, v in code.items() if k != "gameCodeSharedLibrary" and real(v)}


def option_tree(sc: dict) -> list[dict]:
    """Children of a multiple-choice scenario as a flat list with parent links (the root is excluded)."""
    by_id = {_s(o.get("id")): o for o in sc.get("options") or [] if isinstance(o, dict)}
    root_id = _s(sc.get("id"))
    out = []
    for o in by_id.values():
        if o.get("deletedAt") or _s(o.get("id")) == root_id or not _SHORT.match(_s(o.get("shortId"))):
            continue
        parent = by_id.get(_s(o.get("parentScenarioId")))
        state = o.get("state") if isinstance(o.get("state"), dict) else {}
        out.append({"short_id": _s(o["shortId"]), "title": _s(o.get("title")).strip()[:200],
                    "parent": None if parent is None or _s(parent.get("id")) == root_id else _s(parent.get("shortId")),
                    "prompt": _s(state.get("prompt"))[:2000]})
    return out


def draft_from_gql(sc: dict, root: dict | None = None, path: list[str] | None = None) -> Draft:
    """AI Dungeon's GraphQL scenario → wizard Draft. `root` supplies the listing
    details when `sc` is one option of a multiple-choice scenario."""
    state = sc.get("state") if isinstance(sc.get("state"), dict) else {}
    top = root or sc
    memory = _s(state.get("plotEssentials")).strip()
    summary = _s(state.get("storySummary")).strip()
    if summary:
        memory = (memory + "\n\nStory so far: " + summary).strip()
    desc = _s(top.get("description")).strip()
    cards_raw = [c for c in (sc.get("storyCards") or []) + (sc.get("inheritedStoryCards") or []) if isinstance(c, dict)]
    obj = {
        "title": _s(top.get("title")), "description": desc, "prompt": _s(state.get("prompt")), "memory": memory,
        "authorsNote": _s(state.get("authorsNote")), "instructions": state.get("instructions"),
        "tags": top.get("tags") or sc.get("tags") or [], "contentRating": _s(top.get("contentRating") or sc.get("contentRating")),
        "nsfw": bool(top.get("nsfw") or sc.get("nsfw")), "thirdPerson": bool(sc.get("thirdPerson")),
        "storyCards": cards_raw, "user": top.get("user"), "shortId": _s(top.get("shortId")), **_real_scripts(sc),
    }
    d = aid_wizard._from_scenario_obj(obj, "AI Dungeon")
    if root is not None and path:
        d.title = (d.title + " — " + " › ".join(path))[:300]
    d.files = []
    seen = set()
    for c in d.story_cards:
        dup = (c.keys, c.value)
        if dup in seen or (c.use_for_character_creation and not c.keys.strip()):
            c.include = False  # character-creator choices never trigger in play
        seen.add(dup)
    return d


# ---------------------------------------------------------------- browse


async def _adult() -> bool:
    return (await all_settings()).discover_adult_listings


@router.get("/search")
async def search(q: str = Query("", max_length=200), sort: str = "trending", rating: str = "", tag: str = Query("", max_length=60),
                 scripts: bool = False, offset: int = Query(0, ge=0, le=5000), session: AsyncSession = Depends(get_session)):
    adult = await _adult()
    wanted = [r for r in RATINGS if r in {x.strip() for x in rating.split(",")}] or ["Everyone", "Teen"]
    ratings = [r for r in wanted if adult or r not in ADULT_RATINGS] or ["Everyone", "Teen"]
    vars: dict[str, Any] = {"sortOrder": SORTS.get(sort, "trending"), "contentRatingFilters": ratings,
                            "safe": not (set(ratings) & ADULT_RATINGS), "limit": PAGE_SIZE, "offset": offset}
    if q.strip():
        vars["searchTerm"] = q.strip()
    if tag.strip():
        vars["tags"] = [tag.strip().lower()]
    if scripts:
        vars["usesScripts"] = True
    data = await _run("search", vars)
    found = data.get("items") if isinstance(data, dict) else None
    if not isinstance(found, list):
        raise HTTPException(502, "AI Dungeon sent an unexpected search result")
    items = []
    for sc in found:
        if not isinstance(sc, dict) or not _SHORT.match(_s(sc.get("shortId"))):
            continue
        it = _item(sc)
        if it["rating"] == "nsfw" and not adult:
            continue
        items.append(it)
    return {"items": await _annotate(session, items), "has_more": bool(data.get("hasMore")),
            "next_offset": data.get("nextOffset") if isinstance(data.get("nextOffset"), int) else offset + PAGE_SIZE}


async def _scenario(short: str) -> dict:
    if not _SHORT.match(short):
        raise HTTPException(400, "Not an AI Dungeon scenario id")
    sc = await _run("scenario", {"shortId": short})
    if not isinstance(sc, dict) or not isinstance(sc.get("state"), dict):
        raise HTTPException(404, "AI Dungeon has no published scenario with that id (or it is private)")
    if _rating(sc) == "nsfw" and not await _adult():
        raise HTTPException(403, "This scenario is rated Mature/Unrated on AI Dungeon. Enable Include adult (18+) listings in Discover to view it.")
    return sc


async def _draft(root: dict, leaf_short: str | None) -> Draft:
    tree = option_tree(root)
    if not leaf_short or leaf_short == _s(root.get("shortId")):
        return draft_from_gql(root)
    nodes = {o["short_id"]: o for o in tree}
    if leaf_short not in nodes:
        raise HTTPException(400, "That option doesn't belong to this scenario")
    path, cur = [], nodes[leaf_short]
    while cur:
        path.insert(0, cur["title"] or "option")
        cur = nodes.get(cur["parent"]) if cur["parent"] else None
    return draft_from_gql(await _scenario(leaf_short), root, path)


@router.get("/scenario/{short}")
async def scenario(short: str, option: str = Query("", max_length=40), session: AsyncSession = Depends(get_session)):
    root = await _scenario(short)
    tree = option_tree(root)
    draft = await _draft(root, option or None)
    item = _item(root)
    await _mark(session, item, viewed_at=_now())
    await session.commit()
    return {
        "item": (await _annotate(session, [item]))[0], "type": _s(root.get("type")) or "simple", "options": tree,
        "needs_option": bool(tree) and _s(root.get("type")) == "multipleChoice",
        "about": _s(root.get("advancedDescription"))[:20000], "story_card_count": root.get("storyCardCount") or 0,
        "draft": aid_wizard._finish(draft),
    }


class BridgeImport(BaseModel):
    short_id: str
    option: str = ""
    draft: Draft | None = None  # the preview's (possibly edited) draft; fetched again when absent
    play: bool = True
    values: dict[str, str] = {}
    model: str = ""
    instructions_mode: Literal["add", "replace"] = "add"


async def _cover_b64(url: str) -> str | None:
    if not url:
        return None
    try:
        blob, _ = await providers.get_bytes(url, 10 * 1024 * 1024)
    except (ProviderError, Exception):  # a missing cover never blocks an import
        return None
    return base64.b64encode(blob).decode() if cards.image_mime(blob) else None


@router.post("/import", response_model=SaveOut)
async def import_scenario(body: BridgeImport, session: AsyncSession = Depends(get_session)):
    root = await _scenario(body.short_id)
    tree = option_tree(root)
    leaf = body.option or None
    if tree and _s(root.get("type")) == "multipleChoice":
        if not leaf:
            raise HTTPException(400, "Choose one of the scenario's options first.")
        if any(o["parent"] == leaf for o in tree):
            raise HTTPException(400, "That option has further choices — pick one of them.")
    fetched = await _draft(root, leaf)
    d = body.draft or fetched
    # provenance and scripts always come from what AI Dungeon sent, never from the client
    d.creator, d.source_url, d.scripts, d.options = fetched.creator, fetched.source_url, fetched.scripts, []
    d.content_rating = fetched.content_rating
    item = _item(root)
    if not d.cover_b64:
        d.cover_b64 = await _cover_b64(item["thumb"])
    out = await aid_wizard.save(SaveIn(draft=d, authorization="personal", play=body.play, values=body.values, model=body.model,
                                       keep_history=False, instructions_mode=body.instructions_mode), session)
    from .models import Scenario

    sc = await session.get(Scenario, out.scenario.id)
    leaf_sc = await _scenario(leaf) if leaf else root
    code = _real_scripts(leaf_sc)
    sc.source = {**(sc.source or {}), "short_id": body.short_id, "option": leaf or "", "via": "companion",
                 "aid_type": _s(root.get("type")), "has_script_source": bool(code)}
    if code:  # kept on disk for the scripting layer; never executed at import
        SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
        (SCRIPT_DIR / f"{sc.id}.json").write_text(json.dumps(code), encoding="utf-8")
    await _mark(session, item, imported_at=_now(), scenario_id=sc.id)
    await session.commit()
    _inbox.pop(body.short_id, None)
    out.scenario.source = sc.source
    return out
