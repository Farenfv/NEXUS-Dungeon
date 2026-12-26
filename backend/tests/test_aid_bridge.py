"""AI Dungeon browser bridge: job protocol, search/preview normalisation,
option trees, conversion, Import & Play, script capture, adult gating."""

import threading
import time

import pytest

from app import aid_bridge, fake_discover

EXT = {"origin": "chrome-extension://abcdefghijklmnop"}
B = "/api/aidungeon/bridge"


async def _forget_marks():
    """The test database is shared by the whole run: leave no AI Dungeon favorites/recents behind."""
    from sqlalchemy import delete

    from app.db import SessionLocal
    from app.models import DiscoverMark

    async with SessionLocal() as s:
        await s.execute(delete(DiscoverMark).where(DiscoverMark.provider == "aidungeon"))
        await s.commit()


@pytest.fixture()
def bridge(client):
    fake_discover.install()
    client.put('/api/settings', json={'discover_adult_listings': False}).raise_for_status()
    yield client
    client.put('/api/settings', json={'discover_adult_listings': False}).raise_for_status()
    aid_bridge.set_fake_runner(None)
    client.portal.call(_forget_marks)


def test_status_and_search_normalised(bridge):
    st = bridge.get(f"{B}/status").json()
    assert st["connected"] is True and st["ratings"] == ["Everyone", "Teen"] and "trending" in st["sorts"]
    r = bridge.get(f"{B}/search").json()
    assert [i["key"] for i in r["items"]] == ["basic001", "quick001", "cards001"] and r["has_more"] is True
    it = r["items"][0]
    assert it["provider"] == "aidungeon" and it["kind"] == "scenario" and it["title"] == "The Lantern Road"
    assert it["creator"] == "QuillSmith" and it["rating"] == "sfw" and it["stats"]["plays"] == 1200
    assert it["source_url"] == "https://play.aidungeon.com/scenario/basic001"
    assert it["thumb"].startswith("https://images.aidungeon.com/") and it["imported_scenario_id"] is None
    page2 = bridge.get(f"{B}/search", params={"offset": r["next_offset"]}).json()
    assert [i["key"] for i in page2["items"]] == ["script001"] and page2["has_more"] is False


def test_search_filters(bridge):
    assert [i["key"] for i in bridge.get(f"{B}/search", params={"q": "harbor"}).json()["items"]] == ["cards001"]
    assert [i["key"] for i in bridge.get(f"{B}/search", params={"tag": "dice"}).json()["items"]] == ["script001"]
    assert [i["key"] for i in bridge.get(f"{B}/search", params={"scripts": True}).json()["items"]] == ["script001"]
    assert bridge.get(f"{B}/search", params={"sort": "popular"}).json()["items"][0]["key"] == "quick001"


def test_adult_scenario_available_with_discover_opt_in(bridge):
    bridge.put('/api/settings', json={'discover_adult_listings': True}).raise_for_status()
    keys = [i["key"] for i in bridge.get(f"{B}/search", params={"rating": "Mature"}).json()["items"]]
    assert keys == ["adult001"]
    assert bridge.get(f"{B}/scenario/adult001").status_code == 200
    assert bridge.post(f"{B}/import", json={"short_id": "adult001", "play": False}).status_code == 200
    rows = bridge.get(f"{B}/search", params={"rating": "Mature"}).json()["items"]
    assert [i["key"] for i in rows] == ["adult001"] and rows[0]["rating"] == "nsfw"


def test_preview_story_cards_and_placeholders(bridge):
    p = bridge.get(f"{B}/scenario/cards001").json()
    d = p["draft"]
    assert p["type"] == "simple" and p["needs_option"] is False and p["options"] == []
    assert d["title"] == "Harbor of Glass" and d["creator"] == "QuillSmith" and d["instructions"] == "Narrate in present tense."
    assert d["placeholders"] == ["What is your trade?", "character.name"]
    cards = {c["title"]: c for c in d["story_cards"]}
    assert set(cards) == {"Mira", "Glass Harbor", "Sailor", "The Wardens"}  # own + inherited
    assert cards["Sailor"]["include"] is False and cards["Mira"]["include"] is True  # keyless creator card is skipped
    assert bridge.get(f"{B}/scenario/nope0001").status_code == 404
    assert bridge.get(f"{B}/scenario/bad id!").status_code in (400, 404)
    assert bridge.post("/api/discover/favorite", json={"item": p["item"], "favorite": True}).status_code == 200
    favs = bridge.get("/api/discover/saved", params={"list": "favorites"}).json()["items"]
    assert [(i["provider"], i["key"]) for i in favs] == [("aidungeon", "cards001")]
    recent = bridge.get("/api/discover/saved", params={"list": "recent"}).json()["items"]
    assert any(i["provider"] == "aidungeon" and i["key"] == "cards001" for i in recent)


