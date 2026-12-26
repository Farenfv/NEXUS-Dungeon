"""Ask about the world without a turn. Only new, accessible sensory details can persist."""
from contextlib import aclosing
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse

from ..gpu import gpu
from .. import generation, memory
from ..context_budget import ContextBudgetError
from ..db import SessionLocal, get_session
from ..models import Adventure, Message, Turn
from ..observations import (MAX_PER_PASSAGE, Observation, ProposedObservation, branch_origins, normalize_observation,
                            observation_key, read_only_question, split_answer)
from ..turns import _locked as turns_locked, retry_locked
from ..prompting import continuation_task
from ..story import load_tree
from .adventures import _get_adv, _lore

router = APIRouter()

ASK_TOKENS = 400

ASK_TASK = """[The player is asking the narrator a question.]
Do not continue the story: nobody acts, moves or speaks; no time passes.
Answer the question itself, without an introduction or a list of irrelevant evidence. Player corrections and explicit story facts take priority over inferred or invented details.
Resolve names and pronouns from the current scene or the previous Ask exchange when supplied. If two subjects are equally plausible, ask which one rather than guessing. An earlier Ask exchange may clarify wording, but is not proof of story facts."""

OBSERVATION_TASK = """Choose the answer type from the meaning of the question and the current scene:
- Ordinary detail accessible now: use established details first. Otherwise choose a plausible detail and describe it directly, not as missing from the text. This includes shape, size, texture, voice, smells and tastes, not just visible traits. Touch and taste require existing contact; don't move the player to find out. A door can pass a muffled sound without revealing its source or contents.
- Measurement in the present scene: lead with the established measurement if there is one. Prefer a concrete estimate or range with units when the view, scale or a familiar object supports it. Do not invent precision. If only a relative size is supportable, give the visible comparison; if the subject can't be assessed, state the in-world reason instead of saying the narrative did not specify it. Estimates aren't new canon.
- History: use actual events and quote the original wording when asked. Do not invent missing history.
- Interpretation: distinguish a plausible inference from a fact. Hidden motives, inaccessible information and unresolved mysteries remain unknown. Do not invent an important clue, possession, or event."""

DETAIL_RULES = """Record only the requested property, not its value or incidental details. Use "lasting" for a stable trait (an object's shape or a person's voice quality); use "scene" for clothing, food, pose, lighting, ambient sound, scent or taste in this moment."""

TRAILER_TASK = """Only when the answer establishes a new ordinary sensory detail for one identifiable subject, append exactly one final line in this form (substitute your actual values):
OBSERVATION: {"subject":"named character, object or place","trait":"short property such as eye color","scope":"lasting","detail":"One standalone factual sentence naming that subject and the same detail as the answer."}
Leave out the final line for existing facts, history, interpretation, guesses, unresolved ambiguity, and anything not presently perceptible."""

SCHEMA_TASK = """Return one JSON object. `answer` is the prose the player reads. When you describe a new ordinary detail about an identifiable subject visible or perceptible now, `observation` MUST record the same detail with its subject, trait, scope and standalone factual sentence. Use `observation: null` only when no new perceptible detail was established: known facts, history, interpretations, guesses, hidden information or unresolved references.
Example of an unstated eye color in clear view: {"answer":"Her eyes are slate blue.","observation":{"subject":"the lighthouse keeper","trait":"eye color","scope":"lasting","detail":"The lighthouse keeper has slate-blue eyes."}}"""

READ_ONLY_TASK = """Answer from the actual story evidence. For history, quote the original when asked for exact words; don't treat a guess about who heard something as certain. Distinguish inference from fact, and do not invent hidden motives, mysteries, or missing history. If there is no evidence for the answer, say so plainly."""

_NARRATION_ONLY = ("(Variety:", "(Pacing:", "(Narrator:", "(Author's note:")


class StructuredAskAnswer(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    answer: str = Field(min_length=1, max_length=3200)
    observation: ProposedObservation | None


ASK_SCHEMA = StructuredAskAnswer.model_json_schema()


class AskFollowUp(BaseModel):
    head_id: str = Field(min_length=1, max_length=80)
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=600)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    head_id: str | None = None
    follow_up: AskFollowUp | None = None


def ask_messages(story_messages: list[dict], question: str, context_tokens: int,
                 follow_up: AskFollowUp | None = None, *, structured: bool = False) -> list[dict]:
    """The story prompt's prefix plus its per-turn reference, with the turn swapped for the question."""
    final = story_messages[-1]["content"] if story_messages else ""
    keep = []
    for block in re.split(r"\n\n+", final):
        text = block.strip()
        if not text or text.startswith(_NARRATION_ONLY) or text in ("Continue.", "Begin the story."):
            continue
        if text.startswith("> ") and "\n" not in text:
            continue  # the latest player action belongs to the story turn, not to the question
        keep.append(text)
    keep.append(ASK_TASK)
    if read_only_question(question):
        keep.append(READ_ONLY_TASK)
    else:
        keep.extend([OBSERVATION_TASK, DETAIL_RULES, SCHEMA_TASK if structured else TRAILER_TASK])
    if follow_up:
        keep.append('Previous Ask (reference only): ' + json.dumps(follow_up.model_dump(exclude={'head_id'}), ensure_ascii=False))
    instruction = "\n\n".join(keep + ["Question: " + " ".join(question.split())])
    return continuation_task(story_messages, instruction, context_tokens=context_tokens, max_tokens=ASK_TOKENS,
                             preserve_last_assistant=True)


