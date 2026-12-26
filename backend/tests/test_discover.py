"""Discover: provider adapters (against the fake transport), content gating,
favorites/history, Import & Play, thumbnails, and local-file imports
(CHARX, SillyTavern World Info, AI Dungeon exports)."""

import io
import json
import zipfile

import httpx
import pytest

from app import cards, fake_discover, providers


@pytest.fixture()
def disc(client):
    fake_discover.install()
    client.put("/api/settings", json={"discover_online": True, "discover_adult_listings": False})
    yield client
    providers.transport = None
    providers.clear_cache()
    client.put("/api/settings", json={"discover_online": False, "discover_adult_listings": False})


def _adult_on(client):
    r = client.put("/api/settings", json={"discover_adult_listings": True})
    assert r.status_code == 200, r.text


def test_offline_until_enabled(client):
    fake_discover.install()
    try:
        client.put("/api/settings", json={"discover_online": False})
        r = client.get("/api/discover/search")
        assert r.status_code == 409 and "offline" in r.json()["detail"].lower()
        meta = client.get("/api/discover/meta").json()
        assert meta["online"] is False
        assert {p["id"] for p in meta["providers"]} == {"chub", "risu"}
        assert "lorebooks" not in next(p for p in meta["providers"] if p["id"] == "risu")["tabs"]
    finally:
        providers.transport = None


