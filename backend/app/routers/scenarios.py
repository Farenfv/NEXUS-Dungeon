from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import experiences
from ..db import get_session
from ..cards import fill_macros
from ..models import CHARACTER_FIELDS, Adventure, Character, Scenario, WorldEntry
from ..transfer import cover_path, with_cover
from ..schemas import AdventureCreate, AdventureOut, ScenarioIn, ScenarioOut, StartScenario
from ..story import load_tree
from .adventures import create_adventure_record

router = APIRouter()


@router.get("/scenarios", response_model=list[ScenarioOut])
async def list_scenarios(session: AsyncSession = Depends(get_session)):
    rows = await session.execute(select(Scenario).order_by(Scenario.builtin.desc(), Scenario.created_at.desc()))
    return [with_cover(sc) for sc in rows.scalars().all()]


@router.get("/scenarios/{scenario_id}", response_model=ScenarioOut)
async def get_scenario(scenario_id: str, session: AsyncSession = Depends(get_session)):
    sc = await session.get(Scenario, scenario_id)
    if not sc:
        raise HTTPException(404, "Scenario not found")
    return with_cover(sc)


@router.post("/scenarios", response_model=ScenarioOut)
async def create_scenario(body: ScenarioIn, session: AsyncSession = Depends(get_session)):
    sc = Scenario(**body.model_dump(), builtin=False)
    if body.experience is not None:
        sc.experience_base_mode = body.mode
        sc.mode = experiences.EXPERIENCE_MODES[body.experience]
    session.add(sc)
    await session.commit()
    await session.refresh(sc)
    return with_cover(sc)


@router.put("/scenarios/{scenario_id}", response_model=ScenarioOut)
async def update_scenario(scenario_id: str, body: ScenarioIn, session: AsyncSession = Depends(get_session)):
    sc = await session.get(Scenario, scenario_id)
    if not sc:
        raise HTTPException(404, "Scenario not found")
    if sc.builtin:
        raise HTTPException(403, "Built-in scenarios are read-only — duplicate it instead.")
    for k, v in body.model_dump(exclude={"mode", "experience"}).items():
        setattr(sc, k, v)
    experiences.update_choice(sc, choice_supplied="experience" in body.model_fields_set, choice=body.experience,
                              legacy_mode=body.mode if "mode" in body.model_fields_set else None)
    await session.commit()
    await session.refresh(sc)
    return with_cover(sc)


@router.delete("/scenarios/{scenario_id}")
async def delete_scenario(scenario_id: str, session: AsyncSession = Depends(get_session)):
    sc = await session.get(Scenario, scenario_id)
    if not sc:
        raise HTTPException(404, "Scenario not found")
    if sc.builtin:
        raise HTTPException(403, "Built-in scenarios can't be deleted.")
    await session.delete(sc)
    await session.commit()
    cp = cover_path(scenario_id)
    if cp:
        cp.unlink(missing_ok=True)
    return {"ok": True}


@router.post("/scenarios/{scenario_id}/start", response_model=AdventureOut)
async def start_scenario(scenario_id: str, body: StartScenario, session: AsyncSession = Depends(get_session)):
    sc = await session.get(Scenario, scenario_id)
    if not sc:
        raise HTTPException(404, "Scenario not found")
    from ..aid_wizard import fill_placeholders

    vals = {k[:120]: v[:500] for k, v in (body.values or {}).items()}
    fp = (lambda t: fill_placeholders(t, vals)) if vals or "${" in (sc.opening + sc.plot_essentials) else (lambda t: t)  # noqa: E731
    chars = [{k: fp(v) if isinstance(v, str) else v for k, v in c.items()} for c in (sc.characters or [])]
    npc = next((c.get("name", "").strip() for c in chars if not c.get("is_player") and c.get("name", "").strip()), "")
    player = next((c.get("name", "").strip() for c in chars if c.get("is_player") and c.get("name", "").strip()), "")
    choice = body.experience if "experience" in body.model_fields_set else sc.experience
    adv = await create_adventure_record(
        session,
        AdventureCreate(
            title=(body.title or sc.title).strip() or sc.title,
            mode=sc.experience_base_mode or sc.mode,
            experience=choice,
            system_prompt=fp(sc.system_prompt),
            description=sc.description,
            plot_essentials=fp(sc.plot_essentials),
            authors_note=fp(sc.authors_note),
            opening=fill_macros(fp(sc.opening), npc or "the narrator", player or "you"),
        ),
        recommendation=sc.recommended_experience,
    )
    first_npc: Character | None = None
    for c in chars:
        ch = Character(adventure_id=adv.id, **_pick(c, CHARACTER_FIELDS))
        session.add(ch)
        if first_npc is None and not ch.is_player:
            first_npc = ch
    for w in sc.world_entries or []:
        w = {k: fp(v) if isinstance(v, str) else v for k, v in w.items()}
        session.add(WorldEntry(adventure_id=adv.id, **_pick(w, ("name", "kind", "content", "keywords", "always_on"))))
    await session.flush()
    cp = cover_path(sc.id)
    if first_npc is not None and cp and cp.is_file():
        from ..transfer import _save_portrait

        await _save_portrait(session, adv.id, first_npc, cp.read_bytes(), "Scenario cover art")
    await session.commit()
    await session.refresh(adv)
    if not sc.builtin and sc.source:
        # Imported characters that came without a picture get a portrait,
        # which then serves as their reference image.
        rows = (await session.execute(select(Character).where(
            Character.adventure_id == adv.id, Character.portrait_id.is_(None)))).scalars().all()
        missing = [c.id for c in rows if c.name.strip()]
        if missing:
            from .. import images
            await images.queue_portraits(adv.id, missing)
    return adv


@router.post("/adventures/{adventure_id}/save-as-scenario", response_model=ScenarioOut)
async def save_as_scenario(adventure_id: str, session: AsyncSession = Depends(get_session)):
    """Snapshot an adventure's setup (not its story) as a reusable scenario.
    The opening is the adventure's first passage on the active branch."""
    adv = await session.get(Adventure, adventure_id)
    if not adv:
        raise HTTPException(404, "Adventure not found")
    tree = await load_tree(session, adventure_id)
    path = tree.path_to(adv.head_id)
    opening = path[0].content if path and path[0].role == "ai" else ""
    chars = (await session.execute(select(Character).where(Character.adventure_id == adventure_id))).scalars().all()
    world = (await session.execute(select(WorldEntry).where(WorldEntry.adventure_id == adventure_id))).scalars().all()
    sc = Scenario(
        title=adv.title,
        description=adv.description,
        mode=adv.mode,
        experience=adv.experience,
        experience_base_mode=adv.experience_base_mode,
        opening=opening,
        system_prompt=adv.system_prompt,
        plot_essentials=adv.plot_essentials,
        authors_note=adv.authors_note,
        characters=[_pick(c.__dict__, tuple(f for f in CHARACTER_FIELDS if f not in ("memories", "relationships")))
                    for c in chars],
        world_entries=[_pick(w.__dict__, ("name", "kind", "content", "keywords", "always_on")) for w in world],
        builtin=False,
    )
    session.add(sc)
    await session.commit()
    await session.refresh(sc)
    return with_cover(sc)


def _pick(d: dict, keys: tuple[str, ...]) -> dict:
    return {k: d[k] for k in keys if k in d}
