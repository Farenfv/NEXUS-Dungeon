"""Deterministic stand-ins for the Discover providers — TESTS ONLY.

Enabled by NEXUS_FAKE_DISCOVER=1 (Playwright) or by tests calling install().
It answers the same URLs the real Chub/RisuRealm adapters call, through an
httpx MockTransport, so the adapters' parsing and the router's filtering are
exercised exactly as in production — without touching the internet.
"""

from __future__ import annotations

import base64
import json
import re
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from . import cards, providers

_GENRES = ["Fantasy", "Sci-Fi", "Horror", "Romance", "Mystery"]
_KINDS = ["Adventure", "Scenario", "Simulator", None]


def _chub_chars() -> list[dict]:
    out = []
    for i in range(30):
        g = _GENRES[i % len(_GENRES)]
        k = _KINDS[i % len(_KINDS)]
        name = f"{g} Tale {i + 1:02d}"
        out.append({
            "fullPath": f"tester/{g.lower().replace('-', '')}-tale-{i + 1:02d}", "name": name, "id": 1000 + i,
            "tagline": f"A {g.lower()} story card number {i + 1}.", "description": f"**{name}** — a {g.lower()} test card.",
            "topics": [g, "SFW", "TAVERN"] + ([k] if k else []), "nsfw_image": False,
            "starCount": 5000 - i * 100, "nChats": 900 - i, "n_favorites": 50, "nTokens": 900 + i,
            "createdAt": f"2026-10-{(i % 28) + 1:02d}T10:00:00Z", "lastActivityAt": f"2026-11-{(i % 7) + 1:02d}T10:00:00Z",
            "avatar_url": f"https://avatars.charhub.io/avatars/tester/{g.lower().replace('-', '')}-tale-{i + 1:02d}/avatar.webp",
        })
    out.append({**out[0], "fullPath": "tester/velvet-night", "name": "Velvet Night", "id": 2001,
                "tagline": "An adult romance card.", "topics": ["Romance", "NSFW"], "nsfw_image": True,
                "avatar_url": "https://avatars.charhub.io/avatars/tester/velvet-night/avatar.webp"})
    return out


CHUB = _chub_chars()
LORE = [{"fullPath": f"lorebooks/tester/realm-of-ash-{i}", "name": f"Realm of Ash {i}", "id": 3000 + i,
         "tagline": "Lorebook for a burned empire.", "description": "The empire of Ash fell in a night of fire.",
         "topics": ["Fantasy", "Lorebook"], "nsfw_image": False, "starCount": 300 - i, "nTokens": 4000,
         "createdAt": "2026-09-01T00:00:00Z", "lastActivityAt": "2026-09-02T00:00:00Z",
         "avatar_url": f"https://avatars.charhub.io/avatars/lorebooks/tester/realm-of-ash-{i}/avatar.webp"}
        for i in range(3)]
RISU = [
    {"id": "11111111-2222-3333-4444-555555555555", "name": "Risu Wanderer", "desc": "A wandering bard from RisuRealm.",
     "download": "12.3k", "img": "aa11", "tags": ["fantasy", "sfw"], "authorname": "risu_tester", "license": "CC BY-NC 4.0",
     "haslore": True, "type": "normal", "date": 29900000},
    {"id": "99999999-8888-7777-6666-555555555555", "name": "Huge Expression Pack", "desc": "Bundles 2,000 images.",
     "download": "900k", "img": "bb22", "tags": ["fantasy"], "authorname": "risu_tester", "license": "",
     "haslore": False, "type": "normal", "date": 29900001},
]

PLACEHOLDER = cards.placeholder_png("x", 64, 96)