@retry_locked((0.15, 0.4))
async def _save_observation(aid, head, revision, observation: Observation) -> bool:
    # A slow answer must never keep a DB transaction open or write to a branch
    # which was edited/switched while the question was in flight.
    async with SessionLocal() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        adv = await session.get(Adventure, aid)
        if adv is None or adv.head_id != head or adv.updated_at != revision:
            return False
        if await session.scalar(select(Turn.id).where(Turn.active_slot == aid)) is not None:
            return False
        node = await session.get(Message, head)
        if node is None or node.adventure_id != aid:
            return False
        rows = node.observations or []
        current = [row for row in rows if row.get("origin") == observation.origin]
        if any(not row.get('remember') and row.get("detail") == observation.detail for row in current):
            return True
        key = observation_key(observation.model_dump())
        if key and any(not row.get('remember') and observation_key(row) == key for row in current):
            return False  # an Ask cannot silently replace a saved fact
        if len(current) >= MAX_PER_PASSAGE:
            return False
        node.observations = current + [observation.model_dump()]
        await session.commit()
        return True


@router.post("/adventures/{adventure_id}/ask")
async def ask(adventure_id: str, body: AskIn, session: AsyncSession = Depends(get_session)):
    adv = await _get_adv(session, adventure_id)
    model = await generation.resolve_model(None, adv)
    if not model:
        raise HTTPException(503, "No model available. Start Ollama and choose a narrator model first.")
    tree = await load_tree(session, adv.id)
    head = body.head_id or adv.head_id
    if head and head not in tree.by_id:
        raise HTTPException(404, "Passage not found on this adventure")
    path = tree.path_to(head)
    chars, world = await _lore(session, adv.id)
    follow_up = body.follow_up if body.follow_up and body.follow_up.head_id == head else None
    adapter = generation.get_adapter()
    observe = not read_only_question(body.question)
    structured = observe and getattr(adapter, 'supports_response_schema', False)
    try:
        ctx = await memory.build_context(session, adv, path, chars, world, question=body.question)
        messages = ask_messages(ctx.messages, body.question, adv.context_tokens, follow_up, structured=structured)
    except ContextBudgetError as exc:
        raise HTTPException(422, str(exc)) from exc
    num_ctx = adv.context_tokens
    origin = None
    prior_lasting = set()
    if observe and path and head == adv.head_id:
        for node, origin in branch_origins(path):
            prior_lasting.update(observation_key(row) for row in (node.observations or [])
                                 if row.get('origin') == origin and not row.get('remember')
                                 and row.get('scope') == 'lasting' and node.id != head)
    revision = adv.updated_at
    await session.rollback()  # read-only: release the snapshot before the slow model call
    think = generation.wants_thinking(await generation.thinking_mode(), "ask", body.question)
    reasoning = generation.think_kwargs(adapter, think)

    async def events():
        parts = []
        finish = None
        try:
            yield f"data: {json.dumps({'type': 'status', 'thinking': bool(reasoning)})}\n\n"
            async with gpu.interactive(), gpu.text():
                if structured:
                    response = adapter.chat_events(messages, model, temperature=0.3, max_tokens=ASK_TOKENS,
                                                   num_ctx=num_ctx, response_schema=ASK_SCHEMA, **reasoning)
                else:
                    response = adapter.chat_events(messages, model, temperature=0.3, max_tokens=ASK_TOKENS,
                                                   num_ctx=num_ctx, **reasoning)
                async with aclosing(response) as stream:
                    async for event in stream:
                        if event.text:
                            parts.append(event.text)

                        if event.done:
                            finish = event.finish_reason
                            break
            raw = "".join(parts)
            if structured:
                try:
                    parsed = StructuredAskAnswer.model_validate_json(raw)
                    answer, proposed = parsed.answer, parsed.observation
                except ValidationError:
                    # Never expose an interrupted JSON envelope or save partial metadata.
                    yield f"data: {json.dumps({'type': 'error', 'message': 'The narrator did not finish a usable answer. Try asking again.'})}\n\n"
                    return
            else:
                answer, proposed = split_answer(raw)
            if not answer:
                yield f"data: {json.dumps({'type': 'error', 'message': 'The narrator did not return an answer.'})}\n\n"
                return
            saved = False
            detail = normalize_observation(body.question, proposed) if proposed else None
            if observe and detail and origin and finish == "stop" and observation_key(detail.model_dump()) not in prior_lasting:
                try:
                    saved = await _save_observation(adventure_id, head, revision,
                                                    Observation(question=body.question, origin=origin, **detail.model_dump()))
                except OperationalError as error:
                    if not turns_locked(error):
                        raise
            result = {'type': 'done', 'answer': answer, 'finish_reason': finish, 'thinking': bool(reasoning)}
            if observe and proposed:
                result['observation_saved'] = saved
            if saved and detail:
                result['observation'] = {'passage_id': head, 'text': detail.detail}
            yield f"data: {json.dumps(result)}\n\n"
        except Exception as error:  # surfaced to the player; nothing was saved
            yield f"data: {json.dumps({'type': 'error', 'message': str(error)[:300]})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
