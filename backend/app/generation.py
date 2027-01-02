"""Streaming generation decoupled from the HTTP response.

The model runs in a background task that feeds a queue; the SSE response
just drains it. If the client disconnects or hits Stop, the task stops
early and still saves whatever text was produced, so nothing is lost and
the database never depends on the request lifecycle."""

import asyncio
import json
import logging
import os
import re
import time
from contextlib import aclosing
from dataclasses import replace
from collections.abc import AsyncIterator
from datetime import datetime, timezone

from starlette.responses import StreamingResponse

from . import mechanics, memory, turns
from .gpu import gpu
from .adapters import ModelAdapter, OllamaAdapter
from .db import SessionLocal
from .defaults import preferred_narrator
from .continuity import conflicting_counts, repetition_score
from .context_budget import ensure_prompt_fits, SENTENCE_FINISH_TOKENS, FINISH_INSTRUCTION as _FINISH_INSTRUCTION
from .models import Adventure, Message

log = logging.getLogger("nexus.generation")
REVISION_TIMEOUT_S = 8.0
COUNT_CONFLICT_MESSAGE = "The narrator contradicted a count in your Story entry. Your entry was kept; use Retry to try another continuation."

# Budget assembly and dispatch share the exact finishing instruction.

def ollama_url() -> str:
    url = os.environ.get("NEXUS_OLLAMA_URL", "")
    match = re.fullmatch(r"http://127\.0\.0\.1:(\d{1,5})", url)
    if match and 1024 <= int(match[1]) <= 65535:
        return url
    return "http://127.0.0.1:11434"


_adapter: ModelAdapter = OllamaAdapter(ollama_url())
_active: dict[str, asyncio.Event] = {}  # adventure_id -> cancel flag
_tasks: set[asyncio.Task] = set()


def get_adapter() -> ModelAdapter:
    return _adapter


def set_adapter(adapter: ModelAdapter) -> None:
    """Swap the model backend (used by tests)."""
    global _adapter
    _adapter = adapter


def is_busy(adventure_id: str) -> bool:
    return adventure_id in _active


def busy_any() -> bool:
    return bool(_active)


def cancel(adventure_id: str) -> bool:
    ev = _active.get(adventure_id)
    if ev:
        ev.set()
        return True
    return False


_COMPLEX_QUESTION = re.compile(
    r"\b(?:why|how come|compare|comparison|difference|differ|versus|vs\.?|which (?:one|is)|previously|earlier|"
    r"before|history|happened between|relationship|promis\w*|motive|reason|explain|summar\w*|timeline|contradict\w*)\b",
    re.I)


async def thinking_mode() -> str:
    from .settings import get_setting
    mode = await get_setting("thinking_mode", "auto")
    return mode if mode in ("auto", "on", "off") else "auto"


def wants_thinking(mode: str, purpose: str, question: str = "") -> bool:
    """Auto: fast narration; reasoning only for complex Ask questions and memory consolidation."""
    if mode == "off":
        return False
    if mode == "on":
        return True
    if purpose == "ask":
        return len(question) > 160 or bool(_COMPLEX_QUESTION.search(question))
    return purpose == "memory_merge"


def think_kwargs(adapter, think: bool) -> dict:
    return {"think": True} if think and getattr(adapter, "supports_think", False) else {}


async def resolve_model(requested: str | None, adv: Adventure) -> str | None:
    model = await _choose_model(requested, adv)
    adv._resolved_narrator = model
    return model


async def _choose_model(requested, adv):
    """Keep valid pins. A missing pin never prevents a local fallback or rewrites a story."""
    models = await _adapter.list_models()
    def key(name):
        return (name or "").casefold().removesuffix(":latest")
    installed = {key(name): name for name in models}
    if requested:
        return installed.get(key(requested))
    if not models:
        return None
    pinned = installed.get(key(adv.model_name))
    if pinned:
        return pinned
    from .settings import get_setting  # local: settings imports db only

    default = installed.get(key(await get_setting("default_model", "")))
    if isinstance(_adapter, OllamaAdapter):
        local = [name for name in models if "cloud" not in name.rsplit(":", 1)[-1].lower()
                 and not any(x in name.lower() for x in ("embed", "rerank", "bge-", "all-minilm"))]
        loaded = [installed[key(n)] for n in await _adapter.loaded_narrators()
                  if isinstance(n, str) and installed.get(key(n)) in local]
        if loaded:
            return default if default in loaded else loaded[0]
        return default if default in local else preferred_narrator(local)
    return default or preferred_narrator(models)


