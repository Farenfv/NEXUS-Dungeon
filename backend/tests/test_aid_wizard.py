"""AI Dungeon Scenario Import Wizard: parsing (story cards, scenario JSON,
exporter folders, Download-Adventure text zips, creator packages), script /
mechanics detection, merging, placeholders, save + Import & Play, links."""

import base64
import io
import json
import zipfile

import pytest

from app import cards, providers

# The official example from help.aidungeon.com/story-cards-import-and-export
OFFICIAL_CARDS = [
    {"keys": "Fairy, Larry", "value": "You are Larry, a fairy living in the kingdom of Larion.", "type": "character",
     "title": "Fairy", "description": "Notes about Larry.", "useForCharacterCreation": False},
    {"keys": "Zombie", "value": "Zombies are people brought back by Necromancy. They smell quite bad.", "type": "class",
     "title": "Zombies", "description": "", "useForCharacterCreation": False},
]

SCENARIO = {
    "title": "The Sunken Crown", "description": "A drowned kingdom.", "shortId": "AbC123",
    "prompt": "You are ${character.name}, a diver from ${Where are you from?}. The water is black.",
    "memory": "The crown is cursed. ${character.name} owes the guild money.",
    "authorsNote": "Eerie, slow dread.", "instructions": {"custom": "Narrate in present tense."},
    "tags": ["fantasy", "horror"], "contentRating": "Teen", "thirdPerson": False,
    "storyCards": [{"keys": "crown", "value": "The crown whispers to ${character.name}.", "type": "item", "title": "Crown",
                    "useForCharacterCreation": True}],
    "gameCodeOnInput": "const modifier = (text) => { if (Math.random() < 0.5) addStoryCard('x'); return { text } }",
    "gameCodeSharedLibrary": "state.hp = 10",
    "gameState": {"x": 1},
    "user": {"username": "WanderingQuill"},
}

MULTI = {"title": "Pick a Path", "prompt": "Choose: 1. Knight 2. Thief", "memory": "Medieval kingdom.",
         "options": [{"title": "Knight", "prompt": "You are a knight, sworn to the crown."},
                     {"title": "Thief", "prompt": "You are a thief in the slums."}]}


def _parse(client, name, data, base=None):
    files = {"file": (name, data if isinstance(data, bytes) else data.encode(), "application/octet-stream")}
    r = client.post("/api/aidungeon/parse", files=files, data={"base": json.dumps(base) if base else ""})
    return r


