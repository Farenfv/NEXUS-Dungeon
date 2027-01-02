import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import experiences, generation, mechanics, memory, narrative_status, turns
from ..db import get_session
from ..models import CHARACTER_FIELDS, Adventure, Character, Message, WorldEntry
from ..schemas import (
    ActionIn,
    AdventureCreate,
    AdventureOut,
    AdventureUpdate,
    MessageEdit,
    MessageOut,
    SelectNode,
    StoryOut,
    TurnOut,
)
from ..story import StoryTree, load_tree, redo_target, story_out, undo_target

router = APIRouter()


def _touch(adv: Adventure) -> None:
    adv.updated_at = datetime.now(timezone.utc)


async def _get_adv(session: AsyncSession, adventure_id: str) -> Adventure:
    adv = await session.get(Adventure, adventure_id)
    if not adv:
        raise HTTPException(404, "Adventure not found")
    return adv


async def _lore(session: AsyncSession, adventure_id: str) -> tuple[list[Character], list[WorldEntry]]:
    chars = (await session.execute(select(Character).where(Character.adventure_id == adventure_id))).scalars().all()
    world = (await session.execute(select(WorldEntry).where(WorldEntry.adventure_id == adventure_id))).scalars().all()
    return list(chars), list(world)


def _ensure_idle(adventure_id: str) -> None:
    if generation.is_busy(adventure_id):
        raise HTTPException(409, "Already generating for this adventure — stop it first.")


async def _start_generation(
    session: AsyncSession,
    adv: Adventure,
    tree: StoryTree,
    parent_id: str | None,
    model_override: str | None,
    preamble: dict | None = None,
    *,
    key: str | None = None,
    digest: str,
    operation: str,
    user: Message | None = None,
):
    model = await generation.resolve_model(model_override, adv)
    if not model:
        raise HTTPException(503, "No usable narrator found. Open the launcher’s Models tab, refresh Ollama or install a narrator, then retry.")
    path = tree.path_to(parent_id)
    if user is not None:
        path = path + [user]
    chars, world = await _lore(session, adv.id)
    try:
        replaced = tree.by_id.get(adv.head_id) if operation == "retry" and adv.head_id != parent_id else None
        if replaced is not None and replaced.canon:
            ctx = await memory.build_context(session, adv, path, chars, world, retry_canon=replaced.canon, inspect_context=False)
        else:
            ctx = await memory.build_context(session, adv, path, chars, world, inspect_context=False)
    except ValueError as exc:
        # Late-bound on purpose: the context-budget module is independently
        # deployable and may not exist in older installations.
        if any(cls.__name__ == "ContextBudgetError" for cls in type(exc).__mro__):
            raise HTTPException(422, str(exc)) from exc
        raise
    from ..continuity import repetition_reference, story_counts
    repetition = repetition_reference(path, replaced.content if replaced and replaced.role == "ai" else "")
    counts = story_counts(path[-1] if path else None)
    parent_seq = path[-1].seq if path else -1
    aid, expected_head = adv.id, adv.head_id
    temperature, max_tokens, context_tokens = adv.temperature, adv.max_tokens, adv.context_tokens
    anchors = [turns.anchor(msg) for msg in tree.path_to(expected_head)]
    # Release the preflight read transaction; only claim() may commit actions.
    await session.rollback()
    turn, accepted = await turns.claim(aid, key, digest, operation, expected_head, anchors,
                                       parent_id, parent_seq if user is None else parent_seq - 1, user)
    if not accepted:
        return turns.replay(turn)
    if turn.user_message_id:
        preamble = {"type": "user_message", "message_id": turn.user_message_id,
                    "request_id": turn.request_id, "turn_id": turn.id}
    return generation.stream_generation(
        aid, turn.parent_id, turn.parent_seq, ctx.messages, model, temperature, max_tokens,
        context_tokens, preamble, turn_id=turn.id, request_id=turn.request_id, repetition=repetition, counts=counts
    )


