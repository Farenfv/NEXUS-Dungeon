"""Long-term story memory, tracked characters, pacing and reference images."""
import time

from app import images, memory
from app.comfy import workflow
from app.models import Character, Message
from app.prompting import build_messages, pacing_note, people_section
from tests.test_images import FakeComfy, PNG
from tests.test_story import new_adv, sse


def play(client, adv, content, action="do"):
    sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": action, "content": content}))
    client.wait_memory()


def mem(client, adv):
    r = client.get(f"/api/adventures/{adv}/memory")
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ state merging

def test_promise_persists_until_resolved_and_resolution_is_logged():
    state = memory.apply_state_update({}, {"promises_add": ["Kara promised to return the silver compass to you"],
                                           "threads_add": ["Who poisoned the well?"]})
    for i in range(200):  # 200 turns that never mention the promise
        state = memory.apply_state_update(state, {"scene": f"Turn {i}", "events_add": [f"Minor event {i}"]})
    assert state["promises"] == ["Kara promised to return the silver compass to you"]
    assert state["threads"] == ["Who poisoned the well?"]
    assert len(state["events"]) == 40 and state["events"][-1] == "Minor event 199"  # newest kept
    # Resolution does not need the exact text.
    state = memory.apply_state_update(state, {"promises_resolved": ["Who poisoned the well?"]})
    assert state["promises"] == ["Kara promised to return the silver compass to you"]  # unrelated text never matches
    state = memory.apply_state_update(state, {"promises_resolved": ["Kara promised to return the silver compass to you"]})
    assert state["promises"] == []
    assert state["events"][-1].startswith("Promise resolved: Kara promised")


def test_full_list_output_still_replaces_and_maps_merge():
    state = memory.apply_state_update({"inventory": ["rope"], "relationships": {"Bren": "wary"}},
                                      {"inventory": ["torch"], "relationships": {"bren": "grateful", "Ilse": "hostile"}})
    assert state["inventory"] == ["torch"]
    assert state["relationships"] == {"bren": "grateful", "Ilse": "hostile"}
    state = memory.apply_state_update(state, {"inventory_add": ["torch", "map"], "inventory_remove": ["the torch"]})
    assert state["inventory"] == ["map"]


def test_old_snapshots_normalise_to_the_expanded_state():
    state = memory.normalize_state({"location": "Mill", "facts": "a; b"})
    assert state["location"] == "Mill" and state["facts"] == ["a", "b"]
    assert state["promises"] == [] and state["relationships"] == {} and state["present"] == []


# ------------------------------------------------------------------ tracked characters

