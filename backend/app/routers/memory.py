"""Memory inspector: see exactly what the AI will get next turn, and edit
the state and summaries that feed it."""

import re
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import generation, memory
from ..db import get_session
from ..models import Adventure, Character, StateSnapshot, Summary, Turn, WorldEntry
from ..observations import (MAX_PER_PASSAGE, MAX_REMEMBER_TEXT, Observation, RememberOrigin,
                            branch_origins, valid_remembered)
from ..schemas import CanonCreate, CanonList, CanonOut, MemoryOut, SearchHit, StoryState, SummaryEdit, SummaryOut
from ..story import load_path, load_tree
from .world_simulation import router as world_simulation_router

router = APIRouter()
router.include_router(world_simulation_router)


async def _adv(session: AsyncSession, adventure_id: str) -> Adventure:
    adv = await session.get(Adventure, adventure_id)
    if not adv:
        raise HTTPException(404, "Adventure not found")
    return adv


@router.get("/adventures/{adventure_id}/canon", response_model=CanonList)
async def list_canon(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _adv(session, adventure_id)
    path = (await load_tree(session, adventure_id)).path_to(adv.head_id)
    return CanonList(head_id=adv.head_id, corrections=[CanonOut(anchor_id=m.id, **row)
                                                      for m in path for row in (m.canon or [])])


async def _branch_write(session: AsyncSession, adventure_id: str, expected_head: str, *, purpose: str):
    # Shares SQLite writer serialization with turn acceptance/finalization.
    await session.execute(text("BEGIN IMMEDIATE"))
    adv = await _adv(session, adventure_id)
    if adv.head_id != expected_head:
        raise HTTPException(409, "The active branch changed. Reopen the branch you want and try again.")
    if await session.scalar(select(Turn.id).where(Turn.active_slot == adventure_id)) is not None:
        raise HTTPException(409, f"Wait for the current reply to finish before changing {purpose}.")
    return (await load_tree(session, adventure_id)).path_to(adv.head_id)


@router.post("/adventures/{adventure_id}/canon", response_model=CanonOut, status_code=201)
async def add_canon(adventure_id: str, body: CanonCreate, session: AsyncSession = Depends(get_session)):
    path = await _branch_write(session, adventure_id, body.head_id, purpose="canon")
    passage = next((m for m in path if m.id == body.passage_id), None)
    if not path or passage is None:
        raise HTTPException(404, "That passage is not on the active branch.")
    head = path[-1]
    rows = head.canon or []
    if body.selected_text and body.selected_text not in passage.content:
        raise HTTPException(422, "The selected text no longer matches the passage. Reopen the correction.")
    excerpt = body.selected_text or passage.content[:480]
    if same := next((r for r in rows if r["text"] == body.text and r["excerpt"] == excerpt), None):
        return CanonOut(anchor_id=head.id, **same)
    if len(rows) >= 32:
        raise HTTPException(422, "This passage already anchors 32 corrections. Remove one in Details → Memory.")
    row = {"id": str(uuid4()), "text": body.text, "excerpt": excerpt}
    head.canon = rows + [row]
    await session.commit()
    return CanonOut(anchor_id=head.id, **row)


@router.delete("/adventures/{adventure_id}/canon/{correction_id}")
async def remove_canon(adventure_id: str, correction_id: str, head_id: str,
                       session: AsyncSession = Depends(get_session)):
    path = await _branch_write(session, adventure_id, head_id, purpose="canon")
    for message in reversed(path):
        rows = message.canon or []
        kept = [row for row in rows if row["id"] != correction_id]
        if len(kept) != len(rows):
            message.canon = kept
            await session.commit()
            return {"ok": True}
    raise HTTPException(404, "Correction not found on this branch.")


class RememberIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    head_id: str = Field(min_length=1, max_length=100)
    passage_id: str = Field(min_length=1, max_length=100)
    selected_text: str | None = Field(default=None, min_length=1, max_length=MAX_REMEMBER_TEXT)
    observation_detail: str | None = Field(default=None, min_length=1, max_length=MAX_REMEMBER_TEXT)

    @model_validator(mode='after')
    def exclusive_source(self):
        if self.selected_text is not None and self.observation_detail is not None:
            raise ValueError('Choose either a passage selection or a saved observation.')
        return self


@router.get("/adventures/{adventure_id}/remember")
async def list_remembered(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _adv(session, adventure_id)
    path = (await load_tree(session, adventure_id)).path_to(adv.head_id)
    return {"head_id": adv.head_id, "items": [pin.as_dict() for pin in valid_remembered(path)]}


@router.post("/adventures/{adventure_id}/remember", status_code=201)
async def add_remembered(adventure_id: str, body: RememberIn, session: AsyncSession = Depends(get_session)):
    path = await _branch_write(session, adventure_id, body.head_id, purpose="Remember")
    passage = next((node for node in path if node.id == body.passage_id), None)
    if passage is None:
        raise HTTPException(404, "That passage is not on the active branch.")
    origins = {node.id: origin for node, origin in branch_origins(path)}
    source = origins[passage.id]
    selected = body.selected_text is not None
    kind = 'observation' if body.observation_detail is not None else 'passage'
    if (detail := body.observation_detail) is not None:
        if not any(not row.get('remember') and row.get('origin') == source and row.get('detail') == detail
                   for row in (passage.observations or [])):
            raise HTTPException(404, "That observation is not saved at this passage.")
    elif (selection := body.selected_text) is not None:
        detail = selection.strip()
        if not detail or detail not in passage.content:
            raise HTTPException(422, "The selected text no longer matches the passage.")
    else:
        detail = passage.content
        if not detail.strip():
            raise HTTPException(422, "There is no text to remember in that passage.")
    pins = list(valid_remembered(path))
    for pin in pins:
        if (pin.passage.id, pin.mark.kind, pin.mark.selected, pin.text) == (passage.id, kind, selected, detail):
            return pin.as_dict()
    head = path[-1]
    origin = origins[head.id]
    rows = [row for row in (head.observations or []) if row.get('origin') == origin]
    if len(rows) >= MAX_PER_PASSAGE:
        raise HTTPException(422, "This passage has reached its memory limit. Remove a Remembered item or continue the story.")
    mark = RememberOrigin(id=str(uuid4()), source=source, kind=kind, selected=selected)
    stored = Observation(question="Remember", detail=detail[:MAX_REMEMBER_TEXT], origin=origin, remember=mark)
    head.observations = rows + [stored.model_dump()]
    await session.commit()
    return dict(id=mark.id, anchor_id=head.id, passage_id=passage.id, kind=kind,
                text=stored.detail, selected=selected)


@router.delete("/adventures/{adventure_id}/remember/{item_id}")
async def remove_remembered(adventure_id: str, item_id: str, head_id: str,
                            session: AsyncSession = Depends(get_session)):
    path = await _branch_write(session, adventure_id, head_id, purpose="Remember")
    for node in reversed(path):
        rows = node.observations or []
        kept = [row for row in rows if (row.get('remember') or {}).get('id') != item_id]
        if len(kept) != len(rows):
            node.observations = kept
            await session.commit()
            return {"ok": True}
    raise HTTPException(404, "Remembered item not found on this branch.")


@router.get("/adventures/{adventure_id}/memory", response_model=MemoryOut)
async def get_memory(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _adv(session, adventure_id)
    path = await load_path(session, adventure_id, adv.head_id)
    # Preview the context for a "continue" from the current head.
    chars = list((await session.execute(select(Character).where(Character.adventure_id == adventure_id))).scalars().all())
    world = list((await session.execute(select(WorldEntry).where(WorldEntry.adventure_id == adventure_id))).scalars().all())
    from ..context_budget import ContextBudgetError
    try:
        ctx = await memory.build_context(session, adv, path, chars, world)
    except ContextBudgetError as exc:
        raise HTTPException(422, str(exc)) from exc

    snap = ctx.snapshot
    summaries = []
    for s, a, b in memory.summary_chain(path, await memory.load_summaries(session, adventure_id)):
        summaries.append(
            SummaryOut(
                id=s.id, start_id=s.start_id, end_id=s.end_id, level=s.level, content=s.content,
                edited=s.edited, covered_count=b - a + 1, in_context=s.id in ctx.summaries_used,
            )
        )
    return MemoryOut(
        report=ctx.report,
        state=StoryState(**snap.state) if snap else None,
        state_message_id=snap.message_id if snap else None,
        state_source=snap.source if snap else None,
        summaries=summaries,
        prompt=ctx.messages,
        pending=memory.is_pending(adventure_id),
    )


class BranchStateOut(BaseModel):
    head_id: str | None
    state: StoryState | None
    state_message_id: str | None
    state_source: str | None
    pending: bool
    history_progress: tuple[int, int] | None = None


@router.get("/adventures/{adventure_id}/state", response_model=BranchStateOut, response_model_exclude_unset=True)
async def get_state(adventure_id: str, session: AsyncSession = Depends(get_session)):
    """Read-only: the tracked snapshot on the selected branch, without assembling a prompt.

    The experience workspaces poll this after every turn, so it must stay cheap:
    no context build, recall, summaries or provider work — just the nearest saved
    snapshot on the selected ancestry (the same snapshot GET /memory reports)."""
    adv = await _adv(session, adventure_id)
    path = await load_path(session, adventure_id, adv.head_id)
    snap = await memory.nearest_snapshot(session, adventure_id, path)
    if adv.track_state:
        cast = await session.scalars(select(Character).where(Character.adventure_id == adventure_id))
        snap = memory.scene_snapshot(adv, path, memory.visible_characters(list(cast), path), snap)
    job = snap.state.get("_history") if snap else None
    result = BranchStateOut(
        head_id=adv.head_id,
        state=StoryState(**snap.state) if snap else None,
        state_message_id=snap.message_id if snap else None,
        state_source=snap.source if snap else None,
        pending=memory.is_pending(adventure_id),
    )
    if isinstance(job, dict) and all(type(job.get(k)) is int for k in ("cursor", "end")):
        result.history_progress = (job["cursor"], job["end"])
    return result


@router.put("/adventures/{adventure_id}/state", response_model=StoryState)
async def put_state(adventure_id: str, body: StoryState, session: AsyncSession = Depends(get_session)):
    """Your edit becomes the state as of the current head; later turns build on it."""
    adv = await _adv(session, adventure_id)
    if not adv.head_id:
        raise HTTPException(409, "Start the story first — state is attached to a story passage.")
    state = memory.normalize_state(body.model_dump())
    # The editor does not show the backfill marker; keep it from the state being edited
    # so an edit never re-reads (and re-adds) the earlier story.
    tree = await load_tree(session, adventure_id)
    snap = await memory.nearest_snapshot(session, adventure_id, tree.path_to(adv.head_id))
    if snap is not None and (snap.state or {}).get("backfilled"):
        state["backfilled"] = True
    session.add(StateSnapshot(adventure_id=adventure_id, message_id=adv.head_id, state=state, source="user"))
    await session.commit()
    return StoryState(**state)


@router.patch("/adventures/{adventure_id}/summaries/{summary_id}", response_model=SummaryOut)
async def edit_summary(adventure_id: str, summary_id: str, body: SummaryEdit, session: AsyncSession = Depends(get_session)):
    s = await session.get(Summary, summary_id)
    if not s or s.adventure_id != adventure_id:
        raise HTTPException(404, "Summary not found")
    if not body.content.strip():
        raise HTTPException(422, "Summary can't be empty — delete it instead.")
    s.content = body.content.strip()
    s.edited = True
    await session.commit()
    return SummaryOut(id=s.id, start_id=s.start_id, end_id=s.end_id, level=s.level, content=s.content, edited=True,
                      covered_count=len(s.covered_ids or []))


@router.delete("/adventures/{adventure_id}/summaries/{summary_id}")
async def delete_summary(adventure_id: str, summary_id: str, session: AsyncSession = Depends(get_session)):
    """Deleting a merged summary falls back to its parts; deleting a base
    summary lets the next memory update re-summarise that stretch."""
    s = await session.get(Summary, summary_id)
    if not s or s.adventure_id != adventure_id:
        raise HTTPException(404, "Summary not found")
    await session.delete(s)
    await session.commit()
    return {"ok": True}


@router.post("/adventures/{adventure_id}/memory/refresh")
async def refresh_memory(adventure_id: str, session: AsyncSession = Depends(get_session), background: bool = False):
    """The reader uses interruptible background work. Synchronous callers can wait."""
    await _adv(session, adventure_id)
    if generation.is_busy(adventure_id):
        raise HTTPException(409, "Wait for the current generation to finish.")
    if background:
        if not memory.is_pending(adventure_id):
            memory.schedule_update(adventure_id)
        return {"pending": True}
    await memory.wait_idle()
    try:
        result = await memory.update_memory(adventure_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Memory update failed: {exc}") from exc
    return result


@router.get("/adventures/{adventure_id}/search", response_model=list[SearchHit])
async def search(adventure_id: str, q: str, session: AsyncSession = Depends(get_session)):
    adv = await _adv(session, adventure_id)
    terms = [t for t in re.findall(r"[\w'\-]+", q) if len(t) > 1][:10]
    if not terms:
        return []
    fts = " ".join(f'"{t}"*' if i == len(terms) - 1 else f'"{t}"' for i, t in enumerate(terms))
    rows = await session.execute(
        text(
            "SELECT message_id, snippet(messages_fts, 0, '«', '»', '…', 14) FROM messages_fts "
            "WHERE messages_fts MATCH :q AND adventure_id = :a ORDER BY bm25(messages_fts) LIMIT 40"
        ),
        {"q": fts, "a": adventure_id},
    )
    hits = rows.all()
    tree = await load_tree(session, adventure_id)
    on_path = {m.id for m in tree.path_to(adv.head_id)}
    out = []
    for mid, snip in hits:
        m = tree.by_id.get(mid)
        if m:
            out.append(SearchHit(message_id=mid, role=m.role, snippet=snip, on_path=mid in on_path))
    return out
