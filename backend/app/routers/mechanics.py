"""Explicit local authoring/test controls. Source is never enabled by import/save."""
import re
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import experiences, mechanics, narrative_status, turns
from ..db import get_session
from ..models import Adventure, Message, Turn
from ..schemas import StoryOut
from ..story import StoryTree, load_tree, story_out

router = APIRouter()
BASE = "/adventures/{adventure_id}/mechanics"
RPG = BASE + "/rpg"

_SETUP_FIELDS = ("description", "plot_essentials", "system_prompt", "authors_note")
_AUTHORED_RULES = re.compile(
    r"\b(?:house rules|game rules|ruleset|roll (?:a |an )?(?:d\d+|dice|\d+d\d+)|"
    r"(?:do not|don't|never) (?:use|add|track) (?:rpg |game )?(?:mechanics|inventory|stats|resources)|"
    r"(?:use|follow|apply|keep) (?:the )?(?:custom|authored|rpg|game) mechanics)\b|\bmechanics\s*:", re.I)


class ScriptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    phase: Literal["input", "context", "output"]
    source: str = Field(max_length=mechanics.MAX_SOURCE)


class ScriptUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    phase: Literal["input", "context", "output"] | None = None
    source: str | None = Field(default=None, max_length=mechanics.MAX_SOURCE)
    enabled: bool | None = None
    consent: bool = False


class ScriptTest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="Test input.", max_length=mechanics.MAX_TEXT)


class PassageSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["passage"]
    message_id: str = Field(min_length=1, max_length=128)
    quote: str = Field(min_length=1, max_length=600)


class SetupSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["setup"]
    field: Literal["description", "plot_essentials", "system_prompt", "authors_note"]
    quote: str = Field(min_length=1, max_length=600)


RpgSource = Annotated[PassageSource | SetupSource, Field(discriminator="kind")]


class RpgResource(BaseModel):
    name: str
    quantity: int
    initial_quantity: int
    source: RpgSource
    initialized_message_id: str
    updated_message_id: str


class RpgView(BaseModel):
    head_id: str | None
    revision: str
    availability: Literal["available", "initialized", "authored", "not_rpg"]
    resource: RpgResource | None


class RpgChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_head: str | None = Field(max_length=128)
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class RpgInitialize(RpgChange):
    operation: Literal["initialize"]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80,
                                          pattern=r"^[^\r\n]+$")]
    quantity: int = Field(strict=True, ge=0, le=1_000_000)
    source: RpgSource


class RpgSpend(RpgChange):
    operation: Literal["spend"]
    amount: int = Field(strict=True, gt=0, le=1_000_000)


class RpgResult(BaseModel):
    story: StoryOut
    rpg: RpgView


async def _adventure(session, adventure_id, *, write=False):
    if write:
        # Configuration changes cannot race a claimed durable turn.
        await session.execute(text("BEGIN IMMEDIATE"))
    adv = await session.get(Adventure, adventure_id)
    if adv is None:
        raise HTTPException(404, "Adventure not found")
    if write and (await session.execute(select(Turn.id).where(Turn.active_slot == adventure_id))).first():
        raise HTTPException(409, "Stop the active turn before changing mechanics")
    return adv


async def _rpg_view(session, adv, tree, path) -> RpgView:
    resource, has_scripted = await mechanics.rpg_branch(session, adv, tree)
    setup = {field: getattr(adv, field) or "" for field in _SETUP_FIELDS}
    if adv.effective_experience != "rpg_adventure":
        availability = "not_rpg"
    elif (has_scripted or await mechanics.scripts_for(session, adv.id)
          or any(next(narrative_status.status_blocks(value), None) is not None
                 for value in setup.values())
          or experiences.recommend(**setup) == "rpg_adventure"
          or any(_AUTHORED_RULES.search(value) for value in setup.values())
          or any(next(narrative_status.status_blocks(node.content), None) is not None
                 or _AUTHORED_RULES.search(node.content)
                 for node in path if node.role == "ai" or node.action_type == "story")):
        availability = "authored"
    else:
        availability = "initialized" if resource is not None else "available"
    revision = turns.payload_hash(adv.id, "rpg_revision", {
        "head": adv.head_id,
        # Match SQLite's naive timestamp on immediate write response/readback.
        "updated_at": adv.updated_at.replace(tzinfo=None).isoformat(),
        "ancestry": [turns.anchor(node, include_remember=False) for node in path],
        "availability": availability,
        "resource": resource,
    })
    return RpgView(head_id=adv.head_id, revision=revision, availability=availability, resource=resource)


@router.get(RPG, response_model=RpgView)
async def get_rpg(adventure_id: str, session: AsyncSession = Depends(get_session)):
    await session.execute(text("BEGIN"))
    adv = await _adventure(session, adventure_id)
    tree = await load_tree(session, adventure_id)
    return await _rpg_view(session, adv, tree, tree.path_to(adv.head_id))