_NO_SPACE_AFTER = tuple("\u2014\u2013-([{\"'\u201c\u2018/\n\t ")
_STARTS_NEW_WORD = re.compile(r"^[A-Z0-9\"\u201c\u2018(*_]")


def continuation_separator(previous: str, first_chunk: str) -> str:
    """Separator for the first chunk of a sentence-finish continuation.

    Prefill-capable templates emit their own leading space or word remainder,
    so nothing is added then. Templates that cannot prefill start a fresh reply
    whose first token has no leading space; when that chunk clearly begins a
    new word (capital, digit, quote) after a word or punctuation, add exactly
    one space. Lowercase starts are treated as a cut-off word's remainder.
    """
    if not previous or not first_chunk or first_chunk[0].isspace():
        return ""
    if previous.endswith(_NO_SPACE_AFTER):
        return ""
    if previous[-1].isalnum() or previous[-1] in ".,;:!?\u2026\u201d\u2019)]*_":
        if _STARTS_NEW_WORD.match(first_chunk):
            return " "
    return ""


def narration_quality(text: str, finish_reason: str | None, *, interrupted: bool = False) -> dict:
    """Bounded, advisory tail check, never an editor or a regeneration trigger.

    'complete' means no obvious tail issue, not a semantic quality guarantee.
    Backend length/interruption evidence takes precedence over punctuation.
    """
    tail = text[-600:].rstrip()
    issue = None
    if not tail:
        issue = "empty"
    elif re.search(r"\byou\s+(?:say|ask|reply|respond|whisper|shout)\s*[:,]?\s*[\"“]?$", tail, re.I):
        issue = "dangling_player_cue"
    elif not tail.rstrip('\"\'”’)]}*_').endswith(('.', '!', '?', '…', '—', '–')):
        issue = "unfinished_sentence"
    if interrupted or finish_reason in {"stream_interrupted", "error", "cancelled"}:
        status = "interrupted"
    elif finish_reason in {"length", "max_tokens"}:
        status = "truncated"
    elif issue:
        status = "incomplete"
    elif finish_reason in {"stop", "sentence_boundary"}:
        status = "complete"
    else:
        status = "unknown"
    return {"status": status, "tail_issue": issue}


PHASE_STATUS = {
    "loading": "Loading the narrator model into memory (first turn after a pause takes longer)…",
    "processing": "Reading the story so far…",
    "reasoning": "The narrator is reasoning…",
}


