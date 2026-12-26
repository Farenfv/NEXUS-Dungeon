"""Explicit branch-local resource economy. It never invokes the narrator."""
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import mechanics, narrative_status, turns
from ..db import get_session
from ..models import Adventure, Message, Turn, WorldEntry
from ..schemas import StoryOut
from ..story import StoryTree, load_tree, story_out

router = APIRouter()
PATH = '/adventures/{adventure_id}/world/simulation'
MAX_STOCK = 1_000_000_000
MAX_HOURS = 168
SETUP_FIELDS = ('description', 'plot_essentials', 'system_prompt', 'authors_note')
RULES_HEADING = re.compile(r'^\s*(?:#{1,6}[ \t]+)?(?:house rules|game rules|world rules|economy rules|resource rules|ruleset)\s*(?::|$)', re.I | re.M)
STALE = 'The active world branch changed. Refresh the dashboard before submitting again.'


class StrictBody(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Resource(StrictBody):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    quantity: int = Field(strict=True, ge=0, le=MAX_STOCK)
    per_hour: int = Field(strict=True, ge=-1_000_000, le=1_000_000)

    @field_validator('name')
    @classmethod
    def single_line(cls, value: str) -> str:
        if len(value.splitlines()) != 1 or any(not c.isprintable() for c in value):
            raise ValueError('Use a single printable resource name.')
        return value


class Change(StrictBody):
    expected_head: str | None = Field(max_length=128)
    expected_revision: str = Field(pattern=r'^[0-9a-f]{64}$')


class Configure(Change):
    operation: Literal['configure']
    confirm_rules: Literal[True]
    resources: list[Resource] = Field(min_length=1, max_length=12)

    @field_validator('confirm_rules', mode='before')
    @classmethod
    def explicit_confirmation(cls, value: object) -> object:
        if value is not True:
            raise ValueError('Confirm that these rules agree with the saved setting.')
        return value


class Advance(Change):
    operation: Literal['advance']
    hours: int = Field(strict=True, ge=1, le=MAX_HOURS)


class Delta(BaseModel):
    name: str
    before: int
    after: int


class AdvanceRecord(BaseModel):
    hours: int
    elapsed_hours: int
    changes: list[Delta]


class HistoryEntry(AdvanceRecord):
    message_id: str


class Economy(BaseModel):
    resources: list[Resource] = Field(default_factory=list)
    elapsed_hours: int = 0
    advance: AdvanceRecord | None = None


class SimulationView(BaseModel):
    head_id: str | None
    revision: str
    availability: Literal['available', 'configured', 'authored', 'not_world']
    resources: list[Resource]
    elapsed_hours: int
    history: list[HistoryEntry]


class SimulationResult(BaseModel):
    story: StoryOut
    simulation: SimulationView


async def _adventure(session: AsyncSession, adventure_id: str) -> Adventure:
    adventure = await session.get(Adventure, adventure_id)
    if adventure is None:
        raise HTTPException(404, 'Adventure not found')
    return adventure


def _authored_rules(value: str) -> bool:
    return bool(RULES_HEADING.search(value) or any(
        section in ('resources', 'inventory') for section, *_ in narrative_status.status_blocks(value)
    ))


async def _view(session: AsyncSession, adv: Adventure, tree: StoryTree) -> SimulationView:
    path = tree.path_to(adv.head_id)
    snapshots = await mechanics._branch_snapshots(session, adv.id, adv.head_id, tree=tree)
    records = [(mid, Economy.model_validate(data[mechanics.WORLD_ECONOMY_CARRY])) for mid, data in snapshots
               if mechanics.WORLD_ECONOMY_CARRY in data]
    economy = records[-1][1] if records else Economy()
    history = [HistoryEntry(message_id=mid, **data.advance.model_dump()) for mid, data in records[-20:] if data.advance]
    setup = [getattr(adv, field) or '' for field in SETUP_FIELDS]
    catalog = [tuple(row) for row in (await session.execute(select(WorldEntry.id, WorldEntry.name, WorldEntry.content)
               .where(WorldEntry.adventure_id == adv.id).order_by(WorldEntry.id))).all()]
    if adv.effective_experience != 'world_simulation':
        availability = 'not_world'
    elif (any('state' in data for _, data in snapshots) or await mechanics.scripts_for(session, adv.id)
          or any(_authored_rules(value) for value in setup)
          or any(_authored_rules(value) for _, name, content in catalog for value in (name, content))
          or any(_authored_rules(node.content) for node in path if node.action_type in ('opening', 'story'))):
        availability = 'authored'
    else:
        availability = 'configured' if records else 'available'
    revision = turns.payload_hash(adv.id, 'world_economy_revision', {
        'head': adv.head_id,
        'updated_at': adv.updated_at.replace(tzinfo=None).isoformat(),
        'ancestry': [turns.anchor(node, include_remember=False) for node in path],
        'setup': setup, 'catalog': catalog, 'availability': availability,
        'economy': economy.model_dump(),
    })
    return SimulationView(head_id=adv.head_id, revision=revision, availability=availability,
                          resources=economy.resources, elapsed_hours=economy.elapsed_hours, history=history)


@router.get(PATH, response_model=SimulationView)
async def get_simulation(adventure_id: str, session: AsyncSession = Depends(get_session)):
    # SQLite doesn't begin a legacy read transaction automatically on SELECT.
    await session.execute(text('BEGIN'))
    adv = await _adventure(session, adventure_id)
    return await _view(session, adv, await load_tree(session, adventure_id))


@router.post(PATH, response_model=SimulationResult)
async def change_simulation(adventure_id: str, body: Annotated[Configure | Advance, Field(discriminator='operation')],
                            session: AsyncSession = Depends(get_session)):
    # Serialize admission with new world events and the durable narrator lease.
    await session.execute(text('BEGIN IMMEDIATE'))
    adv = await _adventure(session, adventure_id)
    if adv.head_id != body.expected_head:
        raise HTTPException(409, STALE)
    if await session.scalar(select(Turn.id).where(Turn.active_slot == adventure_id)) is not None:
        raise HTTPException(409, 'Finish or stop the active story turn before changing the simulation.')
    tree = await load_tree(session, adventure_id)
    view = await _view(session, adv, tree)
    if view.revision != body.expected_revision:
        raise HTTPException(409, STALE)
    if view.availability == 'not_world':
        raise HTTPException(409, 'The World Simulation experience is not active.')
    if view.availability == 'authored':
        raise HTTPException(409, 'Authored mechanics take precedence; this resource economy is read-only.')
    if isinstance(body, Configure):
        if view.resources:
            raise HTTPException(409, 'Rules are already saved on this branch. Undo the setup to replace it on a new branch.')
        if len({' '.join(row.name.casefold().split()) for row in body.resources}) != len(body.resources):
            raise HTTPException(422, 'Resource names must be unique.')
        economy = Economy(resources=body.resources)
        items = '; '.join(f'{r.name}: {r.quantity} ({r.per_hour:+d} per hour)' for r in body.resources)
        content = f'World simulation setup (player configured): {items}.'
    else:
        if not view.resources:
            raise HTTPException(409, 'Save resource rules on this branch before advancing the simulation.')
        elapsed = view.elapsed_hours + body.hours
        changes = []
        resources = []
        for row in view.resources:
            quantity = row.quantity + row.per_hour * body.hours
            if not 0 <= quantity <= MAX_STOCK:
                raise HTTPException(422, f'{row.name} would leave the supported stock range (0–{MAX_STOCK}). No time or resources changed.')
            resources.append(row.model_copy(update={'quantity': quantity}))
            if row.quantity != quantity:
                changes.append(Delta(name=row.name, before=row.quantity, after=quantity))
        economy = Economy(resources=resources, elapsed_hours=elapsed,
                           advance=AdvanceRecord(hours=body.hours, elapsed_hours=elapsed, changes=changes))
        items = '; '.join(f'{c.name}: {c.before} → {c.after}' for c in changes) or 'no stock changes'
        content = f'World simulation advanced {body.hours} h ({elapsed} h total since setup): {items}.'

    # A standalone user/continue node participates in ordinary undo/redo, but
    # neither /actions nor the narrator writes the authoritative carry payload.
    current = tree.by_id.get(adv.head_id)
    node = Message(adventure_id=adv.id, parent_id=adv.head_id, role='user', action_type='continue',
                   content=content, seq=current.seq + 1 if current else 0)
    session.add(node)
    await session.flush()
    session.add(mechanics.MechanicsCarry(adventure_id=adv.id, message_id=node.id,
                                         data={mechanics.WORLD_ECONOMY_CARRY: economy.model_dump()}))
    adv.head_id, adv.updated_at = node.id, turns.now()
    tree = StoryTree([*tree.by_id.values(), node])
    simulation = await _view(session, adv, tree)
    result = SimulationResult(story=story_out(adv, tree), simulation=simulation)
    await session.commit()
    return result