def test_import_and_play_basic(bridge, fake):
    r = bridge.post(f"{B}/import", json={"short_id": "basic001", "model": "fake-model"})
    assert r.status_code == 200, r.text
    out = r.json()
    sc, adv = out["scenario"], out["adventure"]
    assert sc["title"] == "The Lantern Road" and sc["source"]["provider"] == "aidungeon"
    assert sc["source"]["authorization"] == "personal" and sc["source"]["via"] == "companion" and sc["source"]["creator"] == "QuillSmith"
    assert sc["source"]["url"] == "https://play.aidungeon.com/scenario/basic001" and sc["source"]["has_script_source"] is False
    assert adv["model_name"] == "fake-model" and "Wardens" in adv["plot_essentials"]
    story = bridge.get(f"/api/adventures/{adv['id']}/story").json()
    assert story["path"][0]["content"].startswith("You walk the Lantern Road")
    r = bridge.post(f"/api/adventures/{adv['id']}/actions", json={"action_type": "do", "content": "look at the cart"})
    assert r.status_code == 200 and "narrator" in r.text
    assert "Lantern Road" in str(fake.calls[-1])  # the imported opening reached the model
    listed = bridge.get(f"{B}/search").json()["items"][0]
    assert listed["key"] == "basic001" and listed["imported_scenario_id"] == sc["id"]


def test_multiple_choice_tree_and_leaf_import(bridge):
    p = bridge.get(f"{B}/scenario/quick001").json()
    assert p["needs_option"] is True
    tree = {o["short_id"]: o for o in p["options"]}
    assert set(tree) == {"quickFan1", "quickKnt1", "quickWiz1"}  # root and deleted options are left out
    assert tree["quickFan1"]["parent"] is None and tree["quickKnt1"]["parent"] == "quickFan1"
    assert bridge.post(f"{B}/import", json={"short_id": "quick001"}).status_code == 400  # no option chosen
    assert bridge.post(f"{B}/import", json={"short_id": "quick001", "option": "quickFan1"}).status_code == 400  # not a leaf
    assert bridge.post(f"{B}/import", json={"short_id": "quick001", "option": "basic001"}).status_code == 400  # foreign id
    leaf = bridge.get(f"{B}/scenario/quick001", params={"option": "quickKnt1"}).json()["draft"]
    assert leaf["title"] == "Pick Your Path — fantasy › knight" and leaf["placeholders"] == ["character.name"]
    out = bridge.post(f"{B}/import", json={"short_id": "quick001", "option": "quickKnt1",
                                           "values": {"character.name": "Ser Brannoch"}}).json()
    assert out["scenario"]["title"] == "Pick Your Path — fantasy › knight" and out["scenario"]["source"]["creator"] == "aidungeon"
    story = bridge.get(f"/api/adventures/{out['adventure']['id']}/story").json()
    assert story["path"][0]["content"].startswith("You are Ser Brannoch, a knight of Larion")
    assert "Larion is at war" in out["adventure"]["plot_essentials"]


def test_import_story_cards_variables_and_edited_draft(bridge):
    d = bridge.get(f"{B}/scenario/cards001").json()["draft"]
    d["title"] = "My Harbor"
    d["creator"] = "someone else"  # provenance can't be rewritten by the client
    out = bridge.post(f"{B}/import", json={"short_id": "cards001", "draft": d,
                                           "values": {"What is your trade?": "Glassblowing", "character.name": "Odalys"}}).json()
    assert out["scenario"]["title"] == "My Harbor" and out["scenario"]["source"]["creator"] == "QuillSmith"
    adv = out["adventure"]
    assert "Odalys arrived by ship" in adv["plot_essentials"]
    assert "Narrate in present tense." in adv["system_prompt"]
    story = bridge.get(f"/api/adventures/{adv['id']}/story").json()
    assert "Glassblowing is your trade" in story["path"][0]["content"]
    world = {w["name"]: w for w in bridge.get(f"/api/adventures/{adv['id']}/world").json()}
    assert set(world) == {"Glass Harbor", "The Wardens"}  # v1.1.2: character cards become Characters
    assert world["Glass Harbor"]["kind"] == "location" and world["The Wardens"]["kind"] == "faction"
    chars = {c["name"]: c for c in bridge.get(f"/api/adventures/{adv['id']}/characters").json()}
    assert "harbormaster" in chars["Mira"]["card_extra"]["extensions"]["nexus"]["triggers"]


def test_scripts_are_reported_and_kept_but_not_run(bridge):
    d = bridge.get(f"{B}/scenario/script001").json()["draft"]
    names = {s["name"] for s in d["scripts"]}
    assert names == {"gameCodeOnInput", "gameCodeSharedLibrary"}  # empty hooks are not listed
    assert any(i["code"] == "scripts" for i in d["issues"])
    assert bridge.get(f"{B}/scenario/basic001").json()["draft"]["scripts"] == []
    out = bridge.post(f"{B}/import", json={"short_id": "script001", "play": False}).json()
    assert out["adventure"] is None and out["scenario"]["source"]["has_script_source"] is True
    assert {s["name"] for s in out["scenario"]["source"]["scripts_ignored"]} == names
    saved = aid_bridge.SCRIPT_DIR / f"{out['scenario']['id']}.json"
    assert saved.is_file() and "function roll" in saved.read_text(encoding="utf-8")