async def _produce(
    q: asyncio.Queue,
    stop: asyncio.Event,
    adventure_id: str,
    parent_id: str | None,
    parent_seq: int,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int,
    num_ctx: int,
    turn_id: str | None = None,
    request_id: str | None = None,
    repetition: tuple[str, ...] = (),
    counts: tuple[tuple[str, int], ...] = (),
) -> None:
    collected: list[str] = []
    error = None
    finish_reason = None
    output_tokens = None
    terminal_received = False
    stopped = False

    attempts: list[dict] = []
    finish_attempted = False
    last_checkpoint = 0.0
    checkpoint_chars = 0
    collected_chars = 0
    checkpoint_lock = asyncio.Lock()
    hook_session = None
    review = {}
    count_review = {}
    discarded_finish = False
    buffer_repetition = False
    check_counts = False
    revising = False
    think_narration = wants_thinking(await thinking_mode(), "narration")

    async def save_checkpoint(*, periodic=False):
        nonlocal last_checkpoint, checkpoint_chars
        async with checkpoint_lock:
            if turn_id and not (revising or check_counts) and collected_chars != checkpoint_chars and (
                    periodic or last_checkpoint == 0 or time.monotonic() - last_checkpoint >= 1.0
                    or collected_chars - checkpoint_chars >= 2048):
                snapshot = "".join(collected)
                await turns.checkpoint(turn_id, snapshot)
                last_checkpoint = time.monotonic()
                checkpoint_chars = len(snapshot)

    waiting_since = None
    waiting_phase = ""
    async def flush_periodically():
        last_notice = 0
        while True:
            await asyncio.sleep(1.0)
            await save_checkpoint(periodic=True)
            if waiting_since and not collected_chars and not finish_reason:
                seconds = int(time.monotonic() - waiting_since)
                if seconds >= last_notice + 5:
                    last_notice = seconds
                    await q.put(("status", f"{PHASE_STATUS[waiting_phase]} · {seconds}s elapsed"))

    async def run_pass(prompt: list[dict], limit: int, phase: str):
        nonlocal finish_reason, output_tokens, collected_chars, waiting_since, waiting_phase
        ensure_prompt_fits(prompt, num_ctx, limit)
        finish_reason = None
        output_tokens = None
        attempt = {"phase": phase, "max_tokens": limit, "finish_reason": None, "output_tokens": None}
        pass_text_seen = False
        attempts.append(attempt)
        try:
            reasoning = think_kwargs(_adapter, think_narration and phase != "sentence_finish")
            async with aclosing(_adapter.chat_events(prompt, model, temperature=temperature, max_tokens=limit,
                                                     num_ctx=num_ctx, **reasoning)) as stream:
                async for event in stream:
                    if stop.is_set():
                        return
                    if event.phase and phase == "narration":
                        waiting_phase = event.phase
                        if event.phase in ("processing", "loading"):
                            waiting_since = waiting_since or time.monotonic()
                        else:
                            waiting_since = None
                        await q.put(("status", PHASE_STATUS[event.phase]))
                        continue
                    if event.text:
                        # Never rewrite, de-duplicate, slice or punctuate already streamed prose.
                        if phase == "sentence_finish" and not pass_text_seen:
                            event = replace(event, text=continuation_separator("".join(collected), event.text) + event.text)
                        pass_text_seen = True
                        collected.append(event.text)
                        collected_chars += len(event.text)
                        await save_checkpoint()
                        if not buffer_repetition and (hook_session is None or not hook_session.buffers_output):
                            await q.put(("token", event.text))
                    if event.done:
                        finish_reason = event.finish_reason
                        output_tokens = event.output_tokens
                        return
                    if (phase == "sentence_finish" and event.text
                            and narration_quality("".join(collected), "stop")["tail_issue"] is None):
                        # Stop only at an observed chunk boundary. Keep the whole
                        # chunk, even if a provider bundles multiple sentences;
                        # never hide generated suffixes or invent punctuation.
                        finish_reason = "sentence_boundary"
                        return
            finish_reason = "stream_interrupted"
        except asyncio.CancelledError:
            finish_reason = "cancelled"
            raise
        except Exception:
            finish_reason = "error"
            raise
        finally:
            attempt.update(finish_reason=finish_reason, output_tokens=output_tokens)

    async def consume():
        nonlocal terminal_received, finish_attempted, hook_session, messages
        nonlocal buffer_repetition, revising, collected_chars, finish_reason, output_tokens, check_counts
        nonlocal discarded_finish
        hook_session = await mechanics.prepare_turn(turn_id)
        if hook_session:
            messages = await hook_session.prompt(messages)
        if hook_session and hook_session.buffers_output:
            await q.put(("status", "Output modifier enabled; buffering narrator text until it completes…"))
        check_counts = bool(counts) and not hook_session
        buffer_repetition = bool(counts or repetition) and not hook_session
        if buffer_repetition:
            await q.put(("status", "Checking continuity before showing this reply…"))
        if gpu.busy_exclusive:
            await q.put(("status", f"Waiting for {gpu.exclusive_label or 'image generation'} to finish…"))
        async with gpu.interactive(), gpu.text():
            if stop.is_set():
                return
            await memory.prioritize_narration()
            await run_pass(messages, max_tokens, "narration")
            if buffer_repetition and not stop.is_set() and finish_reason in {None, "stop", "length", "max_tokens"}:
                first = "".join(collected)
                conflicts = conflicting_counts(first, counts) if check_counts else []
                score = repetition_score(first, repetition) if repetition else 0.0
                if conflicts or score >= .58:
                    verdict = count_review if conflicts else review
                    phase = "count_revision" if conflicts else "repetition_revision"
                    if conflicts:
                        quantities = "; ".join(f"{total} remaining: {item}" for item, total in conflicts)
                        guidance = ("## Resolve the count conflict\nThe player's STORY just established these totals: "
                                    + quantities + ". Begin after that event. Do not replay it, spend another resource, "
                                    "or contradict the totals. Advance a different part of the scene naturally.")
                    else:
                        guidance = ("## Avoid repeating the previous passage\nYour draft restated an earlier passage. Continue the "
                                    "same scene from where it stands, in the same direction, without reusing its sentences, "
                                    "gestures or images: new wording, new specific detail, and what the characters would "
                                    "naturally do next. Leave the player's choices open.")
                        verdict["overlap"] = round(score, 3)
                    prompt = [*messages[:-1], {**messages[-1], "content": messages[-1]["content"] + "\n\n" + guidance}]
                    verdict.update(attempted=False, accepted=False)
                    try:
                        ensure_prompt_fits(prompt, num_ctx, max_tokens)
                    except ValueError:
                        pass
                    else:
                        verdict["attempted"] = True
                        await q.put(("status", "Checking a story count…" if conflicts else "Revising a repeated scene beat…"))
                        original, original_finish, original_count = collected[:], finish_reason, output_tokens
                        revising = True
                        collected.clear()
                        collected_chars = 0
                        try:
                            async with asyncio.timeout(REVISION_TIMEOUT_S):
                                await run_pass(prompt, max_tokens, phase)
                            candidate = "".join(collected)
                            verdict["accepted"] = (not stop.is_set() and finish_reason in {None, "stop", "length", "max_tokens"}
                                and len(candidate.split()) >= min(10, len(first.split()))
                                and not (check_counts and conflicting_counts(candidate, counts))
                                and (bool(conflicts) or repetition_score(candidate, repetition) < min(.58, score - .12)))
                        except TimeoutError:
                            verdict["reason"] = "timeout"
                            if not conflicts:
                                await q.put(("status", "Revision timed out; showing the original reply."))
                        except Exception:
                            log.warning("Narration revision failed; checking the first pass")
                        finally:
                            if not verdict["accepted"]:
                                collected[:] = original
                                collected_chars = sum(map(len, collected))
                                finish_reason, output_tokens = original_finish, original_count
                            revising = False
                            if verdict["accepted"] and turn_id and not check_counts:
                                # Same-length replacement still needs to replace the durable draft.
                                await turns.checkpoint(turn_id, "".join(collected))
                        if verdict["accepted"]:
                            messages = prompt
                    if conflicts and not verdict["accepted"]:
                        collected.clear()
                        collected_chars = 0
                        raise ValueError(COUNT_CONFLICT_MESSAGE)
            partial = "".join(collected)
            # Positive evidence only: no continuation for natural stops, unknown
            # terminals, network errors, empty output or dangling player cues.
            if (not stop.is_set() and not (review.get("attempted") or count_review.get("attempted"))
                    and finish_reason in {"length", "max_tokens"}
                    and narration_quality(partial, finish_reason)["tail_issue"] == "unfinished_sentence"):
                # True continuation: the partial is a trailing assistant message
                # (prefill), so the model resumes mid-sentence with its own
                # spacing/word remainder. A separate "finish this" request starts
                # a NEW reply, which drops the leading space ("youhear") and can
                # restart the sentence. Budget assembly still reserves the
                # instruction's size (conservative), see context_budget.
                prompt = messages + [{"role": "assistant", "content": partial}]
                # The model's actual output may tokenize differently from the
                # reserved estimate. Refuse another dispatch rather than evict
                # canon/player text or exceed the configured window.
                ensure_prompt_fits(prompt, num_ctx, SENTENCE_FINISH_TOKENS)
                finish_attempted = True
                original_finish = finish_reason
                await q.put(("status", "Finishing the current sentence (up to 48 extra tokens)…"))
                try:
                    await run_pass(prompt, SENTENCE_FINISH_TOKENS, "sentence_finish")
                finally:
                    # Count-checked output has not streamed. Keep the valid
                    # first pass even if the optional request was interrupted.
                    if check_counts and conflicting_counts("".join(collected), counts):
                        collected[:] = [partial]
                        collected_chars = len(partial)
                        discarded_finish = True
                        if not stop.is_set() and finish_reason not in {"cancelled", "error", "stream_interrupted"}:
                            finish_reason = original_finish
                            await q.put(("status", "The extra sentence conflicted with your Story entry; keeping the original reply."))
            if hook_session and not stop.is_set():
                hook_session.visible = await hook_session.run("output", "".join(collected))
            terminal_received = not stop.is_set()

    consumer = asyncio.create_task(consume())
    stopper = asyncio.create_task(stop.wait())
    flusher = asyncio.create_task(flush_periodically())
    try:
        done, _ = await asyncio.wait({consumer, stopper, flusher}, return_when=asyncio.FIRST_COMPLETED)
        if flusher in done:
            await flusher  # surface checkpoint failure, never silently lose durability
        if stop.is_set() and not terminal_received:
            stopped = True
            finish_reason = "cancelled"
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
        else:
            await consumer
    except Exception as exc:  # noqa: BLE001 — surface any backend failure to the UI
        error = str(exc) or exc.__class__.__name__
        finish_reason = "error"
    finally:
        consumer.cancel()
        stopper.cancel()
        flusher.cancel()
        await asyncio.gather(consumer, stopper, flusher, return_exceptions=True)

    msg_id = None
    raw_provider_text = "".join(collected)
    # Catch a contradiction introduced by the optional sentence finisher, or
    # present in a stopped/interrupted draft. It was never streamed/checkpointed.
    if check_counts and conflicting_counts(raw_provider_text, counts):
        count_review["accepted"] = False
        count_review.setdefault("attempted", False)
        raw_provider_text = ""
        if not stopped:
            error = COUNT_CONFLICT_MESSAGE
            finish_reason = "error"
    text = (hook_session.visible if hook_session and hook_session.visible is not None and not stopped and not error
            else raw_provider_text)
    if not check_counts and (buffer_repetition or (hook_session and hook_session.buffers_output)) and text:
        await q.put(("token", text))
    quality = narration_quality(text, finish_reason, interrupted=stopped)
    counts = [attempt["output_tokens"] for attempt in attempts]
    total_output_tokens = sum(counts) if counts and all(isinstance(n, int) for n in counts) else None
    finish_status = ("not_needed" if not finish_attempted else
                     "discarded_count_conflict" if discarded_finish else
                     "interrupted" if quality["status"] == "interrupted" else
                     "finished" if quality["tail_issue"] is None else "unfinished")
    result = {
        "message_id": msg_id, "stopped": stopped,
        "finish_reason": finish_reason, "output_tokens": total_output_tokens, "max_tokens": max_tokens,
        "quality": quality,
        "length_policy": {"target_tokens": max_tokens, "finish_allowance_tokens": SENTENCE_FINISH_TOKENS,
                          "hard_limit_tokens": max_tokens + SENTENCE_FINISH_TOKENS},
        "sentence_finish": {"attempted": finish_attempted, "status": finish_status},
        "generation_attempts": attempts,
    }
    if review:
        result["repetition_revision"] = review
    if count_review:
        result["count_revision"] = count_review
    if error == COUNT_CONFLICT_MESSAGE:
        result["error_message"] = COUNT_CONFLICT_MESSAGE
    if hook_session:
        # Persist audit text + staged state in the SAME existing ledger/message
        # transaction. A failed/stopped modifier never publishes staged state.
        result["raw_provider_text"] = raw_provider_text
        if hasattr(hook_session, "raw_input_text"):
            result["raw_input_text"] = hook_session.raw_input_text
        if terminal_received and not stopped and not error:
            result["mechanics"] = hook_session.result(text)
        else:
            result["mechanics_error"] = error or "Turn interrupted; mechanics state not committed"
    if turn_id:
        result.update(turn_id=turn_id, request_id=request_id)
    try:
        if turn_id:
            status = ("stopped" if stopped else "error" if error else
                      "interrupted" if quality["status"] == "interrupted" else "completed")
            result, newly_saved = await turns.finalize(turn_id, text, result, status)
            msg_id = result["message_id"]
        else:
            # Compatibility for direct stream_generation callers. Never insert
            # an orphan if an adventure/parent was deleted during generation.
            newly_saved = False
            if text.strip():
                async with SessionLocal() as s:
                    adv = await s.get(Adventure, adventure_id)
                    parent = await s.get(Message, parent_id) if parent_id else None
                    if adv is not None and (parent_id is None or (parent and parent.adventure_id == adventure_id)):
                        msg = Message(adventure_id=adventure_id, parent_id=parent_id, role="ai",
                                      action_type="continue", content=text, seq=parent_seq + 1)
                        s.add(msg)
                        await s.flush()
                        if adv.head_id == parent_id:
                            adv.head_id = msg.id
                            adv.updated_at = datetime.now(timezone.utc)
                        await s.commit()
                        msg_id = msg.id
                        newly_saved = True
                result["message_id"] = msg_id
    except Exception as exc:  # noqa: BLE001
        error = f"Failed to save response: {exc}"
        newly_saved = False
        result.update(message_id=None, saved=False, status="save_failed")
    finally:
        if _active.get(adventure_id) is stop:
            _active.pop(adventure_id, None)

    # Nothing was checkpointed while validating counts. Publish only once the
    # chosen reply is durable, so interruption cannot lose prose already shown.
    if check_counts and newly_saved and text:
        await q.put(("token", text))
    if msg_id and newly_saved:
        memory.schedule_update(adventure_id)
        from . import images
        await images.maybe_auto_illustrate(adventure_id, msg_id)
    if error:
        await q.put(("error", error))
    await q.put(("done", result))


