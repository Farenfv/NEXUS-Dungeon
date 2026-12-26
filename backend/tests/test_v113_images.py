"""Passage-anchored illustration and conditioning, using only synthetic data."""
import asyncio
import threading

import pytest

from app import images
from app.db import SessionLocal
from app.models import Adventure, Character, ImageAsset, Message, StateSnapshot
from tests.test_images import FakeComfy, wait_job


@pytest.fixture
def passage(client, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "IMAGE_DIR", tmp_path)

    def make(text, *, prior="", state=None, exact=False, action_type="story", role="ai"):
        async def insert():
            async with SessionLocal() as s:
                adv = Adventure(title="Synthetic illustration", model_name="fake-model")
                s.add(adv)
                await s.flush()
                earlier = Message(adventure_id=adv.id, role="ai", action_type="opening", content=prior)
                s.add(earlier)
                await s.flush()
                target = Message(adventure_id=adv.id, parent_id=earlier.id, role=role,
                                 action_type=action_type, content=text)
                s.add(target)
                await s.flush()
                later = Message(adventure_id=adv.id, parent_id=target.id, role="ai", content="LATER_BEAT at the train station")
                s.add(later)
                await s.flush()
                adv.head_id = later.id
                s.add(StateSnapshot(adventure_id=adv.id, message_id=later.id, state={"location": "FUTURE_STATION"}))
                if state is not None:
                    s.add(StateSnapshot(adventure_id=adv.id, message_id=target.id if exact else earlier.id, state=state))
                chars, refs = {}, {}
                for name, look, extra in (
                    ("Mara Voss", "freckled face and a copper braid", {"extensions": {"nexus": {"aliases": ["Captain Finch"]}}}),
                    ("Tobin", "silver curls and a square jaw", {}),
                    ("Inez", "green eyes and a dimpled chin", {}),
                ):
                    ch = Character(adventure_id=adv.id, name=name, appearance=look, card_extra=extra)
                    s.add(ch)
                    await s.flush()
                    im = ImageAsset(adventure_id=adv.id, character_id=ch.id, kind="portrait", status="done",
                                    filename=f"{ch.id}.png", width=2, height=2, prompt=look)
                    s.add(im)
                    await s.flush()
                    (tmp_path / im.filename).write_bytes(name.encode())
                    ch.portrait_id = im.id
                    chars[name], refs[name] = ch, im
                await s.commit()
                return adv, target, chars, refs
        return client.portal.call(insert)
    return make


@pytest.mark.parametrize("exact", [False, True])
def test_mentions_do_not_supply_visible_cards_or_portraits(client, passage, exact):
    adv, target, _, portraits = passage(
        'Captain Finch sits on the window seat. "Tobin won yesterday," she says. A letter from Inez rests on the sill.',
        prior="Tobin sits by the hearth.", state={"present": ["Tobin", "Inez", "Mara Voss"]}, exact=exact,
    )
    job = ImageAsset(kind="scene", message_id=target.id, user_prompt="Keep Tobin's letter visible.")

    async def check():
        async with SessionLocal() as s:
            context = (await images._story_messages(s, adv, target.id))[0]["content"]
        assert "freckled face" in context
        assert "silver curls" not in context and "dimpled chin" not in context
        assert await images.select_references(job, adv) == [(portraits["Mara Voss"].id, "Mara Voss")]

    client.portal.call(check)


def test_historical_bed_and_wardrobe_are_prior_evidence_not_the_current_head(client, passage):
    adv, target, _, portraits = passage(
        "Mara sits up on the bed and pulls on a blue robe over her nightshirt.",
        prior="Mara slept under a patchwork quilt in the attic bedroom.",
        state={"location": "attic bedroom", "positions": {"Mara Voss": "asleep under the quilt"},
               "facts": ["Mara wears a red wool cloak.", "Mara has a small scar above one eye."]},
    )
    job = ImageAsset(kind="scene", message_id=target.id, user_prompt="")

    async def check():
        async with SessionLocal() as s:
            context = (await images._story_messages(s, adv, target.id))[0]["content"]
        assert "Selected passage" in context and "Earlier" in context
        assert "bed" in context and "blue robe" in context and "patchwork quilt" in context
        assert "attic bedroom" in context and "small scar" in context
        assert "red wool cloak" not in context and "asleep under the quilt" not in context
        assert "FUTURE_STATION" not in context and "LATER_BEAT" not in context
        assert await images.select_references(job, adv) == []  # old portrait attire would compete with the change
        assert portraits["Mara Voss"].filename  # references were gated, not destroyed

    client.portal.call(check)


def test_attempt_is_not_a_visible_outcome(client, passage):
    adv, target, _, _ = passage("I try to find Tobin and Inez.", prior="Mara sits at the desk.",
                                role="user", action_type="do")
    job = ImageAsset(kind="scene", message_id=target.id, user_prompt="")

    async def check():
        async with SessionLocal() as s:
            context = (await images._story_messages(s, adv, target.id))[0]["content"]
        assert "attempt" in context.lower() and "selected" in context.lower()
        assert "I try to find Tobin and Inez" in context
        assert await images.select_references(job, adv) == []

    client.portal.call(check)