# ---------------------------------------------------------------- models


@router.get("/models")
async def get_models():
    adapter = generation.get_adapter()
    available = await adapter.is_available()
    models = await adapter.list_models() if available else []
    return {"adapter": adapter.name, "available": available, "models": models}


# ---------------------------------------------------------------- adventures


async def create_adventure_record(session: AsyncSession, body: AdventureCreate, *,
                                  recommendation: experiences.Experience | None = None) -> Adventure:
    data = body.model_dump(exclude={"opening"})
    data.update(mode=experiences.initial_mode(body.mode, body.experience, recommendation),
                recommended_experience=recommendation,
                experience_base_mode=body.mode if body.experience is not None else None)
    adv = Adventure(**data)
    session.add(adv)
    await session.flush()
    if body.opening.strip():
        opening = Message(
            adventure_id=adv.id, parent_id=None, role="ai", action_type="opening", content=body.opening.strip(), seq=0
        )
        session.add(opening)
        await session.flush()
        adv.head_id = opening.id
    return adv


@router.post("/adventures", response_model=AdventureOut)
async def create_adventure(body: AdventureCreate, session: AsyncSession = Depends(get_session)):
    adv = await create_adventure_record(session, body, recommendation=experiences.recommend_setup(body))
    await session.commit()
    await session.refresh(adv)
    return adv


@router.get("/adventures", response_model=list[AdventureOut])
async def list_adventures(session: AsyncSession = Depends(get_session)):
    result = await session.execute(select(Adventure).order_by(Adventure.updated_at.desc()))
    return result.scalars().all()


@router.get("/adventures/{adventure_id}", response_model=AdventureOut)
async def get_adventure(adventure_id: str, session: AsyncSession = Depends(get_session)):
    return await _get_adv(session, adventure_id)


@router.patch("/adventures/{adventure_id}", response_model=AdventureOut)
async def update_adventure(adventure_id: str, body: AdventureUpdate, session: AsyncSession = Depends(get_session)):
    adv = await _get_adv(session, adventure_id)
    experiences.update_choice(adv, choice_supplied="experience" in body.model_fields_set,
                              choice=body.experience, legacy_mode=body.mode)
    for k, v in body.model_dump(exclude_unset=True, exclude={"mode", "experience"}).items():
        if v is not None:
            setattr(adv, k, v)
    _touch(adv)
    await session.commit()
    await session.refresh(adv)
    return adv


