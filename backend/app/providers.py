"""Online community libraries for Discover.

Only providers that publish content for download and don't forbid this kind
of access are implemented (see DISCOVER_RESEARCH.md):

* Chub AI  — public search/detail API; character cards as V2 PNGs, lorebooks.
* RisuRealm — public listing API used by the open-source RisuAI client;
  downloads may be PNG, JSON or CHARX (zip with expression art — capped).

Every provider normalises its listings to the same dict shape (`_item`), so
the router and UI never see provider-specific fields. All network access is
read-only, anonymous (no accounts, no cookies), and goes through one shared
httpx client that tests replace with a MockTransport.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

from . import cards

USER_AGENT = "NEXUS-Dungeon/0.6 (local personal storytelling app; read-only)"
PAGE_SIZE = 24
CACHE_SECONDS = 300

TABS = ("adventures", "scenarios", "characters", "worlds", "lorebooks")
SORTS = ("popular", "trending", "newest", "updated")

# id -> (label, Chub topic, RisuRealm keyword)
GENRES: dict[str, tuple[str, str, str]] = {
    "fantasy": ("Fantasy", "Fantasy", "fantasy"),
    "scifi": ("Sci-fi", "Sci-Fi", "sci-fi"),
    "horror": ("Horror", "Horror", "horror"),
    "romance": ("Romance", "Romance", "romance"),
    "mystery": ("Mystery", "Mystery", "mystery"),
    "modern": ("Modern", "Modern", "modern"),
    "historical": ("Historical", "Historical", "historical"),
    "comedy": ("Comedy", "Comedy", "comedy"),
    "drama": ("Drama", "Drama", "drama"),
    "action": ("Action", "Action", "action"),
    "cyberpunk": ("Cyberpunk", "Cyberpunk", "cyberpunk"),
    "postapoc": ("Post-apocalyptic", "Post-Apocalyptic", "apocalypse"),
    "anime": ("Anime", "Anime", "anime"),
    "isekai": ("Isekai", "Isekai", "isekai"),
}

_NSFW_TAGS = {"nsfw", "explicit", "smut", "lewd", "18+", "r18", "r-18", "sex", "porn", "nsfl"}
_NOISE_TAGS = {"root", "tavern", "sfw", "nsfw", "nsfl", "ai", "oc"}


class ProviderError(Exception):
    """A provider failed or returned something unusable (message is user-facing)."""


class TooLarge(ProviderError):
    def __init__(self, size: int, limit: int):
        self.size, self.limit = size, limit
        super().__init__(f"This download is {size / 1048576:.0f} MB — over the {limit / 1048576:.0f} MB limit "
                         "set in Discover settings (mostly bundled expression art).")


@dataclass
class Query:
    tab: str = "characters"
    q: str = ""
    genre: str = ""
    sort: str = "popular"
    page: int = 1
    adult: bool = False


@dataclass
class Fetched:
    """What an import downloads: a parsed character card, or lorebook entries."""
    card: cards.ParsedCard | None = None
    lore_name: str = ""
    lore_description: str = ""
    lore_entries: list[dict] | None = None
    image_png: bytes | None = None


# ---------------------------------------------------------------- HTTP

transport: httpx.AsyncBaseTransport | None = None  # tests inject httpx.MockTransport here
_client: httpx.AsyncClient | None = None
_client_transport: object = None
_cache: dict[str, tuple[float, object]] = {}
_sem = asyncio.Semaphore(6)  # be polite: at most 6 requests in flight across providers


def client() -> httpx.AsyncClient:
    global _client, _client_transport
    if _client is None or _client_transport is not transport or _client.is_closed:
        _client = httpx.AsyncClient(
            transport=transport, timeout=httpx.Timeout(20.0, connect=8.0), follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json, image/*;q=0.9, */*;q=0.5"},
        )
        _client_transport = transport
    return _client


def clear_cache() -> None:
    _cache.clear()


async def get_json(url: str, *, params: dict | None = None, headers: dict | None = None, cache: bool = True) -> Any:
    key = url + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    hit = _cache.get(key)
    if cache and hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    async with _sem:
        try:
            r = await client().get(url, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderError("timed out — the site may be slow or down") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"couldn't connect ({exc.__class__.__name__}) — are you online?") from exc
    if r.status_code == 429:
        raise ProviderError("rate-limited by the site — wait a minute and retry")
    if r.status_code == 404:
        raise ProviderError("not found (it may have been deleted or made private)")
    if r.status_code >= 400:
        raise ProviderError(f"the site answered HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError as exc:
        raise ProviderError("the site sent something that isn't JSON (its API may have changed)") from exc
    if cache:
        if len(_cache) > 500:
            _cache.clear()
        _cache[key] = (time.monotonic(), data)
    return data


async def get_bytes(url: str, limit: int, *, headers: dict | None = None) -> tuple[bytes, str]:
    """Download with a hard size cap (checked on the header *and* while streaming)."""
    async with _sem:
        try:
            async with client().stream("GET", url, headers=headers) as r:
                if r.status_code == 404:
                    raise ProviderError("the file is gone (deleted or made private)")
                if r.status_code >= 400:
                    raise ProviderError(f"download failed (HTTP {r.status_code})")
                size = int(r.headers.get("content-length") or 0)
                if size > limit:
                    raise TooLarge(size, limit)
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > limit:
                        raise TooLarge(max(size, len(buf)), limit)
                return bytes(buf), r.headers.get("content-type", "")
        except httpx.TimeoutException as exc:
            raise ProviderError("download timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"download failed ({exc.__class__.__name__})") from exc


async def head_size(url: str, *, headers: dict | None = None) -> tuple[int | None, str]:
    """Content length/type without downloading the body (stream, read headers, close)."""
    async with _sem:
        try:
            async with client().stream("GET", url, headers=headers) as r:
                if r.status_code >= 400:
                    return None, ""
                n = r.headers.get("content-length")
                return (int(n) if n else None), r.headers.get("content-type", "")
        except httpx.HTTPError:
            return None, ""


# ---------------------------------------------------------------- helpers

def _clean_tags(tags) -> list[str]:
    out, seen = [], set()
    for t in tags or []:
        t = str(t).strip()
        if t and t.lower() not in _NOISE_TAGS and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:12]


def _rating(tags, flagged: bool | None) -> str:
    low = {str(t).strip().lower() for t in tags or []}
    if flagged or low & _NSFW_TAGS:
        return "nsfw"
    if flagged is False or "sfw" in low:
        return "sfw"
    return "unknown"


def _item(**kw) -> dict:
    base = {
        "provider": "", "key": "", "kind": "character", "title": "", "tagline": "", "creator": "", "tags": [],
        "thumb": "", "rating": "unknown", "stats": {}, "created_at": None, "updated_at": None, "source_url": "",
        "license": "", "has_lore": None, "format": "",
    }
    base.update(kw)
    base["title"] = (base["title"] or "Untitled").strip()[:200]
    base["tagline"] = (base["tagline"] or "").strip()[:400]
    return base


def _strip_md(text: str, n: int = 300) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text or "")       # images
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)          # links -> text
    text = re.sub(r"<[^>]+>", "", text)                            # html tags
    text = re.sub(r"[#*_`>~|]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:n]


# ---------------------------------------------------------------- Chub AI

class Chub:
    id = "chub"
    name = "Chub AI"
    site = "https://chub.ai"
    terms_url = "https://chub.ai/tos"
    tabs = set(TABS)
    note = "Large SillyTavern card library. Cards download as V2 PNGs with any embedded lorebook."
    API = "https://api.chub.ai"
    _SORT = {"popular": "download_count", "trending": "trending", "newest": "created_at", "updated": "last_activity_at"}
    _TAB_TOPIC = {"adventures": "Adventure", "scenarios": "Scenario", "worlds": "Simulator", "characters": "", "lorebooks": ""}

    async def search(self, q: Query) -> tuple[list[dict], bool, int | None]:
        lore = q.tab == "lorebooks"
        topics = [t for t in (self._TAB_TOPIC.get(q.tab, ""), GENRES.get(q.genre, ("", "", ""))[1]) if t]
        params = {
            "search": q.q.strip(), "first": PAGE_SIZE, "page": max(1, q.page), "sort": self._SORT.get(q.sort, "download_count"),
            "namespace": "lorebooks" if lore else "characters", "nsfw": str(q.adult).lower(), "nsfl": "false",
            "include_forks": "true", "venus": "false",
        }
        if topics:
            params["topics"] = ",".join(topics)
        data = await get_json(f"{self.API}/search", params=params)
        d = data.get("data", data) if isinstance(data, dict) else {}
        nodes = d.get("nodes") or []
        total = d.get("count")
        items = [self._norm(n, lore, q.adult) for n in nodes if isinstance(n, dict) and n.get("fullPath")]
        has_more = bool(nodes) and (total is None or max(1, q.page) * PAGE_SIZE < int(total))
        return items, has_more, total

    def _norm(self, n: dict, lore: bool, adult_query: bool = False) -> dict:
        path = n["fullPath"]
        topics = n.get("topics") or []
        tokens = n.get("nTokens")
        # Chub flags adult cards itself (the "NSFW" topic its own filter uses, or
        # nsfw_image); everything else is SFW — most SFW cards carry no tag at all.
        rating = "nsfw" if n.get("nsfw_image") or _rating(topics, None) == "nsfw" else "sfw"
        return _item(
            provider=self.id, key=path, kind="lorebook" if lore else "character", title=n.get("name") or path,
            tagline=n.get("tagline") or _strip_md(n.get("description") or "", 200),
            creator=(path.split("/")[1] if lore and path.count("/") >= 2 else path.split("/")[0]),
            tags=_clean_tags(topics), thumb=n.get("avatar_url") or "",
            rating=rating,
            stats={k: v for k, v in (("downloads", n.get("starCount")), ("chats", n.get("nChats")),
                                     ("favorites", n.get("n_favorites")), ("tokens", tokens)) if v},
            created_at=n.get("createdAt"), updated_at=n.get("lastActivityAt"),
            source_url=f"https://chub.ai/{path}" if lore else f"https://chub.ai/characters/{path}",
            format="lorebook" if lore else "card",
        )

    def _api_path(self, kind: str, key: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+(/[A-Za-z0-9_.\-]+){1,2}", key):
            raise ProviderError("invalid Chub item id")
        if kind == "lorebook":
            return f"{self.API}/api/lorebooks/{key.removeprefix('lorebooks/')}"
        return f"{self.API}/api/characters/{key}"

    async def detail(self, kind: str, key: str) -> dict:
        data = await get_json(self._api_path(kind, key), params={"full": "true"})
        n = (data or {}).get("node") or {}
        if not n:
            raise ProviderError("Chub returned no data for this item")
        d = n.get("definition") or {}
        book = d.get("embedded_lorebook") if isinstance(d.get("embedded_lorebook"), dict) else None
        entries = cards.lorebook_entries(book) if book else []
        item = self._norm({**n, "fullPath": n.get("fullPath") or key}, kind == "lorebook", adult_query=True)
        greetings = [g for g in [d.get("first_message") or ""] + list(d.get("alternate_greetings") or []) if str(g).strip()]
        return {
            **item, "has_lore": bool(entries),
            "description": n.get("description") or "",
            "greetings": [str(g) for g in greetings][:30],
            "character": {"name": d.get("name") or n.get("name") or "", "description": d.get("description") or "",
                          "personality": d.get("personality") or "", "scenario": d.get("scenario") or ""}
            if kind != "lorebook" else None,
            "lore": [{"name": e["name"], "keywords": e["keywords"], "content": e["content"][:400]} for e in entries[:60]],
            "lore_count": len(entries), "size_bytes": None,
            "image_full": n.get("max_res_url") or "",
        }

    async def fetch(self, kind: str, key: str, limit: int) -> Fetched:
        if kind == "lorebook":
            data = await get_json(self._api_path(kind, key), params={"full": "true"}, cache=False)
            n = (data or {}).get("node") or {}
            book = (n.get("definition") or {}).get("embedded_lorebook")
            entries = cards.lorebook_entries(book if isinstance(book, dict) else None)
            if not entries:
                raise ProviderError("this lorebook has no usable entries")
            return Fetched(lore_name=n.get("name") or key, lore_description=_strip_md(n.get("description") or "", 600),
                           lore_entries=entries)
        self._api_path(kind, key)  # validates the key
        png_url = f"https://avatars.charhub.io/avatars/{key}/chara_card_v2.png"
        try:
            blob, _ = await get_bytes(png_url, min(limit, cards.MAX_CARD_BYTES))
            return Fetched(card=cards.parse_card(blob, "card.png"))
        except (ProviderError, cards.CardError):
            pass
        # Fallback: rebuild the card from the API definition (some PNGs lack metadata).
        data = await get_json(self._api_path(kind, key), params={"full": "true"}, cache=False)
        n = (data or {}).get("node") or {}
        d = n.get("definition") or {}
        if not d.get("name") and not n.get("name"):
            raise ProviderError("couldn't download this card")
        card_json = {"spec": "chara_card_v2", "spec_version": "2.0", "data": {
            "name": d.get("name") or n.get("name"), "description": d.get("description") or "",
            "personality": d.get("personality") or "", "scenario": d.get("scenario") or "",
            "first_mes": d.get("first_message") or "", "mes_example": d.get("example_dialogs") or "",
            "creator_notes": n.get("description") or "", "system_prompt": d.get("system_prompt") or "",
            "post_history_instructions": d.get("post_history_instructions") or "",
            "alternate_greetings": d.get("alternate_greetings") or [], "tags": n.get("topics") or [],
            "creator": key.split("/")[0], "character_book": d.get("embedded_lorebook") or None, "extensions": {},
        }}
        card = cards.card_from_json(card_json)
        if n.get("avatar_url"):
            try:
                img, ctype = await get_bytes(n["max_res_url"] or n["avatar_url"], 15 * 1048576)
                if cards.image_mime(img):
                    card.image_png = img
            except ProviderError:
                pass
        return Fetched(card=card)


# ---------------------------------------------------------------- RisuRealm

class Risu:
    id = "risu"
    name = "RisuRealm"
    site = "https://realm.risuai.net"
    terms_url = "https://realm.risuai.net"
    tabs = {"adventures", "scenarios", "characters", "worlds"}
    note = ("RisuAI's character library (many Korean/English cards). Each card shows its license; "
            "cards bundling lots of art (CHARX) can be very large and are skipped above your size limit.")
    HUB = "https://sv.risuai.xyz"
    DL = "https://realm.risuai.net/api/v1/download/dynamic"
    _SORT = {"popular": "downloads", "trending": "trending", "newest": "", "updated": ""}
    _TAB_WORD = {"adventures": "rpg", "scenarios": "scenario", "worlds": "simulator", "characters": ""}
    PAGE = 30

    async def search(self, q: Query) -> tuple[list[dict], bool, int | None]:
        words = " ".join(w for w in (q.q.strip(), self._TAB_WORD.get(q.tab, ""), GENRES.get(q.genre, ("", "", ""))[2]) if w)
        arg = (f"search=={words} __shared&&page=={max(1, q.page) - 1}&&nsfw=={str(q.adult).lower()}"
               f"&&sort=={self._SORT.get(q.sort, 'downloads')}&&web==other")
        data = await get_json(f"{self.HUB}/realm/{quote(arg, safe='')}")
        rows = data if isinstance(data, list) else (data or {}).get("cards") or []
        items = [self._norm(r, q.adult) for r in rows if isinstance(r, dict) and r.get("id")]
        return items, len(rows) >= self.PAGE, None

    def _norm(self, r: dict, adult_query: bool) -> dict:
        tags = r.get("tags") or []
        date = r.get("date")
        iso = None
        if isinstance(date, (int, float)) and date > 0:  # minutes since the epoch
            iso = datetime.fromtimestamp(date * 60, timezone.utc).isoformat()
        flagged = r.get("nsfw")
        rating = _rating(tags, flagged if isinstance(flagged, bool) else None)
        if rating == "unknown":
            # SFW searches are filtered by RisuRealm itself; in adult searches an
            # untagged card might be either, so treat it as adult (blurred).
            rating = "nsfw" if adult_query else "sfw"
        return _item(
            provider=self.id, key=r["id"], kind="character", title=r.get("name") or "Untitled",
            tagline=_strip_md(r.get("desc") or "", 200), creator=r.get("authorname") or "",
            tags=_clean_tags(tags), thumb=f"{self.HUB}/resource/{r['img']}" if r.get("img") else "",
            rating=rating, stats={"downloads": r.get("download")} if r.get("download") else {},
            created_at=iso, updated_at=iso, source_url=f"https://realm.risuai.net/character/{r['id']}",
            license=r.get("license") or "", has_lore=bool(r.get("haslore")),
            format=r.get("type") or "",
        )

    def _check(self, key: str) -> None:
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", key):
            raise ProviderError("invalid RisuRealm item id")

    async def detail(self, kind: str, key: str) -> dict:
        self._check(key)
        info = await get_json(f"{self.HUB}/hub/info/{key}")
        if not isinstance(info, dict) or not info.get("id"):
            raise ProviderError("RisuRealm returned no data for this card")
        item = self._norm(info, adult_query=False)
        size, ctype = await head_size(f"{self.DL}/{key}?cors=true", headers={"x-risu-api-version": "4"})
        return {**item, "description": info.get("desc") or "", "greetings": [], "character": None, "lore": [],
                "lore_count": None, "size_bytes": size, "download_type": ctype.split(";")[0],
                "image_full": item["thumb"]}

    async def fetch(self, kind: str, key: str, limit: int) -> Fetched:
        self._check(key)
        blob, ctype = await get_bytes(f"{self.DL}/{key}?cors=true", limit, headers={"x-risu-api-version": "4"})
        try:
            card = cards.parse_card(blob, "card.charx" if blob[:2] == b"PK" else "card")
        except cards.CardError as exc:
            raise ProviderError(f"couldn't read this card: {exc}") from exc
        return Fetched(card=card)


PROVIDERS: dict[str, Any] = {"chub": Chub(), "risu": Risu()}