def test_search_normalises_and_interleaves(disc):
    r = disc.get("/api/discover/search", params={"tab": "characters"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["errors"] == {}
    provs = [i["provider"] for i in d["items"][:4]]
    assert provs[:2] == ["chub", "risu"]  # interleaved
    first = d["items"][0]
    assert first["title"] == "Fantasy Tale 01" and first["creator"] == "tester"
    assert first["thumb"].startswith("https://avatars.charhub.io/")
    assert first["source_url"] == "https://chub.ai/characters/tester/fantasy-tale-01"
    assert "SFW" not in first["tags"] and "Fantasy" in first["tags"]
    assert first["favorite"] is False and first["imported_scenario_id"] is None
    risu = next(i for i in d["items"] if i["provider"] == "risu")
    assert risu["license"] == "CC BY-NC 4.0" and risu["creator"] == "risu_tester"
    assert risu["source_url"].startswith("https://realm.risuai.net/character/")


def test_tabs_genres_sort_and_paging(disc):
    adv = disc.get("/api/discover/search", params={"provider": "chub", "tab": "adventures"}).json()["items"]
    assert adv and all("Adventure" in i["tags"] for i in adv)
    horror = disc.get("/api/discover/search", params={"provider": "chub", "genre": "horror"}).json()["items"]
    assert horror and all("Horror" in i["tags"] for i in horror)
    newest = disc.get("/api/discover/search", params={"provider": "chub", "sort": "newest"}).json()["items"]
    assert newest[0]["created_at"] >= newest[-1]["created_at"]
    p1 = disc.get("/api/discover/search", params={"provider": "chub"}).json()
    p2 = disc.get("/api/discover/search", params={"provider": "chub", "page": 2}).json()
    assert p1["has_more"] is True and len(p1["items"]) == providers.PAGE_SIZE
    assert p2["has_more"] is False and len(p2["items"]) == 30 - providers.PAGE_SIZE
    assert not {i["key"] for i in p1["items"]} & {i["key"] for i in p2["items"]}
    q = disc.get("/api/discover/search", params={"provider": "chub", "q": "Tale 07"}).json()["items"]
    assert [i["title"] for i in q] == ["Sci-Fi Tale 07"]


def test_lorebook_tab_and_unsupported_provider(disc):
    d = disc.get("/api/discover/search", params={"tab": "lorebooks"}).json()
    assert d["items"] and all(i["kind"] == "lorebook" and i["provider"] == "chub" for i in d["items"])
    assert d["items"][0]["creator"] == "tester"
    risu = disc.get("/api/discover/search", params={"tab": "lorebooks", "provider": "risu"}).json()
    assert risu["items"] == [] and "risu" in risu["errors"]


def test_adult_listings_available_with_discover_opt_in(disc):
    _adult_on(disc)
    d = disc.get("/api/discover/search", params={"provider": "chub", "q": "velvet", "adult": True}).json()
    assert d["adult"] is True
    assert next(i for i in d["items"] if i["title"] == "Velvet Night")["rating"] == "nsfw"
    r = disc.get("/api/discover/item", params={"provider": "chub", "kind": "character", "key": "tester/velvet-night"})
    assert r.status_code == 200
    # Clients may request a narrower search, even when the preference is on.
    filtered = disc.get("/api/discover/search", params={"provider": "chub", "q": "velvet", "adult": False}).json()
    assert filtered["items"] == []


def test_detail_records_recent_and_favorites(disc):
    r = disc.get("/api/discover/item", params={"provider": "chub", "kind": "character", "key": "tester/fantasy-tale-01"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["greetings"][0].startswith("*Fantasy Tale 01 looks up") and len(d["greetings"]) == 2
    assert d["lore_count"] == 1 and d["lore"][0]["name"] == "Hearth"
    assert d["viewed"] is True
    recent = disc.get("/api/discover/saved", params={"list": "recent"}).json()["items"]
    assert recent[0]["key"] == "tester/fantasy-tale-01"
    assert disc.post("/api/discover/favorite", json={"item": d, "favorite": True}).json()["favorite"] is True
    favs = disc.get("/api/discover/saved", params={"list": "favorites"}).json()["items"]
    assert [f["key"] for f in favs] == ["tester/fantasy-tale-01"] and favs[0]["favorite"] is True
    s = disc.get("/api/discover/search", params={"provider": "chub"}).json()["items"]
    assert next(i for i in s if i["key"] == "tester/fantasy-tale-01")["favorite"] is True
    disc.post("/api/discover/favorite", json={"item": d, "favorite": False})
    assert disc.get("/api/discover/saved", params={"list": "favorites"}).json()["items"] == []
    assert disc.delete("/api/discover/recent").status_code == 200
    assert disc.get("/api/discover/saved", params={"list": "recent"}).json()["items"] == []


def test_import_and_play_roleplay(disc):
    item = disc.get("/api/discover/search", params={"provider": "chub"}).json()["items"][1]
    r = disc.post("/api/discover/import", json={"provider": "chub", "kind": "character", "key": item["key"], "item": item,
                                                "play": True, "greeting": 1})
    assert r.status_code == 200, r.text
    out = r.json()
    sc, adv = out["scenario"], out["adventure"]
    assert sc["mode"] == "roleplay" and sc["has_cover"] is True
    assert sc["source"]["provider"] == "chub" and sc["source"]["url"] == item["source_url"]
    assert sc["opening"].startswith("*Rain hammers")  # alternate greeting #1 was chosen
    assert sc["world_entries"][0]["name"] == "Hearth"
    story = disc.get(f"/api/adventures/{adv['id']}/story").json()
    assert story["path"][0]["content"].startswith("*Rain hammers the shutters.*")
    chars = disc.get(f"/api/adventures/{adv['id']}/characters").json()
    assert chars[0]["name"] == item["title"] and chars[0]["portrait_id"]
    # Already-imported indicator
    again = disc.get("/api/discover/search", params={"provider": "chub"}).json()["items"][1]
    assert again["imported_scenario_id"] == sc["id"]
    imported = disc.get("/api/discover/saved", params={"list": "imported"}).json()["items"]
    assert imported[0]["key"] == item["key"]
    # Deleting the scenario clears the indicator
    disc.delete(f"/api/scenarios/{sc['id']}")
    assert disc.get("/api/discover/search", params={"provider": "chub"}).json()["items"][1]["imported_scenario_id"] is None


def test_import_as_adventure_narrator(disc):
    r = disc.post("/api/discover/import", json={"provider": "chub", "kind": "character", "key": "tester/fantasy-tale-01",
                                                "as_mode": "adventure"})
    sc = r.json()["scenario"]
    assert sc["mode"] == "adventure" and sc["characters"] == []
    assert "Fantasy Tale 01 is the keeper" in sc["plot_essentials"] and "{{char}}" not in sc["plot_essentials"]
    assert "you arrive" in sc["plot_essentials"].lower()


def test_import_lorebook_as_world_and_into_adventure(disc):
    r = disc.post("/api/discover/import", json={"provider": "chub", "kind": "lorebook", "key": "lorebooks/tester/realm-of-ash-0",
                                                "play": True})
    assert r.status_code == 200, r.text
    sc = r.json()["scenario"]
    assert sc["mode"] == "world" and sc["world_entries"][0]["name"] == "Hearth"
    adv_id = disc.post("/api/adventures", json={"title": "Target", "mode": "adventure"}).json()["id"]
    body = {"provider": "chub", "kind": "lorebook", "key": "lorebooks/tester/realm-of-ash-1", "adventure_id": adv_id}
    r = disc.post("/api/discover/import", json=body)
    assert r.json()["added_entries"] == 1 and r.json()["scenario"] is None
    assert disc.post("/api/discover/import", json=body).json()["added_entries"] == 0  # no duplicates


def test_adult_import_sets_explicit_rating(disc):
    _adult_on(disc)
    item = next(i for i in disc.get("/api/discover/search", params={"provider": "chub", "q": "velvet", "adult": True}).json()["items"])
    adv = disc.post("/api/discover/import", json={"provider": "chub", "kind": "character", "key": item["key"],
                                                  "item": item, "play": True}).json()["adventure"]
    assert adv["content_rating"] == "explicit"
    disc.put("/api/settings", json={"discover_adult_listings": False})
    r = disc.post("/api/discover/import", json={"provider": "chub", "kind": "character", "key": item["key"], "item": item})
    assert r.status_code == 403


def test_risu_import_and_size_cap(disc):
    ok = disc.post("/api/discover/import", json={"provider": "risu", "kind": "character",
                                                 "key": fake_discover.RISU[0]["id"], "play": True})
    assert ok.status_code == 200, ok.text
    assert ok.json()["scenario"]["title"] == "Risu Wanderer"
    big = disc.post("/api/discover/import", json={"provider": "risu", "kind": "character", "key": fake_discover.RISU[1]["id"]})
    assert big.status_code == 413 and "300 MB" in big.json()["detail"]
    d = disc.get("/api/discover/item", params={"provider": "risu", "kind": "character", "key": fake_discover.RISU[1]["id"]}).json()
    assert d["size_bytes"] == 300 * 1024 * 1024


@pytest.mark.parametrize('mode', ['adventure', 'world'])
def test_discover_risu_reports_inert_modules_after_fetch(disc, mode):
    params = {'provider': 'risu', 'kind': 'character', 'key': fake_discover.RISU[0]['id']}
    listing = disc.get('/api/discover/item', params=params).raise_for_status().json()
    assert not listing.get('diagnostics')
    result = disc.post('/api/discover/import', json={**params, 'as_mode': mode}).raise_for_status().json()
    diagnostics = result['diagnostics']
    assert any(entry['status'] == 'unsupported' and 'Module definitions' in entry['message'] for entry in diagnostics)
    assert 'INERT_CLOCK_FIXTURE' not in json.dumps(diagnostics)
    scenario = disc.get(f"/api/scenarios/{result['scenario']['id']}").raise_for_status().json()
    assert scenario['characters'] == [] and 'INERT_CLOCK_FIXTURE' not in scenario['opening']
    assert scenario['source']['import_compatibility']['inert_sections']['extensions.risuai.modules'][0]['body'] == 'INERT_CLOCK_FIXTURE'


def test_direct_aid_scenario_import_keeps_compatibility_metadata(client):
    source = {'title': 'Lighthouse modules', 'prompt': 'A lighthouse keeps watch.',
              'state': {'modules': {'clock': 'INERT_CLOCK_FIXTURE'}, 'gameCodeOnInput': 'SCRIPT_SOURCE_FIXTURE'}}
    result = client.post('/api/discover/import-file', files={
        'file': ('lighthouse.json', json.dumps(source).encode(), 'application/json'),
    }).raise_for_status().json()
    scenario = result['scenarios'][0]
    assert scenario['opening'] == source['prompt']
    report = scenario['source']['import_compatibility']
    assert report['inert_sections']['state.modules'] == {'clock': 'INERT_CLOCK_FIXTURE'}
    assert any(issue['code'] == 'scripts' and issue['status'] == 'unsupported' for issue in report['diagnostics'])
    assert 'SCRIPT_SOURCE_FIXTURE' not in json.dumps(scenario)


def test_risu_import_honors_saved_60_mb_limit_and_checks_actual_bytes(disc):
    mib = 1024 * 1024
    stream_count = 0
    advertised = 58 * mib
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_STORED) as archive:
        archive.writestr('card.json', json.dumps({'name': 'Size boundary fixture', 'first_mes': 'Welcome to the quay.'}))
        # Stored ZIP member ensures actual bytes, not a small archive with a
        # misleading Content-Length or a large expanded-size claim.
        with archive.open('assets/unreferenced.bin', 'w') as asset:
            for _ in range(57):
                asset.write(bytes(mib))
            asset.write(bytes(mib - (len(buf.getbuffer()) - 57 * mib) - 300))
    assert 57.99 * mib < len(buf.getbuffer()) < 58 * mib

    class TestDownload(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal stream_count
            stream_count += 1
            view = buf.getbuffer()
            for offset in range(0, len(view), mib):
                yield bytes(view[offset:offset + mib])
            # Match the announced length and demonstrate the exact boundary.
            if advertised is not None and (extra := advertised - len(view)) > 0:
                yield bytes(extra)
            if advertised is None:
                yield bytes(3 * mib)  # total strictly over 60 MiB, no header

    def reply(request):
        assert request.url.host == 'realm.risuai.net'
        headers = {'content-type': 'application/charx'}
        if advertised is not None:
            headers['content-length'] = str(advertised)
        return httpx.Response(200, headers=headers, stream=TestDownload())

    providers.transport = httpx.MockTransport(reply)
    body = {'provider': 'risu', 'kind': 'character', 'key': fake_discover.RISU[0]['id']}
    try:
        disc.put('/api/settings', json={'discover_max_mb': 25}).raise_for_status()
        blocked = disc.post('/api/discover/import', json=body)
        assert blocked.status_code == 413 and '25 MB limit' in blocked.json()['detail']
        assert stream_count == 0
        saved = disc.put('/api/settings', json={'discover_max_mb': 60}).raise_for_status().json()
        assert saved['discover_max_mb'] == disc.get('/api/discover/meta').json()['max_mb'] == 60
        # The importer reads fresh settings in a new request and performs its
        # actual ZIP/card/scenario conversion after streaming 58 MiB.
        result = disc.post('/api/discover/import', json=body).raise_for_status().json()
        assert result['scenario']['title'] == 'Size boundary fixture' and stream_count == 1
        advertised = 60 * mib + 1
        blocked = disc.post('/api/discover/import', json=body)
        assert blocked.status_code == 413 and '60 MB limit' in blocked.json()['detail'] and stream_count == 1
        advertised = None
        blocked = disc.post('/api/discover/import', json=body)
        assert blocked.status_code == 413 and '60 MB limit' in blocked.json()['detail'] and stream_count == 2
    finally:
        disc.put('/api/settings', json={'discover_max_mb': 25}).raise_for_status()


def test_concurrent_first_preview_and_favorite_preserve_both(disc, monkeypatch):
    import asyncio
    from datetime import datetime
    from sqlalchemy.ext.asyncio import AsyncSession
    from app.db import SessionLocal
    from app.discover import _mark, _mark_id
    from app.models import DiscoverMark

    item = {'provider': 'risu', 'kind': 'character', 'key': 'concurrent-mark-fixture', 'title': 'Fixture'}
    original_get = AsyncSession.get
    viewed = datetime(2026, 1, 1)

    async def check():
        readers = 0
        ready = asyncio.Event()

        async def get(self, model, *args, **kwargs):
            nonlocal readers
            result = await original_get(self, model, *args, **kwargs)
            if model is DiscoverMark and result is None:
                # Make the check-then-insert race deterministic: both callers
                # see a missing row before either can commit an insert.
                readers += 1
                if readers == 2:
                    ready.set()
                await asyncio.wait_for(ready.wait(), timeout=3)
            return result

        monkeypatch.setattr(AsyncSession, 'get', get)

        async def update(**fields):
            async with SessionLocal() as session:
                await _mark(session, item, **fields)
                await session.commit()

        outcomes = await asyncio.gather(update(viewed_at=viewed), update(favorite=True), return_exceptions=True)
        assert outcomes == [None, None], outcomes
        async with SessionLocal() as session:
            mark = await original_get(session, DiscoverMark, _mark_id('risu', 'character', item['key']))
            assert mark is not None and mark.favorite and mark.viewed_at == viewed
            await session.delete(mark)
            await session.commit()

    disc.portal.call(check)


def test_bad_ids_and_provider_errors(disc):
    r = disc.get("/api/discover/item", params={"provider": "chub", "kind": "character", "key": "../../etc/passwd"})
    assert r.status_code == 502 and "invalid" in r.json()["detail"]
    assert disc.get("/api/discover/item", params={"provider": "risu", "kind": "character", "key": "nope"}).status_code == 502
    assert disc.get("/api/discover/item", params={"provider": "zzz", "kind": "character", "key": "a/b"}).status_code == 404
    missing = disc.get("/api/discover/item", params={"provider": "chub", "kind": "character", "key": "tester/does-not-exist"})
    assert missing.status_code == 502 and "not found" in missing.json()["detail"]

    def down(request):
        raise httpx.ConnectError("offline")
    providers.transport = httpx.MockTransport(down)
    providers.clear_cache()
    d = disc.get("/api/discover/search").json()
    assert d["items"] == [] and set(d["errors"]) == {"chub", "risu"} and "connect" in d["errors"]["chub"]


def test_thumb_proxy_allowlist_and_cache(disc):
    assert disc.get("/api/discover/thumb", params={"u": "http://avatars.charhub.io/a.webp"}).status_code == 400
    assert disc.get("/api/discover/thumb", params={"u": "https://127.0.0.1/a.png"}).status_code == 400
    assert disc.get("/api/discover/thumb", params={"u": "https://evil.example/a.png"}).status_code == 400
    assert disc.get("/api/discover/thumb", params={"u": "https://user@avatars.charhub.io/x"}).status_code == 400
    items = disc.get("/api/discover/search", params={"provider": "chub", "q": "Fantasy Tale 01"}).raise_for_status().json()["items"]
    u = items[0]["thumb_url"]
    r = disc.get(u)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    providers.transport = httpx.MockTransport(lambda req: httpx.Response(500))
    assert disc.get(u).status_code == 200  # served from the disk cache


def _charx(card: dict, icon: bytes, jpeg_prefix: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("card.json", json.dumps(card))
        z.writestr("assets/icon/image/main.png", icon)
        z.writestr("assets/other/image/1.png", b"x" * 10)
    data = buf.getvalue()
    if jpeg_prefix:  # RisuAI's "JPEG-CHARX": a JPEG cover with the zip appended
        data = bytes((0xFF, 0xD8, 0xFF, 0xE0)) + b"\0" * 100 + data
    return data


@pytest.mark.parametrize("jpeg", [False, True])
def test_charx_card(jpeg):
    card = {"spec": "chara_card_v3", "spec_version": "3.0", "data": {
        "name": "Kai", "first_mes": "Hi", "description": "d",
        "assets": [{"type": "icon", "uri": "embeded://assets/icon/image/main.png", "name": "main", "ext": "png"},
                   {"type": "x-risu-asset", "uri": "embeded://assets/other/image/1.png", "name": "1", "ext": "png"}]}}
    parsed = cards.parse_card(_charx(card, cards.placeholder_png("Kai")))
    assert parsed.character["name"] == "Kai" and parsed.spec == "v3+charx"
    assert parsed.image_png and parsed.image_png.startswith(cards.PNG_SIG)
    assert parsed.character["card_extra"]["assets_dropped"] == 2


def test_import_file_charx_and_world_info(client):
    card = {"spec": "chara_card_v3", "data": {"name": "Kai", "first_mes": "Hello {{user}}", "description": "d", "assets": []}}
    r = client.post("/api/discover/import-file", files={"file": ("kai.charx", _charx(card, b"notimg"), "application/zip")})
    assert r.status_code == 200, r.text
    assert r.json()["detected"] == "card-v3+charx" and r.json()["scenarios"][0]["title"] == "Kai"
    wi = {"name": "Ashlands", "entries": {"0": {"key": ["ash", "cinder"], "content": "Ash falls like snow.", "comment": "Ash",
                                                "constant": True}, "1": {"key": ["x"], "content": "", "comment": "empty"}}}
    r = client.post("/api/discover/import-file", files={"file": ("ashlands.json", json.dumps(wi).encode(), "application/json")})
    sc = r.json()["scenarios"][0]
    assert r.json()["detected"] == "lorebook" and sc["title"] == "Ashlands" and sc["mode"] == "world"
    assert sc["world_entries"] == [{"name": "Ash", "kind": "lore", "content": "Ash falls like snow.",
                                    "keywords": "ash, cinder", "always_on": True}]
    bad = client.post("/api/discover/import-file", files={"file": ("x.json", b'{"hello": 1}', "application/json")})
    assert bad.status_code == 400 and "recognise" in bad.json()["detail"]


AID_ADVENTURE = {
    "title": "The Crypt", "description": "A dark crypt.", "memory": "You are Kara, a thief.",
    "authorsNote": "Tense, gothic.", "state": {"instructions": {"custom": "You are a gothic narrator."}},
    "storyCards": [{"keys": "crypt,tomb", "value": "The crypt is older than the city.", "type": "location", "title": "Crypt"},
                   {"keys": ["Vex"], "value": "Vex is a ghoul.", "type": "character", "title": "Vex"}],
    "actions": [
        {"text": "You stand before the crypt.", "type": "start", "createdAt": {"$date": "2024-01-01T00:00:00Z"}},
        {"text": "\n> You open the door.\n", "type": "do"},
        {"text": " The door groans open.", "type": "continue"},
        {"text": "\n> You say \"Hello?\"\n", "type": "say"},
        {"text": "ignored", "type": "do", "undoneAt": "2024-01-02"},
        {"text": " Something answers.", "type": "continue"},
        {"text": "A bat flies past.", "type": "story"},
    ],
}


def test_import_ai_dungeon_adventure(client):
    r = client.post("/api/discover/import-file", files={"file": ("crypt.json", json.dumps(AID_ADVENTURE).encode(), "application/json")})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["detected"] == "aidungeon" and len(out["adventures"]) == 1
    adv = out["adventures"][0]
    assert adv["title"] == "The Crypt" and adv["plot_essentials"] == "You are Kara, a thief."
    assert adv["authors_note"] == "Tense, gothic." and adv["system_prompt"] == "You are a gothic narrator."
    path = client.get(f"/api/adventures/{adv['id']}/story").json()["path"]
    assert [(m["role"], m["action_type"], m["content"]) for m in path] == [
        ("ai", "opening", "You stand before the crypt."),
        ("user", "do", "You open the door."),
        ("ai", "continue", "The door groans open."),
        ("user", "say", "Hello?"),
        ("ai", "continue", "Something answers."),
        ("user", "story", "A bat flies past."),
    ]
    world = client.get(f"/api/adventures/{adv['id']}/world").json()
    assert {(w["name"], w["kind"], w["keywords"]) for w in world} == {("Crypt", "location", "crypt, tomb")}
    chars = client.get(f"/api/adventures/{adv['id']}/characters").json()
    assert [(c["name"], c["description"]) for c in chars] == [("Vex", "Vex is a ghoul.")]  # v1.1.2: a Character, not World


def test_import_ai_dungeon_scenario_cards_and_zip(client):
    scen = {"title": "Neon Rain", "prompt": "You are ${Your name?}, a detective. ${What is your partner called?} waits.",
            "memory": "Cyberpunk city.", "storyCards": [{"keys": ["Neon"], "value": "The city never sleeps.", "title": "City"}]}
    r = client.post("/api/discover/import-file", files={"file": ("neon.json", json.dumps(scen).encode(), "application/json")})
    sc = r.json()["scenarios"][0]
    assert sc["mode"] == "adventure" and sc["opening"].startswith("You are {{user}}, a detective. [What is your partner called?]")
    assert sc["plot_essentials"] == "Cyberpunk city." and sc["world_entries"][0]["name"] == "City"
    cards_only = [{"keys": "dragon", "value": "Dragons sleep on gold.", "type": "race", "title": "Dragons"}]
    r = client.post("/api/discover/import-file", files={"file": ("cards.json", json.dumps(cards_only).encode(), "application/json")})
    assert r.json()["scenarios"][0]["title"] == "cards" and r.json()["scenarios"][0]["world_entries"][0]["name"] == "Dragons"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:  # an AIDungeon_Exporter output folder, zipped
        z.writestr("Adventures/2024/The_Crypt/The_Crypt.json", json.dumps(AID_ADVENTURE))
        z.writestr("Adventures/2024/The_Crypt/readme.txt", "x")
        z.writestr("all_adventures.json", json.dumps([AID_ADVENTURE, {**AID_ADVENTURE, "title": "Second"}]))
    r = client.post("/api/discover/import-file", files={"file": ("export.zip", buf.getvalue(), "application/zip")})
    assert r.status_code == 200, r.text
    titles = sorted(a["title"] for a in r.json()["adventures"])
    assert len(titles) == 3 and titles[0] == "Second" and all(t.startswith("The Crypt") for t in titles[1:])


@pytest.mark.skipif("not config.getoption('--live')", reason="live network test; run with --live")
def test_live_chub_and_risu(client):
    """Hits the real sites (anonymous, read-only). Run manually: pytest --live -k live"""
    providers.transport = None
    providers.clear_cache()
    client.put("/api/settings", json={"discover_online": True, "adult_mode": False})
    try:
        d = client.get("/api/discover/search", params={"tab": "characters"}).json()
        assert d["errors"] == {}, d["errors"]
        assert {i["provider"] for i in d["items"]} == {"chub", "risu"}
        assert all(i["rating"] != "nsfw" for i in d["items"])
        item = next(i for i in d["items"] if i["provider"] == "chub")
        det = client.get("/api/discover/item", params={"provider": "chub", "kind": "character", "key": item["key"]})
        assert det.status_code == 200, det.text
        r = client.post("/api/discover/import", json={"provider": "chub", "kind": "character", "key": item["key"],
                                                      "item": item})
        assert r.status_code == 200, r.text
        lb = client.get("/api/discover/search", params={"tab": "lorebooks", "provider": "chub"}).json()
        assert lb["items"]
    finally:
        client.put("/api/settings", json={"discover_online": False})
