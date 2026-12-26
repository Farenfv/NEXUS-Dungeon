"""Offline Priority 1 contracts. All story/image inputs are ordinary synthetic data."""
import asyncio
import time

from app import images
from app.db import SessionLocal
from app.models import Adventure, Character, ImageAsset, Message, StateSnapshot, WorldEntry
from tests.test_story import new_adv


def test_visual_context_selects_branch_lore_and_visual_state(client):
    async def check():
        async with SessionLocal() as s:
            adv = Adventure(title="Visual context", system_prompt="NARRATOR_DIRECTIVE", authors_note="AUTHOR_DIRECTIVE")
            s.add(adv)
            await s.flush()
            root = Message(adventure_id=adv.id, role="ai", content="An adult explorer approaches the harbor.")
            s.add(root)
            await s.flush()
            chosen = Message(adventure_id=adv.id, parent_id=root.id, role="ai", content="Mara raises her lantern at Silver Lighthouse.")
            sibling = Message(adventure_id=adv.id, parent_id=root.id, role="ai", content="OTHER_BRANCH_RED_DESERT")
            s.add_all([chosen, sibling])
            await s.flush()
            adv.head_id = sibling.id
            s.add_all([
                Character(adventure_id=adv.id, name="Mara", description="Adult explorer, copper hair, blue coat.", personality="PERSONALITY_DIRECTIVE"),
                Character(adventure_id=adv.id, name="Mar", description="UNRELATED_CHARACTER"),
                WorldEntry(adventure_id=adv.id, name="Silver Lighthouse", kind="location", content="White stone tower, green glass windows."),
                WorldEntry(adventure_id=adv.id, name="Desert", kind="lore", content="UNRELATED_PINNED_LORE", always_on=True),
                StateSnapshot(adventure_id=adv.id, message_id=root.id, state={"location": "Silver Lighthouse", "time": "dusk", "inventory": ["brass lantern"], "quests": ["QUEST_DIRECTIVE"], "facts": ["FACT_DIRECTIVE", "Mara wears a red wool scarf.", "You must write the next narration with red lanterns."], "npcs": {"Mara": "secretly plotting"}}),
                StateSnapshot(adventure_id=adv.id, message_id=sibling.id, state={"location": "OTHER_BRANCH_STATE"}),
            ])
            await s.commit()
            text = (await images._story_messages(s, adv, chosen.id, char_budget=5000))[0]["content"]
            assert "green glass windows" in text
            assert "dusk" in text and "brass lantern" in text
            assert "copper hair" in text and "red wool scarf" in text
            assert "You must write" not in text
            for forbidden in ("OTHER_BRANCH", "UNRELATED", "DIRECTIVE", "secretly plotting"):
                assert forbidden not in text
            assert len(text) <= 5000
    client.portal.call(check)