def test_narrator_npcs_become_tracked_characters_without_overwriting_cards(client, fake, monkeypatch):
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    FakeComfy.renders = []

    async def unload_all():
        return ["fake-model"]

    monkeypatch.setattr(fake, "unload_owned", unload_all, raising=False)
    adv = new_adv(client, opening="You reach the lighthouse.")
    card = client.post(f"/api/adventures/{adv}/characters", json={
        "name": "Maren Holt", "description": "The keeper.", "personality": "Gruff"}).json()
    client.post(f"/api/adventures/{adv}/characters", json={"name": "Ash", "is_player": True})
    fake.state_reply = {
        "location": "Lighthouse", "present": ["Maren Holt", "Tobin"],
        "promises_add": ["Tobin promised to guide you to the reef at dawn"],
        "relationships": {"Tobin": "eager to help", "Maren": "warming up"},
        "characters": [
            {"name": "Tobin", "appearance": "freckled teen in an oilskin coat", "personality": "eager",
             "role": "harbour guide", "memory": "You saved his boat"},
            {"name": "Maren", "appearance": "grey braid, salt-stained jumper", "personality": "Cheerful",
             "role": "lighthouse keeper", "memory": "You brought her news"},
            {"name": "Ash", "appearance": "should be ignored"},
            {"name": "the guard"},
        ],
    }
    play(client, adv, "greet them")
    chars = {c["name"]: c for c in client.get(f"/api/adventures/{adv}/characters").json()}
    assert set(chars) == {"Maren Holt", "Ash", "Tobin"}
    tobin = chars["Tobin"]
    assert tobin["auto_created"] and tobin["appearance"] == "freckled teen in an oilskin coat"
    assert tobin["story_role"] == "harbour guide" and tobin["memories"] == ""  # memories are per branch
    maren = chars["Maren Holt"]
    assert maren["personality"] == "Gruff"  # card text is never overwritten
    assert maren["appearance"] == "grey braid, salt-stained jumper"  # empty field filled
    assert maren["id"] == card["id"]
    assert chars["Ash"]["appearance"] == ""
    state = mem(client, adv)["state"]
    assert state["character_memories"] == {"Tobin": ["You saved his boat"], "Maren Holt": ["You brought her news"]}
    # A portrait is generated automatically for the new NPC only.
    deadline = time.time() + 10
    while time.time() < deadline:
        jobs = client.get(f"/api/adventures/{adv}/images").json()
        if jobs and all(j["status"] in ("done", "error") for j in jobs):
            break
        time.sleep(0.05)
    assert [(j["kind"], j["character_id"], j["status"]) for j in jobs] == [("portrait", tobin["id"], "done")]
    tobin = next(c for c in client.get(f"/api/adventures/{adv}/characters").json() if c["id"] == tobin["id"])
    assert tobin["portrait_id"] == jobs[0]["id"]

    fake.state_reply = {"scene": "Dawn at the reef"}
    play(client, adv, "ask Tobin about the reef", action="say")
    prompt = fake.calls[-1]
    system, final = prompt[0]["content"], prompt[-1]["content"]
    assert "Tobin" not in system  # tracked NPCs stay out of the cached prefix
    assert "## Characters in focus" in final and "freckled teen in an oilskin coat" in final
    assert "Remembers: You saved his boat" in final
    assert "Tobin promised to guide you to the reef at dawn" in final
    assert "(Pacing: The player just spoke." in final
    m = mem(client, adv)
    assert m["state"]["promises"] == ["Tobin promised to guide you to the reef at dawn"]
    assert any(s["name"] == "Characters in focus" for s in m["report"]["sections"])


def test_people_section_relevance_and_pacing_phase():
    a = Character(name="Tobin", auto_created=True, appearance="freckled", story_role="guide", personality="",
                  description="", relationships="", memories="m1\nm2", is_player=False, card_extra=None)
    b = Character(name="Ilse", auto_created=True, appearance="tall", story_role="smuggler", personality="",
                  description="", relationships="", memories="", is_player=False, card_extra=None)
    text = people_section([a, b], {"present": []}, "Tobin waves.")
    assert "- Tobin — Appearance: freckled" in text and "Remembers: m1; m2" in text
    assert "Other known characters (presence not established): Ilse (smuggler)" in text
    say = Message(role="user", action_type="say", content="hi")
    note = pacing_note([say], {"pacing": "rising tension"})
    assert "The player just spoke" in note and "Tension is building" in note


def test_narration_rules_are_in_every_prompt(client, fake):
    adv = new_adv(client, opening="Rain.", system_prompt="Custom narrator.")
    play(client, adv, "wait")
    system = fake.calls[-1][0]["content"]
    assert "Custom narrator." in system
    for rule in ("No scene jumps, time skips", "let each scene move at its natural speed", "Player agency",
                 "player canon and the latest passage outrank automatic notes", "Keep established promises and facts"):
        assert rule in system


def test_two_hundred_turn_old_promise_reaches_the_narrator_in_a_small_window(client, fake):
    adv = new_adv(client, opening="The tale begins.")
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 4096, "max_tokens": 160})
    fake.state_reply = {"promises_add": ["Kara swore to free your brother from the salt mines"]}
    play(client, adv, "accept Kara's oath")
    fake.state_reply = {"scene": "Travelling"}
    fake.reply_text = "The road winds on through grey hills and quiet villages, nothing of note happening. " * 3
    for i in range(200):
        play(client, adv, f"keep walking {i}")
    final = fake.calls[-1][-1]["content"]
    assert "Kara swore to free your brother from the salt mines" in final
    m = mem(client, adv)
    report = m["report"]
    # The window cannot hold 200 turns: old text is summarised or out of the window...
    assert report["recent_messages"] < report["total_messages"], {k: report[k] for k in ("recent_messages", "total_messages", "dropped_messages")}
    # ...yet the promise from 200 turns ago is still given to the narrator.
    assert report["fits"]


