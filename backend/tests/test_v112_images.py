"""v1.1.2: corrected appearance beats old portraits; fresh prompts really vary."""
import json

from app import images
from app.models import Character, ImageAsset


def _char(appearance="Lean; light tan skin; short black hair.", extra=None):
    return Character(name="Martinez", appearance=appearance, description="", card_extra=extra or {})


def test_portrait_regeneration_never_uses_the_old_portrait(client, fake, monkeypatch):
    from tests.test_story import new_adv
    aid = new_adv(client, opening="Martinez waits in the ring.")
    ch = client.post(f"/api/adventures/{aid}/characters", json={"name": "Martinez", "appearance": "light tan skin"}).json()

    async def refs():
        from app.db import SessionLocal
        async with SessionLocal() as s:
            from app.models import Adventure
            adv = await s.get(Adventure, aid)
            old = ImageAsset(adventure_id=aid, kind="portrait", character_id=ch["id"], status="done", filename="x.png",
                             prompt="dark skin", width=1, height=1)
            s.add(old)
            await s.flush()
            c = await s.get(Character, ch["id"])
            c.portrait_id = old.id
            job = ImageAsset(adventure_id=aid, kind="portrait", character_id=ch["id"], status="queued", width=1, height=1)
            # This probes selection directly; do not feed a shared test worker.
            await s.commit()
            return await images.select_references(job, adv)
    (images.IMAGE_DIR / "x.png").parent.mkdir(parents=True, exist_ok=True)
    (images.IMAGE_DIR / "x.png").write_bytes(b"png")
    assert client.portal.call(refs) == []


def test_changed_appearance_makes_the_reference_stale():
    ch = _char()
    portrait = ImageAsset(prompt="", reference_ids=[])
    images._remember_portrait_look(ch)
    assert images.portrait_is_current(ch, portrait)
    ch.appearance = "Lean; deep brown skin; cropped hair."
    assert not images.portrait_is_current(ch, portrait)


def test_legacy_portrait_copied_from_an_older_portrait_is_not_trusted():
    ch = _char()
    assert not images.portrait_is_current(ch, ImageAsset(prompt="lean light tan skin short black hair", reference_ids=["older"]))
    assert images.portrait_is_current(ch, ImageAsset(prompt="lean light tan skin short black hair", reference_ids=[]))


def test_reference_clause_lets_the_description_win():
    clause = images.reference_clause(["Martinez"])
    assert "follow the description, even if the reference differs" in clause and "identical" not in clause


def test_visual_context_marks_current_appearance_authoritative():
    from app.illustration_context import build_visual_context
    from app.illustration_context import VisualSource
    src = VisualSource(adventure_id="a", head_id=None, ancestry=[], recent=[{"content": "Martinez fights."}], state={},
                       characters=[{"id": "1", "name": "Martinez", "appearance": "light tan skin",
                                    "description": "Deep brown skin.", "is_player": False}], world=[])
    text = build_visual_context(src, 4000)
    assert "CURRENT APPEARANCE (authoritative): light tan skin" in text and "ignore them" in text