def test_boilerplate_hooks_are_not_scripts():
    tmpl = "const modifier = (text) => { return { text } }\nmodifier(text)"
    sc = {"scriptsEnabled": True, "state": {"scripts": {"onInput": tmpl, "onOutput": tmpl, "onModelContext": tmpl, "sharedLibrary": ""}}}
    assert aid_bridge._real_scripts(sc) == {}
    sc["state"]["scripts"]["sharedLibrary"] = "x" * 5000
    assert set(aid_bridge._real_scripts(sc)) == set(aid_bridge.SCRIPT_FIELDS)
    sc["scriptsEnabled"] = False
    assert aid_bridge._real_scripts(sc) == {}


# ---- the real companion protocol (no fake runner): long-poll, result, push, origin check


@pytest.fixture()
def real(client):
    aid_bridge.set_fake_runner(None)
    yield client
    aid_bridge.reset()
    client.portal.call(_forget_marks)


def test_companion_routes_refuse_web_pages(real):
    for path, body in (("/poll", {"wait": 0}), ("/result", {"id": "x", "ok": True}), ("/push", {"scenario": {}})):
        assert real.post(B + path, json=body).status_code == 403
        assert real.post(B + path, json=body, headers={"origin": "https://evil.example"}).status_code == 403
    assert real.get(f"{B}/status").json()["connected"] is False
    r = real.get(f"{B}/search")
    assert r.status_code == 409 and "companion" in r.json()["detail"]


def test_job_round_trip_through_poll_and_result(real):
    assert real.post(f"{B}/poll", json={"version": 1, "page": "/discover", "wait": 0}, headers=EXT).json() == {"jobs": []}
    st = real.get(f"{B}/status").json()
    assert st["connected"] is True and st["page"] == "/discover" and st["companion_version"] == 1
    seen = {}

    def companion():
        for _ in range(8):
            jobs = real.post(f"{B}/poll", json={"version": 1, "wait": 1}, headers=EXT).json()["jobs"]
            for j in jobs:
                seen.update(j)
                data = {"items": [{k: v for k, v in fake_discover.AID["basic001"].items() if k != "state"}], "hasMore": False}
                real.post(f"{B}/result", json={"id": j["id"], "ok": True, "data": data}, headers=EXT)
                return
            time.sleep(0.05)

    t = threading.Thread(target=companion, daemon=True)  # never keeps the test run alive
    t.start()
    r = real.get(f"{B}/search", params={"q": "lantern", "sort": "newest"})
    t.join(10)
    assert r.status_code == 200, r.text
    assert [i["key"] for i in r.json()["items"]] == ["basic001"]
    assert seen["kind"] == "search" and seen["vars"]["searchTerm"] == "lantern" and seen["vars"]["sortOrder"] == "new"
    assert seen["vars"]["safe"] is True and seen["vars"]["contentRatingFilters"] == ["Everyone", "Teen"]


def test_companion_error_is_reported(real):
    real.post(f"{B}/poll", json={"wait": 0}, headers=EXT)

    def companion():
        for _ in range(8):
            for j in real.post(f"{B}/poll", json={"wait": 1}, headers=EXT).json()["jobs"]:
                real.post(f"{B}/result", json={"id": j["id"], "ok": False, "error": "session needs a refresh"}, headers=EXT)
                return
            time.sleep(0.05)

    t = threading.Thread(target=companion, daemon=True)  # never keeps the test run alive
    t.start()
    r = real.get(f"{B}/scenario/basic001")
    t.join(10)
    assert r.status_code == 502 and "session needs a refresh" in r.json()["detail"]


def test_send_to_nexus_push_lands_in_inbox_and_imports(real):
    real.post(f"{B}/poll", json={"wait": 0}, headers=EXT)
    assert real.post(f"{B}/push", json={"scenario": {"shortId": "x"}}, headers=EXT).status_code == 400
    r = real.post(f"{B}/push", json={"scenario": fake_discover.AID["cards001"]}, headers=EXT)
    assert r.status_code == 200 and r.json()["title"] == "Harbor of Glass"
    inbox = real.get(f"{B}/status").json()["inbox"]
    assert [i["key"] for i in inbox] == ["cards001"]
    # pushed data is used as-is: preview and import need no further companion round trip
    assert real.get(f"{B}/scenario/cards001").json()["draft"]["title"] == "Harbor of Glass"
    out = real.post(f"{B}/import", json={"short_id": "cards001", "play": False})
    assert out.status_code == 200, out.text
    assert real.get(f"{B}/status").json()["inbox"] == []
