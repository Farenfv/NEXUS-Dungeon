"""Repair adventures imported from AI Dungeon by earlier NEXUS versions.

Fixes passages in place (same ids, so later play, branches, memory, images and
canon stay attached), moves character story cards from World to Characters,
and never deletes story text: a passage that would become empty is left alone.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import aidungeon, memory
from .db import get_session
from .models import Adventure, Character, Message, Scenario, WorldEntry

router = APIRouter()


def _imported(adv: Adventure, scenario: Scenario | None) -> bool:
    src = (scenario.source or {}) if scenario is not None and isinstance(scenario.source, dict) else {}
    return src.get("provider") == "aidungeon" or "AI Dungeon" in (adv.description or "")


@router.post("/adventures/{adventure_id}/aidungeon-repair")
async def repair(adventure_id: str, session: AsyncSession = Depends(get_session)):
    from .generation import is_busy
    adv = await session.get(Adventure, adventure_id)
    if adv is None:
        raise HTTPException(404, "Adventure not found")
    if is_busy(adventure_id):
        raise HTTPException(409, "Wait for the current turn to finish first.")
    msgs = (await session.execute(select(Message).where(Message.adventure_id == adventure_id).order_by(Message.seq))).scalars().all()
    fixed = 0
    changed_ids = set()
    roots = {m.id for m in msgs if m.parent_id is None}
    for m in msgs:
        if m.role == "ai":
            new_type, new = m.action_type, aidungeon.clean_narration(m.content, first=m.id in roots)
        else:
            new_type, new = aidungeon.normalize_player_turn(m.action_type, m.content)
        if new.strip() and (new != m.content or new_type != m.action_type):
            m.content, m.action_type = new, new_type
            changed_ids.add(m.id)
            fixed += 1
    chars = (await session.execute(select(Character).where(Character.adventure_id == adventure_id))).scalars().all()
    have = {memory._character_key(c.name) for c in chars}
    moved = 0
    for w in (await session.execute(select(WorldEntry).where(WorldEntry.adventure_id == adventure_id))).scalars().all():
        card = aidungeon.card_character(w.name, w.content, w.keywords or "")
        looks_like_person = w.kind in ("character", "lore") and aidungeon.looks_like_character(w.name, w.content)
        if not looks_like_person:
            continue
        key = memory._character_key(card["name"])
        if key in have:
            existing = next(c for c in chars if memory._character_key(c.name) == key)
            if w.content.strip() and w.content.strip() not in (existing.description or ""):
                existing.description = ((existing.description or "").rstrip() + "\n\n" + w.content.strip()).strip()
        else:
            session.add(Character(adventure_id=adventure_id, **card))
            have.add(key)
        await session.delete(w)
        moved += 1
    if changed_ids:
        await memory.invalidate(session, adventure_id, changed_ids, revised_state_ids=set())
    if fixed or moved:
        from datetime import datetime, timezone
        adv.updated_at = datetime.now(timezone.utc)
    await session.commit()
    return {"messages_fixed": fixed, "cards_moved": moved}