@router.post(RPG, response_model=RpgResult)
async def change_rpg(adventure_id: str, body: Annotated[RpgInitialize | RpgSpend, Field(discriminator="operation")],
                     session: AsyncSession = Depends(get_session)):
    # Head/lease and same-head revision checks happen after acquiring the write
    # lock, with the event, ledger snapshot and new head committed together.
    adv = await _adventure(session, adventure_id, write=True)
    if adv.head_id != body.expected_head:
        raise HTTPException(409, "The RPG branch changed. Reload its resource state before trying again.")
    tree = await load_tree(session, adventure_id)
    path = tree.path_to(adv.head_id)
    view = await _rpg_view(session, adv, tree, path)
    if view.revision != body.expected_revision:
        raise HTTPException(409, "The RPG branch changed. Reload its resource state before trying again.")
    if view.availability in ("authored", "not_rpg"):
        raise HTTPException(409, "This branch does not admit fallback RPG mechanics.")

    message_id = str(uuid.uuid4())
    if isinstance(body, RpgInitialize):
        if view.resource is not None:
            raise HTTPException(409, "A resource is already initialized on this branch.")
        source = body.source
        if isinstance(source, PassageSource):
            evidence = next((node.content for node in path if node.id == source.message_id
                             and (node.role == "ai" or node.action_type == "story")), "")
        else:
            evidence = getattr(adv, source.field) or ""
        if source.quote not in evidence or not re.search(
                rf"(?<!\w){re.escape(body.name)}(?!\w)", source.quote, re.I):
            raise HTTPException(422, "Quote the named resource exactly from saved setup or the selected story branch.")
        resource = RpgResource(name=body.name, quantity=body.quantity, initial_quantity=body.quantity,
                               source=source, initialized_message_id=message_id, updated_message_id=message_id)
        content = f"RPG resource initialized: {resource.name} — {resource.quantity} (player confirmed)."
    else:
        if view.resource is None:
            raise HTTPException(409, "Initialize a resource on this branch before spending it.")
        if body.amount > view.resource.quantity:
            raise HTTPException(422, "Not enough of the recorded resource remains.")
        resource = view.resource.model_copy(update={"quantity": view.resource.quantity - body.amount,
                                                    "updated_message_id": message_id})
        content = f"RPG resource spent: {body.amount} {resource.name} — {resource.quantity} remaining."

    # A user/continue node is a standalone, no-inference event; /actions
    # Continue itself never writes a user node. The text is not the ledger.
    message = Message(id=message_id, adventure_id=adventure_id, parent_id=adv.head_id,
                      role="user", action_type="continue", content=content,
                      seq=path[-1].seq + 1 if path else 0)
    session.add(message)
    await session.flush()
    mechanics.save_rpg_resource(session, adventure_id, path, message, resource.model_dump())
    adv.head_id, adv.updated_at = message_id, turns.now()
    tree = StoryTree([*tree.by_id.values(), message])
    new_view = await _rpg_view(session, adv, tree, [*path, message])
    story = story_out(adv, tree)
    await session.commit()
    return RpgResult(story=story, rpg=new_view)


async def _script(session, adventure_id, script_id):
    script = await session.get(mechanics.MechanicsScript, script_id)
    if script is None or script.adventure_id != adventure_id:
        raise HTTPException(404, "Script not found")
    return script


@router.get(BASE)
async def list_scripts(adventure_id: str, session: AsyncSession = Depends(get_session)):
    adv = await _adventure(session, adventure_id)
    return {"scripts": [mechanics.script_public(s) for s in await mechanics.scripts_for(session, adventure_id)],
            **(await mechanics.branch_view(session, adventure_id, adv.head_id)),
            "runtime": "quickjs-emscripten 0.32.0 (WASM subprocess)",
            "limits": {"cpu_ms": 100, "process_seconds": 2, "guest_heap_mib": 16,
                       "source_bytes": mechanics.MAX_SOURCE, "state_bytes": mechanics.MAX_STATE}}


@router.post(BASE)
async def create_script(adventure_id: str, body: ScriptCreate, session: AsyncSession = Depends(get_session)):
    await _adventure(session, adventure_id, write=True)
    if len(await mechanics.scripts_for(session, adventure_id)) >= 8:
        raise HTTPException(422, "At most eight scripts per adventure")
    if len(body.source.encode()) > mechanics.MAX_SOURCE:
        raise HTTPException(422, "Source exceeds 32KiB")
    script = mechanics.MechanicsScript(adventure_id=adventure_id, **body.model_dump(), enabled=False)
    session.add(script)
    await session.commit()
    return mechanics.script_public(script)


@router.patch(BASE + "/{script_id}")
async def update_script(adventure_id: str, script_id: str, body: ScriptUpdate, session: AsyncSession = Depends(get_session)):
    await _adventure(session, adventure_id, write=True)
    script = await _script(session, adventure_id, script_id)
    if body.enabled is True and not body.consent:
        raise HTTPException(422, "Enabling requires explicit consent=true")
    if body.source is not None and len(body.source.encode()) > mechanics.MAX_SOURCE:
        raise HTTPException(422, "Source exceeds 32KiB")
    for name in ("name", "phase", "source", "enabled"):
        if getattr(body, name) is not None:
            setattr(script, name, getattr(body, name))
    if body.source is not None or body.phase is not None:
        script.enabled = False  # source changes always require a separate enable action
    await session.commit()
    return mechanics.script_public(script)


@router.delete(BASE + "/{script_id}")
async def delete_script(adventure_id: str, script_id: str, session: AsyncSession = Depends(get_session)):
    await _adventure(session, adventure_id, write=True)
    await session.delete(await _script(session, adventure_id, script_id))
    await session.commit()
    return {"ok": True}


@router.post(BASE + "/{script_id}/test")
async def test_script(adventure_id: str, script_id: str, body: ScriptTest, session: AsyncSession = Depends(get_session)):
    adv = await _adventure(session, adventure_id)
    script = await _script(session, adventure_id, script_id)
    view = await mechanics.branch_view(session, adventure_id, adv.head_id)
    source, phase, state = script.source, script.phase, view["state"].get(script.key, {})
    await session.rollback()  # do not hold a DB transaction while running guest code
    try:
        return {**(await mechanics.execute(source, phase=phase, text=body.text, state=state,
                                          seed=f"test:{adventure_id}:{script_id}")), "committed": False}
    except mechanics.MechanicsError as exc:
        raise HTTPException(422, str(exc)) from exc