def stream_generation(
    adventure_id: str,
    parent_id: str | None,
    parent_seq: int,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int,
    num_ctx: int,
    preamble: dict | None = None,
    *,
    turn_id: str | None = None,
    request_id: str | None = None,
    repetition: tuple[str, ...] = (),
    counts: tuple[tuple[str, int], ...] = (),
) -> StreamingResponse:
    """Caller must check `is_busy` first. `preamble` is sent as the first
    SSE event (e.g. the id of the user message just created)."""
    stop = asyncio.Event()
    _active[adventure_id] = stop
    q: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        _produce(q, stop, adventure_id, parent_id, parent_seq, messages, model, temperature, max_tokens, num_ctx,
                 turn_id, request_id, repetition, counts)
    )
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)

    async def events() -> AsyncIterator[str]:
        try:
            if preamble:
                yield f"data: {json.dumps(preamble)}\n\n"
            while True:
                kind, payload = await q.get()
                if kind == "token":
                    yield f"data: {json.dumps({'type': 'token', 'text': payload})}\n\n"
                elif kind == "status":
                    yield f"data: {json.dumps({'type': 'status', 'message': payload})}\n\n"
                elif kind == "error":
                    yield f"data: {json.dumps({'type': 'error', 'message': payload})}\n\n"
                else:
                    yield f"data: {json.dumps({'type': 'done', **payload})}\n\n"
                    return
        finally:
            stop.set()  # client went away → stop generating (partial text is still saved)

    return StreamingResponse(
        events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