def _definition(n: dict) -> dict:
    name = n["name"]
    return {
        "name": name, "description": f"{{{{char}}}} is the keeper of the {name} story.",
        "personality": "Warm, curious, a little mischievous.", "scenario": "{{user}} arrives at a lantern-lit inn.",
        "first_message": f"*{name} looks up from the hearth.* Welcome, {{{{user}}}}.",
        "alternate_greetings": [f"*Rain hammers the shutters.* {name} waves you in."],
        "example_dialogs": "<START>\n{{user}}: Hello?\n{{char}}: Come in, come in.",
        "embedded_lorebook": {"entries": [{"keys": ["hearth"], "content": "The hearth never goes out.", "name": "Hearth"}]},
        "system_prompt": "", "post_history_instructions": "",
    }


def _card_png(n: dict, *, extensions: dict | None = None) -> bytes:
    d = _definition(n)
    v2 = {"spec": "chara_card_v2", "spec_version": "2.0", "data": {
        "name": d["name"], "description": d["description"], "personality": d["personality"], "scenario": d["scenario"],
        "first_mes": d["first_message"], "mes_example": d["example_dialogs"], "alternate_greetings": d["alternate_greetings"],
        "tags": n["topics"], "creator_notes": n["tagline"], "character_book": d["embedded_lorebook"], "extensions": extensions or {}}}
    b64 = base64.b64encode(json.dumps(v2).encode()).decode()
    return cards.embed_text_chunks(cards.placeholder_png(n["name"]), {"chara": b64})


