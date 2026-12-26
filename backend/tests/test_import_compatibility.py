"""Synthetic compatibility fixtures; no provider, third-party runtime or live saves."""
import base64
import io
import json
import zipfile

import pytest

from app import aidungeon, cards


def test_wizard_keeps_known_unsupported_sections_inert_through_merge_and_save(client):
    modules = [{"name": "Clock", "script": "UNSUPPORTED_MODULE_BODY", "quests": [{"id": "arrive"}]}]
    regex = [{"in": "PATTERN_TEXT_ONLY", "out": "do not replace"}]
    scenario = {
        "title": "Clock tower", "prompt": "**Opening**\n\nYou arrive.",
        "memory": "The clock has stopped.", "authorsNote": "Use short sentences.",
        "instructions": {"custom": "Describe the tower."},
        "storyCards": [{"title": "Caretaker", "type": "character", "keys": "tower", "value": "Tends the clock."},
                       {"title": "Bell", "type": "item", "keys": "bell", "value": "An old bell."}],
        "gameCodeOnInput": "UNSUPPORTED_HOOK_BODY", "modules": modules,
        "state": {"regexScripts": regex, "statusBlock": {"text": "UNSUPPORTED_STATUS_TEXT"}, "private": "DO_NOT_KEEP"},
    }
    def parse(name, body, base=None):
        r = client.post("/api/aidungeon/parse", files={"file": (name, body)},
                        data={"base": json.dumps(base) if base else ""})
        assert r.status_code == 200, r.text
        return r.json()

    draft = parse("scenario.json", json.dumps(scenario))
    draft = parse("cover.png", cards.placeholder_png("tower", 4, 4), draft)
    review = client.post("/api/aidungeon/review", json=draft)
    assert review.status_code == 200, review.text
    draft = review.json()
    assert {i.get("status") for i in draft["issues"]} >= {"supported", "translated", "unsupported"}
    assert "UNSUPPORTED_HOOK_BODY" not in review.text and "DO_NOT_KEEP" not in review.text
    r = client.post("/api/aidungeon/save", json={"authorization": "own", "draft": draft, "play": True})
    assert r.status_code == 200, r.text
    sc = next(s for s in client.get("/api/scenarios").json() if s["id"] == r.json()["scenario"]["id"])
    assert sc["opening"] == scenario["prompt"]
    assert sc["plot_essentials"] == scenario["memory"] and sc["authors_note"] == scenario["authorsNote"]
    assert "Describe the tower." in sc["system_prompt"] and sc["has_cover"]
    assert sc["characters"][0]["name"] == "Caretaker" and sc["world_entries"][0]["name"] == "Bell"
    report = sc["source"]["import_compatibility"]
    assert report["inert_sections"] == {"modules": modules, "state.regexScripts": regex,
                                         "state.statusBlock": scenario["state"]["statusBlock"]}
    assert "UNSUPPORTED_" not in json.dumps({k: v for k, v in sc.items() if k != "source"})
    assert any(i["code"] == "scripts" and i["status"] == "unsupported" for i in report["diagnostics"])
    adv_id = r.json()["adventure"]["id"]
    mechanics = client.get(f"/api/adventures/{adv_id}/mechanics")
    assert mechanics.status_code == 200 and mechanics.json()["scripts"] == []