# ------------------------------------------------------------------ images

class RefComfy(FakeComfy):
    seen_refs: list = []

    async def render(self, prompt, width, height, seed=None, steps=None, *, cancel_event=None, progress=None,
                     references=()):
        RefComfy.seen_refs.append(list(references))
        return await super().render(prompt, width, height, seed, steps, cancel_event=cancel_event, progress=progress)


def wait_all_images(client, adv, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        jobs = client.get(f"/api/adventures/{adv}/images").json()
        if all(j["status"] in ("done", "error", "cancelled") for j in jobs):
            return jobs
        time.sleep(0.05)
    raise AssertionError("image jobs did not finish")


def wait_job(client, adv, job_id, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        jobs = {j["id"]: j for j in client.get(f"/api/adventures/{adv}/images").json()}
        if jobs[job_id]["status"] in ("done", "error"):
            return jobs[job_id]
        time.sleep(0.05)
    raise AssertionError("image job did not finish")


def test_scene_reuses_character_portrait_as_reference(client, fake, monkeypatch):
    RefComfy.renders, RefComfy.seen_refs = [], []
    monkeypatch.setattr(images, "Comfy", RefComfy)

    async def unload_all():
        return ["fake-model"]

    monkeypatch.setattr(fake, "unload_owned", unload_all, raising=False)
    adv = new_adv(client, opening="You meet Kara at the docks.")
    kara = client.post(f"/api/adventures/{adv}/characters", json={"name": "Kara Voss", "appearance": "red braid"}).json()
    other = client.post(f"/api/adventures/{adv}/characters", json={"name": "Bren"}).json()
    for ch in (kara, other):
        job = client.post(f"/api/adventures/{adv}/images", json={"kind": "portrait", "character_id": ch["id"]}).json()
        assert wait_job(client, adv, job["id"])["status"] == "done"
    assert RefComfy.seen_refs == [[], []]  # first portraits have nothing to copy
    fake.reply_text = "Kara laughs and tosses you the rope."
    fake.state_reply = {"present": ["Kara"]}
    play(client, adv, "catch the rope")
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    done = wait_job(client, adv, job["id"])
    assert done["status"] == "done", done["error"]
    kara_now = next(c for c in client.get(f"/api/adventures/{adv}/characters").json() if c["id"] == kara["id"])
    assert done["reference_ids"] == [kara_now["portrait_id"]]
    assert RefComfy.seen_refs[-1] == [PNG]
    assert "the first reference image shows Kara Voss" in done["prompt"]
    # The illustration prompt task sees the established appearance.
    assert "red braid" in fake.background[-1][-1]["content"]
    # A same-prompt retry keeps the references.
    retry = client.post(f"/api/images/{job['id']}/retry").json()
    assert wait_job(client, adv, retry["id"])["reference_ids"] == done["reference_ids"]


def test_workflow_wires_references_into_the_qwen_encoder():
    wf = workflow({"image_unet": "u", "image_clip": "c", "image_vae": "v"}, "p", 1216, 832, 1, 25,
                  references=["nexus/a.png [temp]", "nexus/b.png [temp]"])
    enc = wf["4"]["inputs"]
    assert enc["vae"] == ["3", 0] and enc["images.image_1"] == ["20", 0] and enc["images.image_2"] == ["21", 0]
    assert wf["20"] == {"class_type": "LoadImage", "inputs": {"image": "nexus/a.png [temp]"}}
    plain = workflow({"image_unet": "u", "image_clip": "c", "image_vae": "v"}, "p", 1216, 832, 1, 25)
    assert "vae" not in plain["4"]["inputs"] and "20" not in plain


def test_imported_card_transfers_whole_and_round_trips_new_fields(client):
    import json
    adv = new_adv(client)
    card = {"spec": "chara_card_v2", "data": {
        "name": "Seren", "description": "A sea witch.", "personality": "sly", "scenario": "", "first_mes": "",
        "mes_example": "", "post_history_instructions": "Seren never lies outright.",
        "extensions": {"depth_prompt": {"prompt": "Seren hums when nervous.", "depth": 4}}}}
    r = client.post(f"/api/adventures/{adv}/characters/import",
                    files={"file": ("seren.json", json.dumps(card).encode(), "application/json")})
    assert r.status_code == 200, r.text
    ch = r.json()["character"]
    client.put(f"/api/adventures/{adv}/characters/{ch['id']}", json={
        **{k: ch[k] for k in ch if k not in ("id", "adventure_id", "portrait_id")},
        "appearance": "kelp-green hair", "memories": "Met you at the pier"})
    exported = client.get(f"/api/adventures/{adv}/export?format=json")
    assert exported.status_code == 200
    chars = json.loads(exported.content)["characters"]
    assert chars[0]["appearance"] == "kelp-green hair" and chars[0]["memories"] == "Met you at the pier"
    restored = client.post("/api/adventures/import", files={"file": ("a.nexus.json", exported.content, "application/json")})
    assert restored.status_code == 200, restored.text
    back = client.get(f"/api/adventures/{restored.json()['id']}/characters").json()
    assert back[0]["appearance"] == "kelp-green hair" and back[0]["memories"] == "Met you at the pier"
    from app.prompting import _character_block
    from app.models import Character as C
    c = C(name="Seren", description="A sea witch.", personality="sly", speech_style="", scenario="",
          example_dialogue="", card_extra=ch["card_extra"], is_player=False, appearance="kelp-green hair",
          story_role="", auto_created=False)
    block = _character_block([c])
    assert "Appearance: kelp-green hair" in block
    assert "Seren never lies outright." in block and "Seren hums when nervous." in block


def test_character_memories_and_tracked_npcs_stay_on_their_branch(client, fake, monkeypatch):
    monkeypatch.setattr(images, "Comfy", FakeComfy)

    async def unload_all():
        return ["fake-model"]

    monkeypatch.setattr(fake, "unload_owned", unload_all, raising=False)
    adv = new_adv(client, opening="You stand at the crossroads.", track_state=True)
    fake.state_reply = {"scene": "Crossroads"}
    play(client, adv, "wait")
    # Branch A: meet Tobin, who remembers you saved him.
    fake.state_reply = {"present": ["Tobin"], "characters": [
        {"name": "Tobin", "appearance": "freckled", "role": "guide", "memory": "You saved him from the river"}],
        "relationships": {"Tobin": "grateful"}}
    play(client, adv, "go left")
    wait_all_images(client, adv)  # never leave a queued job for a later test's real worker
    # Branch B: undo and take the other road; a different turn, no Tobin.
    client.post(f"/api/adventures/{adv}/undo")
    fake.state_reply = {"scene": "Right road"}
    play(client, adv, "go right")
    fake.reply_text = "Tobin? Nobody here knows that name."
    play(client, adv, "ask about Tobin", action="say")
    final = fake.calls[-1][-1]["content"]
    system = fake.calls[-1][0]["content"]
    assert "You saved him from the river" not in final + system
    assert "grateful" not in final and "Characters in focus" not in final
    state_b = mem(client, adv)["state"]
    assert state_b["character_memories"] == {} and "Tobin" not in state_b["relationships"]
    # Back on branch A the memory is intact.
    story = client.get(f"/api/adventures/{adv}/story").json()
    first_choice = story["path"][3]
    assert len(first_choice["sibling_ids"]) == 2
    other = next(i for i in first_choice["sibling_ids"] if i != first_choice["id"])
    client.post(f"/api/adventures/{adv}/select", json={"message_id": other})
    state_a = mem(client, adv)["state"]
    assert state_a["character_memories"] == {"Tobin": ["You saved him from the river"]}
    assert state_a["relationships"] == {"Tobin": "grateful"}


def test_reworded_promises_replace_instead_of_piling_up():
    # Exact tracker output from the live Orion run (2026-11-17).
    a = "Seren will row the protagonist to the Isle of Teeth tonight with Cormac, but only if the protagonist offers something of value in return"
    b = "Seren and Cormac will row the protagonist to the Isle of Teeth tonight, but Seren will demand payment beyond the crossing"
    c = "Seren demands payment beyond the crossing"
    state = memory.apply_state_update({}, {"promises_add": [a]})
    state = memory.apply_state_update(state, {"promises_add": [b]})
    assert state["promises"] == [b]
    state = memory.apply_state_update(state, {"promises_add": [c]})
    assert state["promises"] == [c] or state["promises"] == [b]
    # Different commitments between the same people stay separate.
    state = memory.apply_state_update({}, {"promises_add": [
        "Cormac promised to wait at the jetty until dawn",
        "Cormac promised to carry Lina's letter to the abbess",
        "Seren swore to keep the player's name secret from the Harbour Guild"]})
    assert len(state["promises"]) == 3
    # Resolve by 1-based number from the previous state.
    state = memory.apply_state_update(state, {"promises_resolved": [2]})
    assert state["promises"] == ["Cormac promised to wait at the jetty until dawn",
                                 "Seren swore to keep the player's name secret from the Harbour Guild"]
    assert state["events"][-1] == "Promise resolved: Cormac promised to carry Lina's letter to the abbess"


def test_tracker_is_asked_for_the_current_scene_every_turn():
    assert "ALWAYS include these six keys" in memory.STATE_PROMPT
    state = memory.apply_state_update({"scene": "old"}, {"scene": "new moment"})
    assert state["scene"] == "new moment"


def test_character_memory_skips_restatements():
    from app.models import Adventure
    adv = Adventure(id="a1", title="t")
    state = memory.normalize_state({})
    chars = []
    for memo in ["the protagonist is looking for Lina",
                 "the protagonist is looking for Lina; gave them a pouch to open when the lanterns go dark",
                 "gave the protagonist a pouch to open when the lanterns go dark; the protagonist is looking for Lina",
                 "saw the fish charm on the red wool strip"]:
        memory.track_characters(_NoSession(), adv, chars, {"characters": [{"name": "Seren", "memory": memo}]}, state, "m1")
    assert state["character_memories"]["Seren"] == [
        "the protagonist is looking for Lina",
        "the protagonist is looking for Lina; gave them a pouch to open when the lanterns go dark",
        "saw the fish charm on the red wool strip"]


class _NoSession:
    def add(self, _):
        pass


def test_old_unresolved_threads_are_retained():
    state = memory.apply_state_update({}, {"threads_add": ["Who sails the Widow's Hymn?"]})
    for i in range(60):
        import random as _r
        rng = _r.Random(i)
        q = " ".join("".join(rng.choice("bcdfgklmnprstvz") + rng.choice("aeiou") for _ in range(3)) for _ in range(4))
        state = memory.apply_state_update(state, {"threads_add": [q.capitalize() + "?"]})
    assert state["threads"][0] == "Who sails the Widow's Hymn?" and len(state["threads"]) == 61
    from app.prompting import state_section
    assert "Who sails the Widow's Hymn?" in state_section(state)


def test_live_run_duplicates_merge():
    # Exact tracker output from the 16-turn live recheck (Orion, 120K).
    state = memory.apply_state_update({}, {"promises_add": [
        "Oren will row the protagonist to the Isle of Teeth tonight and wait there until dawn, weather permitting"]})
    state = memory.apply_state_update(state, {"promises_add": ["Oren promised to wait on the island until dawn if the fog holds"]})
    assert state["promises"] == ["Oren promised to wait on the island until dawn if the fog holds"]
    state = memory.apply_state_update({}, {"facts_add": [
        "The crypt floor is cracked open, revealing a vast, warm, pulsing light below"]})
    state = memory.apply_state_update(state, {"facts_add": ["The crypt floor is cracked open above a vast, warm, pulsing light"]})
    assert len(state["facts"]) == 1
    # Distinct facts about the same place stay separate.
    state = memory.apply_state_update(state, {"facts_add": ["The air in the crypt is warm and tastes of copper"]})
    assert len(state["facts"]) == 2


def test_positions_replace_each_turn_and_reach_the_narrator():
    from app.prompting import state_section
    state = memory.apply_state_update({}, {"present": ["Oswin", "Seren Vale"],
                                           "positions": {"Oswin": "in the stern, gripping the pole", "Seren Vale": "amidships"}})
    state = memory.apply_state_update(state, {"present": ["Seren Vale"], "positions": {"Seren Vale": "on the beach"}})
    assert state["positions"] == {"Seren Vale": "on the beach"}
    text = state_section(state)
    assert "Present (tracked; others may be here): Seren Vale — on the beach" in text


def test_distant_verbatim_text_is_recalled_next_to_the_turn(client, fake):
    adv = new_adv(client, opening="Brother Aldous swore on the cracked Tide Bell to return the sword Graywater once you bring the abbess's ledger.")
    client.patch(f"/api/adventures/{adv}", json={"track_state": False, "auto_summarize": False})
    filler = "The road runs on through quiet hills and grey villages, and nothing of note happens on it. " * 160
    fake.reply_text = filler
    for i in range(14):
        play(client, adv, f"walk on {i}")
    fake.reply_text = None
    play(client, adv, "Aldous, I have the abbess's ledger. What did you swear?", action="say")
    final = fake.calls[-1][-1]["content"]
    assert "## Relevant earlier moments" in final and "Graywater" in final
    m = mem(client, adv)
    assert m["report"]["recent_messages"] == m["report"]["total_messages"]  # everything still verbatim
    assert m["summaries"] == []  # and nothing was summarised


def test_imported_card_without_image_gets_a_portrait(client):
    import json
    adv = new_adv(client)
    card = {"spec": "chara_card_v2", "data": {"name": "Seren", "description": "A sea witch.", "personality": "", "scenario": "",
                                             "first_mes": "", "mes_example": ""}}
    r = client.post(f"/api/adventures/{adv}/characters/import",
                    files={"file": ("seren.json", json.dumps(card).encode(), "application/json")})
    cid = r.json()["character"]["id"]
    jobs = client.get(f"/api/adventures/{adv}/images").json()
    assert [(j["kind"], j["character_id"]) for j in jobs] == [("portrait", cid)]


def test_long_untracked_history_is_backfilled_once(client, fake):
    adv = new_adv(client, opening="Brother Aldous swore on the Tide Bell to return Graywater.")
    client.patch(f"/api/adventures/{adv}", json={"track_state": False, "auto_summarize": False})
    fake.reply_text = "The road runs on through quiet hills and grey villages. " * 120
    for i in range(6):
        play(client, adv, f"walk {i}")
    client.patch(f"/api/adventures/{adv}", json={"track_state": True})
    fake.reply_text = None
    fake.state_reply = {"promises_add": ["Aldous swore on the Tide Bell to return Graywater"], "scene": "On the road"}
    before = len(fake.background)
    play(client, adv, "keep going")
    backfill_calls = [m for m in fake.background[before:] if "of the EARLIER story" in m[-1]["content"]]
    assert backfill_calls and "part 1 of" in backfill_calls[0][-1]["content"]
    state = mem(client, adv)["state"]
    assert state["promises"] == ["Aldous swore on the Tide Bell to return Graywater"] and state["backfilled"]
    # Only once: the next turn does not read the old story again.
    before = len(fake.background)
    play(client, adv, "and again")
    assert not [m for m in fake.background[before:] if "of the EARLIER story" in m[-1]["content"]]


def test_cut_off_json_is_recovered():
    raw = '{"promises_add": ["Aldous swore to return Graywater", "Mira owes'
    assert memory.loads_partial_json(raw) == {"promises_add": ["Aldous swore to return Graywater"]}
    raw = '{"threads_add": ["Who sails it?"], "relationships": {"Mira": "stole the map", "Wren": "lo'
    assert memory.loads_partial_json(raw) == {"threads_add": ["Who sails it?"], "relationships": {"Mira": "stole the map"}}


def test_placeholder_names_are_not_tracked():
    from app.models import Adventure
    adv = Adventure(id="a1", title="t")
    chars = []
    result = memory.track_characters(_NoSession(), adv, chars, {"characters": [
        {"name": "Unnamed woman"}, {"name": "The Ferryman"}, {"name": "Old Tom"}, {"name": "Aldric"}]},
        memory.normalize_state({}), "m1")
    assert result["created"] == ["Old Tom", "Aldric"]