def _json(data, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


def _chub_search(params: dict) -> httpx.Response:
    p = {k: v[0] for k, v in params.items()}
    pool = LORE if p.get("namespace") == "lorebooks" else CHUB
    nsfw = p.get("nsfw") == "true"
    q = p.get("search", "").lower()
    topics = [t for t in p.get("topics", "").split(",") if t]
    rows = [n for n in pool if (nsfw or not n["nsfw_image"]) and q in n["name"].lower()
            and all(t in n["topics"] for t in topics)]
    if p.get("sort") in ("created_at", "last_activity_at"):
        rows.sort(key=lambda n: n["createdAt"], reverse=True)
    else:
        rows.sort(key=lambda n: n["starCount"], reverse=True)
    first, page = int(p.get("first", 24)), int(p.get("page", 1))
    return _json({"data": {"count": len(rows), "nodes": rows[(page - 1) * first: page * first]}})


def _handler(request: httpx.Request) -> httpx.Response:
    u = urlparse(str(request.url))
    host, path = u.hostname, unquote(u.path)
    if host == "api.chub.ai":
        if path == "/search":
            return _chub_search(parse_qs(u.query))
        m = re.match(r"^/api/(characters|lorebooks)/(.+)$", path)
        if m:
            key = m.group(2) if m.group(1) == "characters" else "lorebooks/" + m.group(2)
            n = next((x for x in CHUB + LORE if x["fullPath"] == key), None)
            if n is None:
                return _json({"detail": "Not Found"}, 404)
            return _json({"node": {**n, "definition": _definition(n), "max_res_url": ""}})
    if host == "avatars.charhub.io":
        m = re.match(r"^/avatars/(.+)/(chara_card_v2\.png|avatar\.webp)$", path)
        if m:
            n = next((x for x in CHUB if x["fullPath"] == m.group(1)), None)
            if m.group(2) == "avatar.webp":
                return httpx.Response(200, content=PLACEHOLDER, headers={"content-type": "image/png"})
            if n:
                return httpx.Response(200, content=_card_png(n), headers={"content-type": "image/png"})
        return httpx.Response(404)
    if host == "sv.risuai.xyz":
        if path.startswith("/realm/"):
            arg = path[len("/realm/"):]
            page = int(re.search(r"page==(\d+)", arg).group(1)) if re.search(r"page==(\d+)", arg) else 0
            words = re.search(r"search==(.*?) __shared", arg)
            q = (words.group(1) if words else "").lower().split()
            rows = [r for r in RISU if all(w in (r["name"] + " " + " ".join(r["tags"]) + " " + r["desc"]).lower()
                                           or w in ("rpg", "scenario", "simulator") for w in q)]
            return _json(rows if page == 0 else [])
        m = re.match(r"^/hub/info/(.+)$", path)
        if m:
            r = next((x for x in RISU if x["id"] == m.group(1)), None)
            return _json(r) if r else _json({"error": "not found"}, 404)
        if path.startswith("/resource/"):
            return httpx.Response(200, content=PLACEHOLDER, headers={"content-type": "image/png"})
    if host == "realm.risuai.net":
        m = re.match(r"^/api/v1/download/dynamic/(.+)$", path)
        if m:
            if m.group(1) == RISU[1]["id"]:
                return httpx.Response(200, stream=httpx.ByteStream(b"x" * 1024),
                                      headers={"content-type": "application/charx", "content-length": str(300 * 1024 * 1024)})
            r = next((x for x in RISU if x["id"] == m.group(1)), None)
            if r:
                n = {"name": r["name"], "topics": r["tags"], "tagline": r["desc"]}
                fixture = {"risuai": {"modules": [{"name": "Dormant clock", "body": "INERT_CLOCK_FIXTURE"}]}}
                return httpx.Response(200, content=_card_png(n, extensions=fixture), headers={"content-type": "image/png"})
    return httpx.Response(404, json={"error": f"fake discover: no route for {host}{path}"})


# ---------------------------------------------------------------- AI Dungeon (browser companion stand-in)

_LIB = "// shared library\nstate.hp = state.hp ?? 20\nfunction roll(n) { return Math.floor(Math.random() * n) + 1 }\n" + "// pad\n" * 120


def _aid_card(i, title, keys, value, type_="character", creation=False):
    return {"id": str(i), "type": type_, "keys": keys, "value": value, "title": title, "description": "",
            "useForCharacterCreation": creation, "deletedAt": None}


def _aid(short, title, type_="simple", rating="Everyone", **kw):
    state = {"prompt": kw.pop("prompt", ""), "plotEssentials": kw.pop("memory", ""), "authorsNote": kw.pop("note", ""),
             "instructions": kw.pop("instructions", {}), "storySummary": "",
             "scripts": kw.pop("scripts", {"onInput": "", "onOutput": "", "onModelContext": "", "sharedLibrary": ""})}
    base = {"id": kw.pop("id", short), "shortId": short, "title": title, "description": kw.pop("description", f"About {title}."),
            "advancedDescription": None, "image": "https://images.aidungeon.com/user_content/1/images/uploads/" + short + ".png",
            "type": type_, "tags": kw.pop("tags", ["fantasy"]), "contentRating": rating, "nsfw": None, "thirdPerson": False,
            "scriptsEnabled": kw.pop("scripts_enabled", False), "storyCardCount": len(kw.get("storyCards", [])),
            "voteCount": kw.pop("votes", 10), "saveCount": 3, "adventuresPlayed": kw.pop("plays", 100),
            "publishedAt": "2026-01-02T03:04:05.000Z", "editedAt": "2026-02-02T03:04:05.000Z", "published": True,
            "deletedAt": None, "contentType": "scenario", "user": {"username": kw.pop("creator", "QuillSmith")}, "state": state,
            "options": [], "storyCards": [], "inheritedStoryCards": []}
    base.update(kw)
    return base


def _aid_data() -> dict[str, dict]:
    quick = _aid("quick001", "Pick Your Path", "multipleChoice", prompt="Pick a setting...", id="100", votes=900, plays=50000,
                 creator="aidungeon", tags=["quickstart"])
    quick["options"] = [
        {"id": "100", "shortId": "quick001", "title": "Pick Your Path", "parentScenarioId": None, "deletedAt": None, "state": {"prompt": "Pick a setting..."}},
        {"id": "101", "shortId": "quickFan1", "title": "fantasy", "parentScenarioId": "100", "deletedAt": None, "state": {"prompt": "Select a character..."}},
        {"id": "102", "shortId": "quickKnt1", "title": "knight", "parentScenarioId": "101", "deletedAt": None, "state": {"prompt": "You are ${character.name}, a knight..."}},
        {"id": "103", "shortId": "quickWiz1", "title": "wizard", "parentScenarioId": "101", "deletedAt": None, "state": {"prompt": "You are ${character.name}, a wizard..."}},
        {"id": "104", "shortId": "quickOld1", "title": "retired", "parentScenarioId": "100", "deletedAt": "2025-01-01T00:00:00Z", "state": {"prompt": "x"}},
    ]
    rows = [
        _aid("basic001", "The Lantern Road", prompt="You walk the Lantern Road at dusk. A cart lies overturned ahead.",
             memory="The Lantern Road is watched by the Wardens.", note="Quiet, eerie tone.", votes=40, plays=1200),
        quick,
        _aid("quickKnt1", "knight", id="102", prompt="You are ${character.name}, a knight of Larion. The gate horn sounds.",
             memory="Larion is at war."),
        _aid("quickWiz1", "wizard", id="103", prompt="You are ${character.name}, a wizard in a tower."),
        _aid("cards001", "Harbor of Glass", prompt="The glass harbor glitters. ${What is your trade?} is your trade.",
             memory="${character.name} arrived by ship.", instructions={"type": "scenario", "scenario": "Narrate in present tense.", "custom": None},
             storyCards=[_aid_card(1, "Mira", "Mira, harbormaster", "Mira runs the harbor and trusts no one."),
                         _aid_card(2, "Glass Harbor", "harbor, docks", "A harbor paved with sea glass.", "location"),
                         _aid_card(3, "Sailor", "", "You are a sailor.", "class", True)],
             inheritedStoryCards=[_aid_card(4, "The Wardens", "warden", "The Wardens police the coast.", "faction")],
             tags=["fantasy", "mystery"], votes=300, plays=9000),
        _aid("script001", "Dice & Dragons", prompt="A dragon circles above. Your HP: 20.", scripts_enabled=True,
             scripts={"onInput": "const modifier = (text) => { return { text: lib(text) } }\nmodifier(text)", "onOutput": "",
                      "onModelContext": "", "sharedLibrary": _LIB}, tags=["rpg", "dice"], votes=120, plays=4000),
        _aid("adult001", "After Hours", rating="Mature", prompt="The club is closing.", tags=["romance"]),
    ]
    return {r["shortId"]: r for r in rows}


AID = _aid_data()
_AID_LISTED = ["basic001", "quick001", "cards001", "script001", "adult001"]


async def aid_runner(kind: str, vars: dict):
    """Answers bridge jobs the way the companion would (filters applied like AI Dungeon's search)."""
    if kind == "scenario":
        return AID.get(vars.get("shortId"))
    rows = [AID[k] for k in _AID_LISTED if AID[k]["contentRating"] in vars.get("contentRatingFilters", [])]
    term = (vars.get("searchTerm") or "").lower()
    if term:
        rows = [r for r in rows if term in (r["title"] + " " + r["description"]).lower()]
    if vars.get("tags"):
        rows = [r for r in rows if set(vars["tags"]) & set(r["tags"])]
    if vars.get("usesScripts"):
        rows = [r for r in rows if r["scriptsEnabled"]]
    if vars.get("sortOrder") == "popular":
        rows = sorted(rows, key=lambda r: -r["voteCount"])
    off = vars.get("offset", 0)
    return {"items": [{k: v for k, v in r.items() if k not in ("state", "options", "storyCards", "inheritedStoryCards")}
                      for r in rows[off:off + 3]], "total": len(rows), "hasMore": off + 3 < len(rows), "nextOffset": off + 3}


def install() -> None:
    providers.transport = httpx.MockTransport(_handler)
    providers.clear_cache()
    from . import aid_bridge

    aid_bridge.set_fake_runner(aid_runner)