def test_charx_reports_regex_lore_modules_and_cover_without_activating_them(monkeypatch):
    regex = [{"in": "PATTERN_TEXT_ONLY", "out": "not applied"}]
    modules = [{"name": "Clock", "triggers": [{"effect": "inert only"}]}]
    obj = {"spec": "chara_card_v3", "data": {
        "name": "Caretaker", "description": "Tends the clock.", "first_mes": "Watch the bell.",
        "creator_notes": "Card notes", "alternate_greetings": ["Another bell."],
        "character_book": {"entries": [
            {"keys": ["bell"], "content": "Simple lore."},
            {"keys": ["PATTERN_TEXT_ONLY"], "content": "Regex lore must stay inert", "constant": True, "use_regex": True},
        ]},
        "extensions": {"risuai": {"customScripts": regex, "modules": modules, "backgroundHTML": "<b>format</b>"},
                       "other": {"keep": "ordinary metadata"}},
        "assets": [{"type": "icon", "name": "main", "uri": "embedded://icon.png"},
                   {"type": "x-risu-asset", "name": "happy", "uri": "embedded://happy.png"}],
    }}
    png = cards.placeholder_png("card", 4, 4)
    module_bytes = b"opaque synthetic module"
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("card.json", json.dumps(obj))
        z.writestr("icon.png", png)
        z.writestr("module.risum", module_bytes)
    compiled = []
    original_compile = cards.re.compile
    def compile_pattern(pattern, *args, **kwargs):
        compiled.append(pattern)
        return original_compile(pattern, *args, **kwargs)
    monkeypatch.setattr(cards.re, "compile", compile_pattern)
    card = cards.parse_card(archive.getvalue(), "fixture.charx")
    assert [w["content"] for w in card.world_entries] == ["Simple lore."]
    assert all("PATTERN_TEXT_ONLY" not in str(pattern) for pattern in compiled)
    assert card.image_png == png and card.character["first_message"] == "Watch the bell."
    extra = card.character["card_extra"]
    assert extra["character_book"] == obj["data"]["character_book"]
    assert extra["extensions"]["other"] == {"keep": "ordinary metadata"}
    report = extra["import_compatibility"]
    assert report["inert_sections"]["extensions.risuai.customScripts"] == regex
    assert report["inert_sections"]["extensions.risuai.modules"] == modules
    assert base64.b64decode(report["inert_sections"]["module.risum"]["base64"]) == module_bytes
    statuses = {i["code"]: i["status"] for i in report["diagnostics"]}
    assert statuses["assets"] == "partial" and statuses["regex_lore"] == "unsupported"
    assert statuses["lorebook"] == "translated"


def test_replayed_draft_retains_only_bounded_allowlisted_sections(client):
    deep = "TOO_DEEP"
    for _ in range(20):
        deep = [deep]
    draft = {"opening": "Plain opening", "compatibility": {"inert_sections": {
        "modules": [{"title": "Retain this"}], "state.statusBlock": deep,
        "regexScripts": ["TOO_LARGE" * 2048], "details.private": "DROP_THIS",
    }}}
    # Save directly: a caller need not go through parse or review.
    resp = client.post("/api/aidungeon/save", json={"authorization": "own", "draft": draft})
    assert resp.status_code == 200, resp.text
    report = resp.json()["scenario"]["source"]["import_compatibility"]
    assert report["inert_sections"] == {"modules": [{"title": "Retain this"}]}
    assert report["omitted_sections"] == ["regexScripts", "state.statusBlock"]
    assert all(s not in resp.text for s in ("TOO_LARGE", "TOO_DEEP", "DROP_THIS"))


def test_nested_aid_scenario_preserves_supported_state_fields(client):
    obj = {"title": "Nested scenario", "state": {"prompt": "A door stands open.", "plotEssentials": "It is midnight.",
                                                  "authorsNote": "Short sentences.", "instructions": {"custom": "Present tense."}},
           "storyCards": [{"title": "Door guard", "type": "character", "value": "Attentive."}]}
    assert aidungeon.detect(obj) == "scenario"
    fields = aidungeon.scenario_fields(obj)
    assert fields["characters"][0]["name"] == "Door guard"
    r = client.post("/api/aidungeon/parse", files={"file": ("nested.json", json.dumps(obj))})
    assert r.status_code == 200, r.text
    for k, expected in (("opening", "A door stands open."), ("plot_essentials", "It is midnight."),
                        ("authors_note", "Short sentences.")):
        assert fields[k] == r.json()[k] == expected
    assert fields["system_prompt"] == r.json()["instructions"] == "Present tense."


def test_charx_oversized_opaque_module_is_reported_without_reading(monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("card.json", json.dumps({"spec": "chara_card_v3", "data": {"name": "Large module", "first_mes": "Hello."}}))
        z.writestr("module.risum", b"x" * 64_000)
    original_read = zipfile.ZipFile.read
    def read_member(z, member, *arg, **kwargs):
        assert getattr(member, "filename", member) != "module.risum"
        return original_read(z, member, *arg, **kwargs)
    monkeypatch.setattr(zipfile.ZipFile, "read", read_member)
    report = cards.parse_card(archive.getvalue()).compatibility
    assert report["inert_sections"] == {} and report["omitted_sections"] == ["module.risum"]


@pytest.mark.parametrize("suffix", [".mjs", ".cjs", ".lua"])
def test_wizard_does_not_import_script_files_as_story(client, suffix):
    r = client.post("/api/aidungeon/parse", files={"file": ("script" + suffix, "INERT_SCRIPT_SOURCE")})
    assert r.status_code == 200, r.text
    assert r.json()["opening"] == "" and r.json()["history"] == []
    assert "INERT_SCRIPT_SOURCE" not in r.text
    assert any(i["code"] == "scripts" and i["status"] == "unsupported" for i in r.json()["issues"])