def _zip(entries: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in entries.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_official_story_card_export(client):
    r = _parse(client, "cards.json", json.dumps(OFFICIAL_CARDS))
    assert r.status_code == 200, r.text
    d = r.json()
    assert [(c["title"], c["type"], c["keys"]) for c in d["story_cards"]] == [("Fairy", "character", "Fairy, Larry"),
                                                                             ("Zombies", "class", "Zombie")]
    assert d["story_cards"][0]["description"] == "Notes about Larry." and d["story_cards"][0]["include"] is True


def test_scenario_json_scripts_placeholders_and_limits(client):
    d = _parse(client, "crown.scenario.json", json.dumps(SCENARIO)).json()
    assert d["title"] == "The Sunken Crown" and d["opening"].startswith("You are ${character.name}")
    assert d["plot_essentials"].startswith("The crown is cursed") and d["authors_note"] == "Eerie, slow dread."
    assert d["instructions"] == "Narrate in present tense." and d["tags"] == "fantasy, horror"
    assert d["creator"] == "WanderingQuill" and d["source_url"] == "https://play.aidungeon.com/scenario/AbC123"
    assert d["placeholders"] == ["character.name", "Where are you from?"]
    names = {s["name"]: s for s in d["scripts"]}
    assert set(names) == {"gameCodeOnInput", "gameCodeSharedLibrary"}
    assert "random rolls / dice" in names["gameCodeOnInput"]["features"]
    assert "creates or edits story cards" in names["gameCodeOnInput"]["features"]
    assert "tracks custom stats/state" in names["gameCodeSharedLibrary"]["features"]
    codes = {i["code"]: i for i in d["issues"]}
    assert codes["scripts"]["severity"] == "warning" and "never runs" in codes["scripts"]["message"]
    assert {"character_creator", "placeholders", "ignored"} <= set(codes)
    assert "gameState" in codes["ignored"]["message"]
    assert "code" not in json.dumps(d["scripts"])  # script source is not echoed back or stored


def test_merge_keeps_edits_and_dedupes_cards(client):
    d = _parse(client, "crown.json", json.dumps(SCENARIO)).json()
    d["title"] = "My edited title"
    d2 = _parse(client, "cards.json", json.dumps(OFFICIAL_CARDS + SCENARIO["storyCards"]), base=d).json()
    assert d2["title"] == "My edited title"
    assert [c["title"] for c in d2["story_cards"]] == ["Crown", "Fairy", "Zombies"]  # duplicate Crown dropped
    assert d2["files"] == ["crown.json", "cards.json"]


def test_exporter_folder_zip_text_only(client):
    raw = "You stand at the gate.\n\n> You knock.\nA slot opens.\n[SAY] Hello?\nNo answer.\n[STORY] Rain falls.\n"
    z = _zip({
        "The_Gate/Main_Story/Raw.txt": raw,
        "The_Gate/Main_Story/Readable.txt": "ignored",
        "The_Gate/Context/Memory.txt": "You are Kara.",
        "The_Gate/Context/Authors_Note.txt": "Gothic.",
        "The_Gate/Context/Instructions.txt": "Be terse.",
        "The_Gate/Story_Cards/1_Gate.txt": "Title: Gate\nType: location\nTriggers: gate, door\n\nAn iron gate.",
        "The_Gate/Thumbnail/Cover.png": cards.placeholder_png("x", 40, 60),
        "The_Gate/Info/Statistics.txt": "Actions: 3",
    })
    d = _parse(client, "export.zip", z).json()
    assert d["plot_essentials"] == "You are Kara." and d["authors_note"] == "Gothic." and d["instructions"] == "Be terse."
    assert d["story_cards"][0] == {**d["story_cards"][0], "title": "Gate", "type": "location", "keys": "gate, door",
                                   "value": "An iron gate."}
    assert [(t["role"], t["action_type"], t["content"]) for t in d["history"]] == [
        ("ai", "opening", "You stand at the gate."), ("user", "do", "You knock."), ("ai", "continue", "A slot opens."),
        ("user", "say", "Hello?"), ("ai", "continue", "No answer."), ("user", "story", "Rain falls.")]
    assert d["opening"] == "You stand at the gate." and d["cover_b64"]


def test_download_adventure_style_zip_and_metadata_preference(client):
    d = _parse(client, "my-adventure.zip", _zip({"My Adventure.txt": "The tavern is loud.\n> You order ale.\nThe keeper nods."})).json()
    assert len(d["history"]) == 3 and d["history"][1] == {"role": "user", "action_type": "do", "content": "You order ale."}
    adv = {"title": "From JSON", "memory": "M", "actions": [{"text": "JSON opening.", "type": "start"}]}
    d = _parse(client, "e.zip", _zip({"X/Main_Story/Raw.txt": "Text opening.", "X/Info/metadata.json": json.dumps(adv)})).json()
    assert d["title"] == "From JSON" and d["history"][0]["content"] == "JSON opening."  # JSON beats loose text


def test_creator_package(client):
    manifest = {"format": "nexus-aid-package", "version": 1, "title": "The Sunken Crown", "creator": "WanderingQuill",
                "source_url": "https://play.aidungeon.com/scenario/AbC123/the-sunken-crown", "license": "CC BY-NC 4.0",
                "external_use": True, "permission_note": "Free to play anywhere; credit me."}
    z = _zip({"manifest.json": json.dumps(manifest), "scenario.json": json.dumps({**SCENARIO, "user": None}),
              "story_cards.json": json.dumps(OFFICIAL_CARDS), "scripts/dice.js": "Math.random()",
              "cover.webp": base64.b64decode("UklGRhYAAABXRUJQVlA4TAoAAAAvAAAAAEX/I/of")})
    d = _parse(client, "crown-package.zip", z).json()
    assert (d["creator"], d["license"], d["external_use"]) == ("WanderingQuill", "CC BY-NC 4.0", True)
    assert d["source_url"].endswith("/the-sunken-crown") and d["permission_note"].startswith("Free to play")
    assert len(d["story_cards"]) == 3 and "scripts/dice.js" in {s["name"] for s in d["scripts"]}
    assert d["cover_b64"]


def test_bad_inputs(client):
    assert _parse(client, "x.json", '{"hello": 1}').status_code == 400
    assert _parse(client, "x.json", "{nope").status_code == 400
    assert _parse(client, "x.bin", bytes([0xff, 0xfe, 0x00, 0x81])).status_code == 400
    assert _parse(client, "empty.zip", _zip({"readme.txt": "hi"})).status_code == 400


def _save(client, draft, **kw):
    return client.post("/api/aidungeon/save", json={"draft": draft, **kw})


def test_save_needs_authorization_and_option(client):
    d = _parse(client, "crown.json", json.dumps(SCENARIO)).json()
    assert _save(client, d).status_code == 422  # authorization is required
    m = _parse(client, "multi.json", json.dumps(MULTI)).json()
    r = _save(client, m, authorization="own")
    assert r.status_code == 400 and "option" in r.json()["detail"]
    sc = _save(client, m, authorization="own", option_index=1).json()["scenario"]
    assert sc["title"] == "Pick a Path — Thief" and sc["opening"] == "You are a thief in the slums."
    assert sc["plot_essentials"] == "Medieval kingdom."
    assert _save(client, {**d, "source_url": "javascript:alert(1)"}, authorization="own").status_code == 400


def test_import_and_play_fills_placeholders_and_protects_existing(client):
    existing = client.post("/api/adventures", json={"title": "Precious", "mode": "adventure", "opening": "Do not touch."}).json()
    before = client.get(f"/api/adventures/{existing['id']}/story").json()
    d = _parse(client, "crown.json", json.dumps(SCENARIO)).json()
    r = _save(client, d, authorization="creator", play=True, model="orion:latest",
              values={"character.name": "Mira", "Where are you from?": "Port Vell"})
    assert r.status_code == 200, r.text
    sc, adv = r.json()["scenario"], r.json()["adventure"]
    assert sc["source"]["provider"] == "aidungeon" and sc["source"]["authorization"] == "creator"
    assert sc["source"]["creator"] == "WanderingQuill" and sc["source"]["url"] == "https://play.aidungeon.com/scenario/AbC123"
    assert {s["name"] for s in sc["source"]["scripts_ignored"]} == {"gameCodeOnInput", "gameCodeSharedLibrary"}
    assert "${character.name}" in sc["opening"]  # the saved scenario stays reusable
    assert "Narrate in present tense." in sc["system_prompt"] and "Scenario instructions from the creator" in sc["system_prompt"]
    assert adv["model_name"] == "orion:latest" and adv["content_rating"] == "mature"
    assert adv["plot_essentials"] == "The crown is cursed. Mira owes the guild money."
    story = client.get(f"/api/adventures/{adv['id']}/story").json()
    assert story["path"][0]["content"] == "You are Mira, a diver from Port Vell. The water is black."
    world = client.get(f"/api/adventures/{adv['id']}/world").json()
    assert world[0]["content"] == "The crown whispers to Mira."
    # Replaying the saved scenario asks again; unanswered name -> player/"you", other questions stay visible.
    again = client.post(f"/api/scenarios/{sc['id']}/start", json={}).json()
    first = client.get(f"/api/adventures/{again['id']}/story").json()["path"][0]["content"]
    assert first == "You are you, a diver from [Where are you from?]. The water is black." or first.startswith("You are you")
    # The existing story is untouched.
    assert client.get(f"/api/adventures/{existing['id']}/story").json() == before


def test_numbered_adventure_and_cards_large_draft_in_either_order(client):
    parts = {f"folder/part-{n}.md": f"# Title\nPage {n}\n> I wait\n" + "Rain falls. " * 9200
             for n in (10, 1, 4, 2, 5, 3, 7, 6, 9, 8)}
    parts["folder/Readable.txt"] = "Duplicate rendering."
    archive = _zip(parts)
    cards = json.dumps(OFFICIAL_CARDS)
    d = _parse(client, "adventure.zip", archive).json()
    assert len(json.dumps(d)) > 1024 * 1024
    r = client.post("/api/aidungeon/parse", files={
        "file": ("cards.json", cards), "draft_file": ("draft.json", json.dumps(d), "application/json")})
    assert r.status_code == 200
    combined = r.json()
    other = _parse(client, "adventure.zip", archive, _parse(client, "cards.json", cards).json()).json()
    assert combined["history"] == other["history"]
    assert len(combined["story_cards"]) == len(other["story_cards"]) == 2
    out = _save(client, combined, authorization="own", play=True).json()
    story = client.get(f"/api/adventures/{out['adventure']['id']}/story").json()
    path = story["path"]
    assert len(path) == 30 and path[-1]["id"] == story["head_id"]
    assert [m["content"] for m in path[::3]] == [f"Page {n}" for n in range(1, 11)]
    assert [m["action_type"] for m in path[::3]] == ["opening"] + ["continue"] * 9
    assert all(m["content"] == t["content"] for m, t in zip(path, d["history"]))


def test_continue_exported_adventure_with_history(client):
    adv = {"title": "The Vault", "memory": "You are Kara.", "storyCards": OFFICIAL_CARDS[:1],
           "actions": [{"text": "You stand before the crypt.", "type": "start"}, {"text": "\n> You open the door.\n", "type": "do"},
                       {"text": " The door groans.", "type": "continue"}]}
    d = _parse(client, "crypt.json", json.dumps(adv)).json()
    out = _save(client, d, authorization="own", play=True, instructions_mode="replace").json()
    path = client.get(f"/api/adventures/{out['adventure']['id']}/story").json()["path"]
    assert [m["content"] for m in path] == ["You stand before the crypt.", "You open the door.", "The door groans."]
    fresh = _save(client, d, authorization="own", play=True, keep_history=False).json()
    assert len(client.get(f"/api/adventures/{fresh['adventure']['id']}/story").json()["path"]) == 1


def test_review_recomputes(client):
    d = _parse(client, "multi.json", json.dumps(MULTI)).json()
    d["opening"] = "Hi ${Your title?}"
    d["options"] = []
    r = client.post("/api/aidungeon/review", json=d).json()
    assert r["placeholders"] == ["Your title?"] and "options" not in {i["code"] for i in r["issues"]}


def test_links_are_local_only(client):
    providers.transport = None
    client.put("/api/settings", json={"discover_online": False})  # works with Discover offline: nothing is fetched
    assert client.post("/api/aidungeon/links", json={"url": "https://evil.example/scenario/abc"}).status_code == 400
    assert client.post("/api/aidungeon/links", json={"url": "https://play.aidungeon.com/discover"}).status_code == 400
    r = client.post("/api/aidungeon/links", json={"url": "https://play.aidungeon.com/scenario/Xy9Q2/the-last-lighthouse"})
    assert r.status_code == 200 and r.json()["title"] == "The Last Lighthouse" and r.json()["kind"] == "scenario"
    assert client.get("/api/aidungeon/links").json()["links"][0]["key"] == "Xy9Q2"
    client.delete("/api/aidungeon/links/Xy9Q2")
    assert client.get("/api/aidungeon/links").json()["links"] == []
    # Saved AI Dungeon links never show up as Discover provider items.
    assert client.get("/api/discover/saved", params={"list": "recent"}).json()["items"] == []


@pytest.mark.parametrize("text,expected", [
    ("You are ${character.name}.", "You are Ana."),
    ("From ${Where are you from?}", "From Oslo"),
    ("${Unanswered?} and ${Your name?}", "[Unanswered?] and {{user}}"),
])
def test_fill_placeholders(text, expected):
    from app.aid_wizard import fill_placeholders
    assert fill_placeholders(text, {"character.name": "Ana", "Where are you from?": "Oslo"}) == expected