@pytest.mark.parametrize("exact", [False, True])
def test_scene_transition_does_not_promote_stale_scene_state(client, passage, exact):
    adv, target, _, portraits = passage(
        "The next morning, Mara steps into the harbor market. Tobin is still back at the inn.",
        prior="Mara and Tobin rest in the inn's bedroom.",
        state={"location": "inn bedroom", "scene": "CANDLELIT_SLEEP", "time": "midnight",
               "inventory": ["OLD_TRUNK"], "present": ["Tobin"], "positions": {"Tobin": "in the bed"}}, exact=exact,
    )
    job = ImageAsset(kind="scene", message_id=target.id, user_prompt="")

    async def check():
        async with SessionLocal() as s:
            context = (await images._story_messages(s, adv, target.id))[0]["content"]
        assert "harbor market" in context
        for token in ("CANDLELIT_SLEEP", "midnight", "OLD_TRUNK", "silver curls"):
            assert token not in context
        assert await images.select_references(job, adv) == [(portraits["Mara Voss"].id, "Mara Voss")]

    client.portal.call(check)


class RecordingComfy(FakeComfy):
    seen: list[tuple[str, tuple[bytes, ...]]] = []

    async def render(self, prompt, width, height, seed=None, steps=None, *, references=(), **kwargs):
        self.seen.append((prompt, tuple(references)))
        return await super().render(prompt, width, height, seed, steps, **kwargs)


@pytest.fixture
def renders(monkeypatch):
    seen = []
    monkeypatch.setattr(RecordingComfy, "seen", seen, raising=False)
    monkeypatch.setattr(images, "Comfy", RecordingComfy)
    return seen


def _edit_look(client, cid):
    async def edit():
        async with SessionLocal() as s:
            ch = await s.get(Character, cid)
            ch.appearance = "rounded face with cropped blonde hair"
            await s.commit()
    client.portal.call(edit)


def test_scene_reroll_removes_obsolete_references_and_reindexes(client, passage, renders):
    adv, target, chars, portraits = passage("Mara stands beside Tobin. Tobin waves.")
    original = client.post(f"/api/adventures/{adv.id}/images", json={"kind": "scene", "message_id": target.id}).json()
    first = wait_job(client, adv.id, original["id"])
    assert first["reference_ids"] == [portraits["Mara Voss"].id, portraits["Tobin"].id]
    _edit_look(client, chars["Mara Voss"].id)
    retry = client.post(f"/api/images/{original['id']}/retry").json()
    done = wait_job(client, adv.id, retry["id"])
    assert done["status"] == "done"
    assert done["reference_ids"] == [portraits["Tobin"].id]
    assert "first reference image shows Tobin" in done["prompt"] and "Mara Voss" not in done["prompt"]
    assert renders[-1][1] == (b"Tobin",)
    assert client.get(f"/api/images/{original['id']}/file").is_success


def test_portrait_retry_reuses_prompt_until_the_look_changes(client, fake, passage, renders):
    adv, _, chars, _ = passage("Mara looks out the window.")
    cid = chars["Mara Voss"].id
    original = client.post(f"/api/adventures/{adv.id}/images", json={"kind": "portrait", "character_id": cid}).json()
    first = wait_job(client, adv.id, original["id"])
    assert first["status"] == "done"

    def retry(new=False):
        job = client.post(f"/api/images/{original['id']}/retry", params={"new_prompt": new}).json()
        return wait_job(client, adv.id, job["id"])

    same = retry()
    assert same["status"] == "done" and same["prompt"] == first["prompt"]
    assert client.get(f"/api/images/{same['id']}/diagnostics").json()["metrics"]["prompt_source"] == "saved"
    _edit_look(client, cid)
    corrected = retry()
    assert corrected["status"] == "done" and corrected["prompt"] != first["prompt"]
    assert "cropped blonde hair" in fake.background[-1][-1]["content"]
    assert "copper braid" not in fake.background[-1][-1]["content"]
    fresh = retry(new=True)
    assert fresh["status"] == "done"
    assert client.get(f"/api/images/{fresh['id']}/diagnostics").json()["metrics"]["cache"] == "bypass"
    assert "fresh portrait" in fake.background[-1][-1]["content"]
    assert "fresh depiction" not in fake.background[-1][-1]["content"]
    assert all(not refs for _, refs in renders)


def test_edit_during_portrait_render_keeps_art_but_does_not_link_stale_look(client, passage, renders, monkeypatch):
    adv, _, chars, portraits = passage("Mara looks out the window.")
    cid = chars["Mara Voss"].id
    entered, release = threading.Event(), threading.Event()
    original_render = RecordingComfy.render

    async def held(comfy, *args, **kwargs):
        entered.set()
        assert await asyncio.to_thread(release.wait, 5), "fixture failed to release the render"
        return await original_render(comfy, *args, **kwargs)

    monkeypatch.setattr(RecordingComfy, "render", held)
    job = client.post(f"/api/adventures/{adv.id}/images", json={"kind": "portrait", "character_id": cid}).json()
    try:
        assert entered.wait(5), "portrait never reached the fake renderer"
        _edit_look(client, cid)
    finally:
        release.set()
    assert wait_job(client, adv.id, job["id"])["status"] == "done"
    assert client.get(f"/api/images/{job['id']}/file").is_success
    ch = next(c for c in client.get(f"/api/adventures/{adv.id}/characters").json() if c["id"] == cid)
    assert ch["portrait_id"] == portraits["Mara Voss"].id