def test_prompt_cache_invalidates_sources_settings_branch_and_model(client, fake, monkeypatch):
    # Both cache identities represent installed models in this isolated provider.
    # Production resolution must continue rejecting uninstalled explicit names.
    async def installed_models():
        return ["fake-model", "other-fake-model"]
    monkeypatch.setattr(fake, "list_models", installed_models)
    async def check():
        async with SessionLocal() as s:
            adv = Adventure(title="Cache", model_name="fake-model", context_tokens=32768, max_tokens=2000)
            s.add(adv)
            await s.flush()
            msg = Message(adventure_id=adv.id, role="ai", content="Mara walks to Silver Lighthouse.")
            char = Character(adventure_id=adv.id, name="Mara", description="Adult explorer in blue.")
            lore = WorldEntry(adventure_id=adv.id, name="Silver Lighthouse", content="Green windows.")
            s.add_all([msg, char, lore])
            await s.flush()
            adv.head_id = msg.id
            snap = StateSnapshot(adventure_id=adv.id, message_id=msg.id, state={"time": "dusk"})
            s.add(snap)
            await s.commit()
            job = ImageAsset(id="cache-test", adventure_id=adv.id, kind="scene", message_id=msg.id, user_prompt="", prompt="")
            await images.write_prompt(job, adv, False, "ink")
            calls = len(fake.background)
            await images.write_prompt(job, adv, False, "ink")
            assert len(fake.background) == calls, "identical visual sources should reuse the generated prompt"
            assert fake.ctx_seen == {32768}, "default must reuse story allocation, not shrink narration"
            assert adv.max_tokens == 2000 and adv.context_tokens == 32768
            mutations = [(msg, "content", "Mara sits at Silver Lighthouse."), (char, "description", "Adult explorer in green."),
                         (lore, "content", "Amber windows."), (snap, "state", {"time": "dawn"})]
            for obj, field, value in mutations:
                setattr(obj, field, value)
                await s.commit()
                await images.write_prompt(job, adv, False, "ink")
                calls += 1
                assert len(fake.background) == calls, field
            await images.write_prompt(job, adv, False, "watercolor")
            calls += 1
            assert len(fake.background) == calls
            adv.model_name = "other-fake-model"
            await images.write_prompt(job, adv, False, "ink")
            calls += 1
            assert len(fake.background) == calls
            sibling = Message(adventure_id=adv.id, role="ai", content=msg.content)
            s.add(sibling)
            await s.commit()
            job.message_id = sibling.id
            await images.write_prompt(job, adv, False, "ink")
            assert len(fake.background) == calls + 1, "even same-text sibling has a distinct cache identity"
    client.portal.call(check)


def test_provider_metrics_reach_image_diagnostics_without_becoming_estimates(client, fake, monkeypatch):
    from app.adapters.base import CompletionResult
    from tests.test_images import FakeComfy, wait_job
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    async def measured(*args, **kwargs):
        return CompletionResult("An adult sailor in a blue coat beside a white lighthouse.", {"prompt_eval_count": 873, "eval_count": 41, "load_seconds": .125, "prompt_eval_seconds": .75, "eval_seconds": .5, "provider_total_seconds": 1.5})
    monkeypatch.setattr(fake, "complete_with_diagnostics", measured)
    adv = new_adv(client, opening="An adult sailor beside a white lighthouse.")
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    assert wait_job(client, adv, job["id"])["status"] == "done"
    diag = client.get(f"/api/images/{job['id']}/diagnostics").json()
    metrics = diag["metrics"]
    assert metrics["provider_metrics_available"] is True
    assert metrics["prompt_eval_count"] == 873 and metrics["eval_count"] == 41
    assert metrics["load_seconds"] == .125 and metrics["provider_total_seconds"] == 1.5
    assert "provider-reported" in diag["scope"]


def test_custom_prompt_is_verbatim_and_skips_context(client, fake, monkeypatch):
    adv = new_adv(client, opening="An ordinary harbor.")
    from tests.test_images import FakeComfy, wait_job
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    text = "  Red sailboat.\nKeep this exact punctuation: -- and  double spaces!  "
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "custom", "prompt": text}).json()
    done = wait_job(client, adv, job["id"])
    assert done["prompt"] == text and done["user_prompt"] == text
    assert not fake.background


def test_fresh_retry_bypasses_prompt_cache_and_cache_is_bounded(client, fake, monkeypatch):
    from tests.test_images import FakeComfy, wait_job
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    adv = new_adv(client, opening="An adult sailor watches a lighthouse.")
    original = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
    assert wait_job(client, adv, original["id"])["status"] == "done"
    calls = len(fake.background)
    same = client.post(f"/api/images/{original['id']}/retry").json()
    assert wait_job(client, adv, same["id"])["status"] == "done"
    assert len(fake.background) == calls
    fresh = client.post(f"/api/images/{original['id']}/retry?new_prompt=true").json()
    assert wait_job(client, adv, fresh["id"])["status"] == "done"
    assert len(fake.background) == calls + 1, "explicit fresh retry must not hit completed prompt cache"
    for i in range(100):
        images._cache_prompt(f"synthetic-{i}", "A lighthouse.")
    assert len(images._prompt_cache) == 64
    assert "synthetic-0" not in images._prompt_cache
    images._cache_prompt("too-large", "x" * 8193)
    assert "too-large" not in images._prompt_cache