@router.delete("/adventures/{adventure_id}")
async def delete_adventure(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _get_adv(session, adventure_id)
    generation.cancel(adventure_id)
    await session.delete(adv)
    await session.commit()
    import shutil

    from ..images import IMAGE_DIR

    shutil.rmtree(IMAGE_DIR / adventure_id, ignore_errors=True)
    return {"ok": True}


@router.post("/adventures/{adventure_id}/fork", response_model=AdventureOut)
async def fork_adventure(adventure_id: str, session: AsyncSession = Depends(get_session)):
    """Copy the active branch (plus settings, characters, world) into a new adventure."""
    src = await _get_adv(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    chars, world = await _lore(session, adventure_id)
    copy_fields = ("mode", "model_name", "system_prompt", "description", "plot_essentials", "authors_note", "temperature",
                   "max_tokens", "context_tokens", "track_state", "auto_summarize", "content_rating", "image_style",
                   "auto_illustrate_every", "experience", "recommended_experience", "experience_base_mode")
    dst = Adventure(title=f"{src.title} (fork)", **{f: getattr(src, f) for f in copy_fields})
    session.add(dst)
    await session.flush()
    prev = None
    src_path = tree.path_to(src.head_id)
    id_map: dict[str, str] = {}
    for m in src_path:
        n = Message(adventure_id=dst.id, parent_id=prev, role=m.role, action_type=m.action_type, content=m.content, seq=m.seq,
                    canon=m.canon, observations=m.observations)
        session.add(n)
        await session.flush()
        id_map[m.id] = n.id
        prev = n.id
    dst.head_id = prev
    # Carry memory over: summaries on this branch and the current state.
    for s_ in memory.summary_chain(src_path, await memory.load_summaries(session, adventure_id)):
        sm = s_[0]
        session.add(memory.Summary(adventure_id=dst.id, start_id=id_map[sm.start_id], end_id=id_map[sm.end_id],
                                   covered_ids=[id_map[c] for c in sm.covered_ids or [] if c in id_map],
                                   level=sm.level, content=sm.content, edited=sm.edited))
    snap = await memory.nearest_snapshot(session, adventure_id, src_path)
    if snap:
        session.add(memory.StateSnapshot(adventure_id=dst.id, message_id=id_map[snap.message_id],
                                         state=snap.state, source=snap.source))
    for c in chars:
        seen = [id_map[i] for i in (c.seen_in or []) if i in id_map]
        if c.auto_created and c.seen_in and not seen:
            continue  # introduced only on another branch
        session.add(Character(adventure_id=dst.id, seen_in=seen or None, **{f: getattr(c, f) for f in CHARACTER_FIELDS}))
    for w in world:
        session.add(WorldEntry(adventure_id=dst.id, name=w.name, kind=w.kind, content=w.content, keywords=w.keywords, always_on=w.always_on))
    await mechanics.copy_adventure(session, src.id, dst.id, id_map)
    await session.commit()
    await session.refresh(dst)
    return dst


# ---------------------------------------------------------------- story


@router.get("/adventures/{adventure_id}/status", response_model=narrative_status.StatusView)
async def get_status(adventure_id: str, message_id: str | None = None,
                     session: AsyncSession = Depends(get_session)):
    # SQLite's legacy transaction mode doesn't begin a snapshot for SELECTs.
    # Read the head, passage content and deterministic ledger from one revision.
    await session.execute(text("BEGIN"))
    adv = await _get_adv(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    path = tree.path_to(adv.head_id)
    if message_id is not None:
        index = next((i for i, node in enumerate(path) if node.id == message_id), None)
        if index is None:
            raise HTTPException(404, "Passage is not on the selected branch")
        path = path[:index + 1]
    as_of = path[-1].id if path else None
    scripted = await mechanics.branch_view(session, adventure_id, as_of)
    scripted["enabled"] = any(script.enabled for script in await mechanics.scripts_for(session, adventure_id))
    narrative = narrative_status.project(path)
    has_narrative = bool(narrative.history)
    has_scripted = bool(scripted["enabled"] or scripted["snapshot_message_id"])
    approach = "hybrid" if has_narrative and has_scripted else (
        "narrative" if has_narrative else "scripted" if has_scripted else "none")
    return {"head_id": adv.head_id, "as_of_id": as_of, "approach": approach,
            "narrative": narrative, "scripted": scripted}


@router.get("/adventures/{adventure_id}/story", response_model=StoryOut)
async def get_story(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _get_adv(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    result = story_out(adv, tree)
    await memory.prepare_story(session, adv, tree.path_to(adv.head_id))
    return result


@router.get("/adventures/{adventure_id}/messages", response_model=list[MessageOut])
async def list_messages(adventure_id: str, session: AsyncSession = Depends(get_session)):
    """Active branch only (Phase 1 compatibility)."""
    adv = await _get_adv(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    return tree.path_to(adv.head_id)


@router.post("/adventures/{adventure_id}/actions")
async def post_action(adventure_id: str, body: ActionIn, session: AsyncSession = Depends(get_session),
                      idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    key = turns.request_key(idempotency_key, body.request_id)
    payload = body.model_dump(exclude={"request_id", "expected_head"})
    anchored = "expected_head" in body.model_fields_set
    if anchored:
        payload["expected_head"] = body.expected_head
    digest = turns.payload_hash(adventure_id, "action", payload)
    duplicate = await turns.existing(session, adventure_id, key, digest)
    if duplicate is not None:
        return turns.replay(duplicate)
    if generation.is_busy(adventure_id) and key is not None:
        # Another coroutine can claim between lookup's DB await and the
        # in-memory busy check. Re-read before rejecting an identical ID.
        await session.rollback()
        duplicate = await turns.existing(session, adventure_id, key, digest)
        if duplicate is not None:
            return turns.replay(duplicate)
    adv = await _get_adv(session, adventure_id)
    _ensure_idle(adventure_id)
    # Replays always return their original result. New orders must match the
    # branch the player saw, and claim() rechecks the head and ancestry atomically.
    if anchored and adv.head_id != body.expected_head:
        raise HTTPException(422, "The active branch changed. Reopen the branch you want before issuing the order again.")
    if body.action_type != "continue" and not body.content.strip():
        raise HTTPException(422, "Action text is empty.")
    tree = await load_tree(session, adventure_id)
    user = None
    if body.action_type != "continue":
        head = tree.by_id.get(adv.head_id) if adv.head_id else None
        user = Message(id=str(uuid.uuid4()), adventure_id=adventure_id, parent_id=adv.head_id,
                       role="user", action_type=body.action_type, content=body.content.strip(),
                       seq=head.seq + 1 if head else 0, created_at=datetime.now(timezone.utc))
    return await _start_generation(session, adv, tree, adv.head_id, body.model_name,
                                   key=key, digest=digest, operation="action", user=user)


@router.post("/adventures/{adventure_id}/retry")
async def retry(adventure_id: str, session: AsyncSession = Depends(get_session),
                idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    """Alternative AI sibling; identical request IDs replay the original turn."""
    adv = await _get_adv(session, adventure_id)
    key = turns.request_key(idempotency_key)
    digest = turns.payload_hash(adventure_id, "retry", {})
    duplicate = await turns.existing(session, adventure_id, key, digest)
    if duplicate is not None:
        return turns.replay(duplicate)
    if generation.is_busy(adventure_id) and key is not None:
        # Another coroutine can claim between lookup's DB await and the
        # in-memory busy check. Re-read before rejecting an identical ID.
        await session.rollback()
        duplicate = await turns.existing(session, adventure_id, key, digest)
        if duplicate is not None:
            return turns.replay(duplicate)
    _ensure_idle(adventure_id)
    tree = await load_tree(session, adventure_id)
    head = tree.by_id.get(adv.head_id) if adv.head_id else None
    parent_id = head.parent_id if (head is not None and head.role == "ai") else adv.head_id
    return await _start_generation(session, adv, tree, parent_id, None, key=key, digest=digest, operation="retry")


@router.get("/adventures/{adventure_id}/turns")
async def turn_status(adventure_id: str, session: AsyncSession = Depends(get_session)):
    await _get_adv(session, adventure_id)
    latest = (await session.execute(select(turns.Turn).where(turns.Turn.adventure_id == adventure_id)
                                    .order_by(turns.Turn.created_at.desc()).limit(1))).scalar_one_or_none()
    active = (await session.execute(select(turns.Turn).where(turns.Turn.active_slot == adventure_id))).scalar_one_or_none()
    return {"active": turns.public(active) if active else None, "latest": turns.public(latest) if latest else None}


@router.get("/adventures/{adventure_id}/turns/by-request/{request_id}", response_model=TurnOut)
async def get_turn_request(adventure_id: str, request_id: str, session: AsyncSession = Depends(get_session)):
    await _get_adv(session, adventure_id)
    turn = await turns.find(session, adventure_id, request_id, request_only=True)
    if turn is None:
        raise HTTPException(404, "Turn not found")
    return turns.public(turn)


@router.get("/adventures/{adventure_id}/turns/{identifier}", response_model=TurnOut)
async def get_turn(adventure_id: str, identifier: str, session: AsyncSession = Depends(get_session)):
    await _get_adv(session, adventure_id)
    turn = await turns.find(session, adventure_id, identifier)
    if turn is None:
        raise HTTPException(404, "Turn not found")
    return turns.public(turn)


@router.post("/adventures/{adventure_id}/stop")
async def stop(adventure_id: str):
    return {"stopped": generation.cancel(adventure_id)}


async def _set_head(session: AsyncSession, adv: Adventure, head_id: str | None) -> StoryOut:
    _ensure_idle(adv.id)
    adv.head_id = head_id
    _touch(adv)
    await session.commit()
    return story_out(adv, await load_tree(session, adv.id))


@router.post("/adventures/{adventure_id}/undo", response_model=StoryOut)
async def undo(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _get_adv(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    return await _set_head(session, adv, undo_target(tree, adv.head_id))


@router.post("/adventures/{adventure_id}/redo", response_model=StoryOut)
async def redo(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _get_adv(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    return await _set_head(session, adv, redo_target(tree, adv.head_id))


@router.post("/adventures/{adventure_id}/select", response_model=StoryOut)
async def select_branch(adventure_id: str, body: SelectNode, session: AsyncSession = Depends(get_session)):
    """Switch to the branch containing `message_id` (continuing to that
    branch's most recent leaf)."""
    adv = await _get_adv(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    if body.message_id not in tree.by_id:
        raise HTTPException(404, "Message not found in this adventure")
    return await _set_head(session, adv, tree.latest_leaf(body.message_id))


@router.patch("/adventures/{adventure_id}/messages/{message_id}", response_model=StoryOut)
async def edit_message(adventure_id: str, message_id: str, body: MessageEdit, session: AsyncSession = Depends(get_session)):
    adv = await _get_adv(session, adventure_id)
    _ensure_idle(adventure_id)
    msg = await session.get(Message, message_id)
    if not msg or msg.adventure_id != adventure_id:
        raise HTTPException(404, "Message not found")
    if not body.content.strip():
        raise HTTPException(422, "Content cannot be empty — use delete instead.")
    tree = await load_tree(session, adventure_id)
    revised = body.content.strip()
    if revised == msg.content:
        return story_out(adv, tree)
    msg.content = revised
    # State is cumulative: changing a passage invalidates automatic state on
    # every descendant, including alternate continuations of this passage.
    affected = {msg.id}
    stack = [msg.id]
    while stack:
        for child in tree.children.get(stack.pop(), []):
            if child.id not in affected:
                affected.add(child.id)
                stack.append(child.id)
    await memory.invalidate(session, adventure_id, {msg.id}, revised_state_ids=affected)
    _touch(adv)
    await session.commit()
    if affected.intersection(m.id for m in tree.path_to(adv.head_id)):
        memory.schedule_update(adventure_id)
    return story_out(adv, tree)


@router.delete("/adventures/{adventure_id}/messages/{message_id}", response_model=StoryOut)
async def delete_message(adventure_id: str, message_id: str, session: AsyncSession = Depends(get_session)):
    """Erase a message and everything after it on every branch below it."""
    adv = await _get_adv(session, adventure_id)
    _ensure_idle(adventure_id)
    tree = await load_tree(session, adventure_id)
    target = tree.by_id.get(message_id)
    if not target:
        raise HTTPException(404, "Message not found")
    doomed: list[str] = []
    stack = [message_id]
    while stack:
        cur = stack.pop()
        doomed.append(cur)
        stack.extend(c.id for c in tree.children.get(cur, []))
    if adv.head_id in doomed:
        # Fall back to a surviving sibling branch, else the parent.
        survivors = [s for s in tree.siblings(target) if s.id != message_id]
        adv.head_id = tree.latest_leaf(survivors[-1].id) if survivors else target.parent_id
    for mid in doomed:
        await session.delete(tree.by_id[mid])
    await memory.invalidate(session, adventure_id, set(doomed))
    _touch(adv)
    await session.commit()
    return story_out(adv, await load_tree(session, adventure_id))