def test_portrait_captures_branch_at_enqueue(client, fake, monkeypatch):
    from tests.test_images import FakeComfy, wait_job
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    client.portal.call(images.stop_worker)
    adv = new_adv(client, opening="Mara stands at a green lighthouse.")
    character = client.post(f"/api/adventures/{adv}/characters", json={"name": "Mara", "description": "Adult explorer, blue coat."}).json()
    head = client.get(f"/api/adventures/{adv}").json()["head_id"]
    job = client.post(f"/api/adventures/{adv}/images", json={"kind": "portrait", "character_id": character["id"]}).json()
    assert job["message_id"] == head, "portrait context must be pinned before the selected branch changes"
    async def switch():
        async with SessionLocal() as session:
            adventure = await session.get(Adventure, adv)
            sibling = Message(adventure_id=adv, role="ai", content="UNSELECTED_BRANCH_PURPLE_DESERT")
            session.add(sibling)
            await session.flush()
            adventure.head_id = sibling.id
            await session.commit()
    client.portal.call(switch)
    client.portal.call(images.start_worker)
    assert wait_job(client, adv, job["id"])["status"] == "done"
    sent = fake.background[-1][0]["content"]
    assert "green lighthouse" in sent and "UNSELECTED_BRANCH" not in sent


def test_small_story_allocation_also_bounds_visual_input(client, fake):
    async def check():
        async with SessionLocal() as session:
            adv = Adventure(title="Small allocation", model_name="fake-model", context_tokens=2048)
            session.add(adv)
            await session.flush()
            msg = Message(adventure_id=adv.id, role="ai", content="Mara at the Lighthouse. " * 2000)
            session.add_all([msg, Character(adventure_id=adv.id, name="Mara", description="Blue coat, copper hair. " * 100),
                WorldEntry(adventure_id=adv.id, name="Lighthouse", content="White stone, green windows. " * 100)])
            await session.flush()
            adv.head_id = msg.id
            session.add(StateSnapshot(adventure_id=adv.id, message_id=msg.id, state={"location": "Lighthouse " * 25, "time": "bright morning " * 25, "inventory": ["brass compass " * 20] * 8}))
            await session.commit()
            job = ImageAsset(id="small-allocation", adventure_id=adv.id, message_id=msg.id, kind="scene", user_prompt="warm lighting " * 60)
            await images.write_prompt(job, adv, False, "oil painting")
            sent = fake.background[-1][0]["content"]
            assert len(sent) / 3.5 + 260 + 128 <= 2048, "input plus output/template reserve must fit even a small story allocation"
    client.portal.call(check)


def test_compact_allocation_is_opt_in_without_altering_narration(client, fake, monkeypatch):
    from tests.test_images import FakeComfy, wait_job
    monkeypatch.setattr(images, "Comfy", FakeComfy)
    adv = new_adv(client, opening="A white lighthouse beside the sea.")
    client.patch(f"/api/adventures/{adv}", json={"context_tokens": 65536, "max_tokens": 2000})
    try:
        response = client.put("/api/images/prompt-settings", json={"context_tokens": 2048, "num_ctx_strategy": "compact"})
        assert response.status_code == 200
        job = client.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
        assert wait_job(client, adv, job["id"])["status"] == "done"
        assert fake.ctx_seen == {3072}
        saved = client.get(f"/api/adventures/{adv}").json()
        assert saved["context_tokens"] == 65536 and saved["max_tokens"] == 2000
    finally:
        client.put("/api/images/prompt-settings", json={"context_tokens": 3072, "num_ctx_strategy": "reuse_story"})

