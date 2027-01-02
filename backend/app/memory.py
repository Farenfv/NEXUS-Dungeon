"""Layered story memory (Phase 3).

Layers, from most to least important, all fitted to a token budget:
  1. Instructions, plot essentials, characters, author's note  (always)
  2. Recent story text                                         (as much as fits)
  3. Structured state — location, inventory, quests, NPCs, facts
  4. World entries triggered by recent text (pinned first)
  5. Summaries of older story ("story so far")
  6. Recalled moments — FTS5 search of older text relevant to the latest turn

Everything here is branch-safe: summaries and state snapshots hang off
specific messages, and a message has exactly one ancestry, so a summary or
snapshot is only ever used on paths that actually contain it.

Background job (`schedule_update`) after each AI reply:
  - extract the new structured state (JSON-mode call)
  - summarise old text that has scrolled out of the recent window, and merge
    old summaries when the summary layer itself gets large
"""

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass, field

from sqlalchemy import case, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import scene_presence
from .continuity import decision_section, evidence_in_source, numeric_terms, resolution_evidence
from .db import SessionLocal, drain_io
from .context_budget import (
    ContextBudgetError, TokenCounter, estimate_text, shorten_to_fit,
    SENTENCE_FINISH_TOKENS,
)
from .models import Adventure, Character, Message, StateSnapshot, Summary, WorldEntry
from .observations import observation_reference, scene_observation_start, valid_remembered
from .prompting import (
    continuation_task,
    KEYWORD_SCAN_WINDOW,
    active_world_entries,
    build_messages,
    character_section,
    essentials_section,
    format_user_turn,
    instructions,
    pacing_note,
    people_section,
    recall_section,
    state_section,
    summary_section,
    world_section,
)
from .schemas import ContextReport, ContextSection, StoryState
from .story import load_path

log = logging.getLogger("nexus.memory")

CHARS_PER_TOKEN = 3.5  # conservative English estimate; real tokenisers vary by model
MSG_OVERHEAD = 4  # chat-template tokens per message
REPLY_SAFETY = 128
MIN_RECENT = 4  # always keep at least this many latest messages verbatim

STATE_FRAC = 0.08
WORLD_FRAC = 0.20
SUMMARY_FRAC = 0.20
RECALL_FRAC = 0.08
RECALL_LIMIT = 4
RECALL_EXCERPT_CHARS = 700
RECALL_NEAR_TOKENS = 24000  # verbatim text this close to the turn is not re-quoted

# Summarisation
KEEP_RAW_FRAC = 0.45  # newest share of the budget never summarised
CHUNK_MIN_TOKENS = 700
CHUNK_MAX_TOKENS = 1400
MAX_CHUNKS_PER_RUN = 4
MAX_CATCHUP_CHUNKS = 16  # text already outside the window: catch up in fewer prompt rebuilds
PREEMPT_START_FRAC = 0.85  # share of the budget the story must reach before pre-emptive summaries
MERGE_GROUP = 4

STOPWORDS = set(
    """about above after again against along also among another around because been before being below between both
    cannot could does doing down during each even every from further have having here hers herself himself into itself
    just like more most much must myself never only other ours over same shall should some such than that their theirs
    them themselves then there these they this those through under until upon very want what when where which while whom
    whose will with would your yours yourself yourselves said says look looks back toward towards still something nothing
    seems seem continue""".split()
)


def est_tokens(s: str) -> int:
    return estimate_text(s)


def msg_tokens(m: Message) -> int:
    return est_tokens(m.content) + MSG_OVERHEAD


# ------------------------------------------------------------------ loading


async def load_summaries(session: AsyncSession, adventure_id: str) -> list[Summary]:
    rows = await session.execute(select(Summary).where(Summary.adventure_id == adventure_id))
    return list(rows.scalars().all())


async def load_snapshots(session: AsyncSession, adventure_id: str) -> list[StateSnapshot]:
    rows = await session.execute(select(StateSnapshot).where(StateSnapshot.adventure_id == adventure_id))
    return list(rows.scalars().all())


def summary_chain(path: list[Message], summaries: list[Summary]) -> list[tuple[Summary, int, int]]:
    """Non-overlapping summaries covering the path from its start, as
    (summary, start_pos, end_pos). At each step take the summary that
    reaches furthest."""
    pos = {m.id: i for i, m in enumerate(path)}
    by_start: dict[int, list[tuple[Summary, int, int]]] = {}
    for s in summaries:
        if s.start_id in pos and s.end_id in pos and pos[s.start_id] <= pos[s.end_id]:
            by_start.setdefault(pos[s.start_id], []).append((s, pos[s.start_id], pos[s.end_id]))
    chain, p = [], 0
    while p in by_start:
        best = max(by_start[p], key=lambda t: (t[2], t[0].level))
        chain.append(best)
        p = best[2] + 1
    return chain


def current_snapshot(path: list[Message], snapshots: list[StateSnapshot]) -> StateSnapshot | None:
    by_msg: dict[str, StateSnapshot] = {}
    for s in sorted(snapshots, key=lambda s: s.created_at.replace(tzinfo=None)):
        by_msg[s.message_id] = s  # latest wins (a user edit overrides an auto one)
    for m in reversed(path):
        if m.id in by_msg:
            return by_msg[m.id]
    return None


async def nearest_snapshot(session: AsyncSession, adventure_id: str, path: list[Message]) -> StateSnapshot | None:
    """Read only the winning snapshot's JSON, ordered by exact path ancestry."""
    if not path:
        return None
    base = select(StateSnapshot).where(StateSnapshot.adventure_id == adventure_id)
    tie_break = ((StateSnapshot.source == "user").desc(), StateSnapshot.created_at.desc(), StateSnapshot.id.desc())
    # The common case uses a small indexed lookup. For a long untracked gap,
    # SQLite's JSON array gives exact path ordering with one bind and one query.
    ranks = {m.id: i for i, m in enumerate(path[-64:])}
    snap = await session.scalar(base.where(StateSnapshot.message_id.in_(ranks)).order_by(
        case(ranks, value=StateSnapshot.message_id).desc(), *tie_break).limit(1))
    if snap is not None or len(path) <= 64:
        return snap
    ancestors = func.json_each(json.dumps([m.id for m in path[:-64]])).table_valued("key", "value")
    return await session.scalar(base.join(ancestors, StateSnapshot.message_id == ancestors.c.value)
                                .order_by(ancestors.c.key.desc(), *tie_break).limit(1))


# ------------------------------------------------------------------ recall (FTS5)


def _terms(s: str, limit: int = 14) -> list[str]:
    seen, out = set(), []
    for w in re.findall(r"[A-Za-z][A-Za-z'\-]{3,}", s):
        lw = w.lower().strip("'-")
        if lw in STOPWORDS or lw in seen or len(lw) < 4:
            continue
        seen.add(lw)
        out.append(lw)
    # Prefer rarer-looking words: proper nouns and long words first.
    out.sort(key=lambda w: -len(w))
    return out[:limit]


def fts_query(s: str) -> str | None:
    terms = _terms(s)
    return " OR ".join(f'"{t}"' for t in terms) if terms else None


async def recall(
    session: AsyncSession, adventure_id: str, query_texts: list[str], eligible: dict[str, int], limit: int,
    *, characters=(), world=(), state=None,
) -> list[Message]:
    """Compatibility facade for branch-scoped lexical + local CPU recall."""
    from .semantic_recall import hybrid_recall_with_evidence
    return [record.message for record in await hybrid_recall_with_evidence(
        session, adventure_id, query_texts, eligible, limit,
        characters=characters, world=world, state=state)]


_ORDINAL_WORDS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")
_ORDER = r"(?:" + "|".join(_ORDINAL_WORDS) + r"|earliest|last|latest|[1-9]\d?(?:st|nd|rd|th))"
_PLAYER_ORDINAL = re.compile(
    rf"\b({_ORDER})\s+(question|turn|action|line|words?)\b", re.I)
_OPENING = re.compile(r"\b(?:at|from|back in) the (?:beginning|start) of (?:the|our|this) story\b", re.I)


def _ordinal_index(word: str) -> int:
    word = word.lower()
    if word in ("last", "latest"):
        return -1
    if word == "earliest":
        return 0
    return int(word[:-2]) - 1 if word[0].isdigit() else _ORDINAL_WORDS.index(word)


def _ordinal_label(number: int) -> str:
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th") if not 11 <= number % 100 <= 13 else "th"
    return f"{number}{suffix}"


def ordinal_recall(path: list[Message], query: str) -> list[tuple[Message, str]]:
    """Count player entries on the branch, not top search results or an old prefix."""
    match = _PLAYER_ORDINAL.search(query)
    if not (match or _OPENING.search(query)):
        return []
    slot = _ordinal_index(match[1]) if match else 0
    kind = match[2].lower() if match else "turn"
    player, matches = [], []
    questions = actions = lines = 0
    for m in path:
        if m.role != "user":
            continue
        label = f"Player's {_ordinal_label(len(player) + 1)} turn of the whole story"
        is_speech = m.action_type == "say"
        is_question = is_speech and "?" in m.content
        is_action = m.action_type == "do"
        if is_question:
            questions += 1
            label += f" and {_ordinal_label(questions)} question they ever asked"
        if is_action:
            actions += 1
        if is_speech:
            lines += 1
        entry = (m, label)
        player.append(entry)
        if (kind == "turn" or (kind == "question" and is_question) or (kind == "action" and is_action)
                or (kind in ("line", "word", "words") and is_speech)):
            if kind == "action":
                entry = (m, f"{label} and {_ordinal_label(actions)} recorded Do entry (attempt, not outcome)")
            if kind in ("line", "word", "words"):
                entry = (m, f"{label} and {_ordinal_label(lines)} recorded Say entry")
            matches.append(entry)
    if not matches or slot >= len(matches):
        return []
    selected = [matches[slot]]
    if slot == 0 and kind in ("turn", "question"):
        # Retain the preceding opening context for a first-question request.
        selected.extend(entry for entry in player[:2] if entry[0] is not selected[0][0])
    return [(m, f"{label} (original player text): {_source_slice(m.content, 0, 480)}") for m, label in selected]


_DIALOGUE_RECALL = re.compile(
    rf"\b({_ORDER})\b[^?!\n]{{0,100}}\b(?:questions?|said|say|ask(?:ed)?|told|tell|dialogue|words?|lines?)\b"
    rf"|\b(?:questions?|said|say|ask(?:ed)?|told|tell|dialogue|words?|lines?)\b[^?!\n]{{0,100}}\b({_ORDER})\b", re.I)
_NPC_SPEAKER_QUERY = re.compile(r"\b(?:what did|what were|what was)\b", re.I)


def character_dialogue_recall(path: list[Message], characters: list[Character], query: str):
    """Find exact speech on this path, with conservative addressee attribution.

    A name merely occurring after the fact is not proof someone heard a line.
    Use explicit address, or the sole named character on both sides of a turn;
    if the reply introduces/mentions multiple characters, do not guess.
    Returns None when this isn't a supported character-specific query.
    """
    order = _DIALOGUE_RECALL.search(query)
    if not order:
        return None
    from .prompting import _names

    owners: dict[str, set[str]] = {}
    for c in characters:
        if c.is_player or not c.name.strip():
            continue
        forms = _names(c) + [c.name.split()[-1]]
        for form in forms:
            if len(form.strip()) >= 2:
                owners.setdefault(form.strip().casefold(), set()).add(c.name)
    if not owners:
        return None
    names = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(k) for k in sorted(owners, key=lambda k: (-len(k), k)))
                       + r")(?!\w)", re.I)

    def mentions(content):
        return {c for m in names.finditer(content) for c in owners.get(m[0].casefold(), ())}

    targets = mentions(query)
    if len(targets) != 1:
        return None
    target = next(iter(targets))
    question_only = bool(re.search(r"\bquestions?\b", query, re.I))
    slot = _ordinal_index(order[1] or order[2])
    target_forms = "(?:" + "|".join(re.escape(form) for form, identities in owners.items()
                                      if identities == {target}) + ")"
    if _NPC_SPEAKER_QUERY.search(query) and re.search(
        rf"(?<!\w){target_forms}(?:['’]s\b|\s+(?:(?:at|for) first\s+)?(?:say|ask|tell)\b)", query, re.I
    ):
        return _npc_dialogue_recall(path, target, target_forms, slot, question_only)
    latest = slot == -1
    out = []
    slots = range(len(path) - 1, -1, -1) if latest else range(len(path))
    for i in slots:
        m = path[i]
        if m.role != "user" or m.action_type != "say" or (question_only and "?" not in m.content):
            continue
        before = path[i - 1] if i and path[i - 1].role == "ai" else None
        after = path[i + 1] if i + 1 < len(path) and path[i + 1].role == "ai" else None
        addressed = mentions(m.content.split(",", 1)[0]) if "," in m.content else set()
        explicit = addressed == {target} and bool(names.fullmatch(m.content.split(",", 1)[0].strip()))
        inferred = (after is not None and mentions(after.content) == {target}
                    and before is not None and target in mentions(before.content))
        if not (explicit or inferred):
            continue
        # Clip only exceptionally long turns, and label the result honestly.
        text = _source_slice(m.content, 0, 650)
        quote = "Verbatim player dialogue" if text == m.content else "Player dialogue excerpt"
        which = "latest matching passage" if latest else f"{_ordinal_label(len(out) + 1)} matching passage"
        clue = "direct address" if explicit else "nearby narration suggests this addressee"
        out.append((m, f"Character-specific dialogue evidence for {target} ({which}; {clue}). {quote}: {text}"))
        if latest or len(out) > slot:
            break
    # Put the requested match first so a tight recall budget won't hide it.
    return out[-1:] + out[:-1][:2] if len(out) > slot or latest else []


def _npc_dialogue_recall(path, target, forms, slot, question_only):
    from .recall import dialogue_spans

    speaker = rf"(?<!\w){forms}(?!\w)\s+(?:said|says|asked|asks|replied|replies|whispered|whispers|answered|answers)"
    before = re.compile(speaker + r"\s*[, :]?\s*$", re.I)
    after = re.compile(r"^\s*[,—–-]?\s*" + speaker + r"\b", re.I)
    matches = []
    for m in path:
        if m.role != "ai" and m.action_type != "story":
            continue
        for quote in dialogue_spans(m.content):
            if question_only and "?" not in quote[0]:
                continue
            if not (before.search(m.content[max(0, quote.start() - 140):quote.start()])
                    or after.search(m.content[quote.end():quote.end() + 140])):
                continue
            matches.append((m, quote))
            if slot >= 0 and len(matches) > slot:
                break
        if slot >= 0 and len(matches) > slot:
            break
    if not matches or slot >= len(matches):
        return []
    m, quote = matches[slot]
    text = _source_slice(m.content, max(0, quote.start() - 70), quote.end() + 70)
    which = "latest" if slot == -1 else _ordinal_label(slot + 1)
    return [(m, f"{which.capitalize()} matching dialogue with {target} named as speaker "
                f"(listener not established by the match): {text}")]


_VISIT_QUERY = re.compile(
    r"\b(?:when did (?:i|we)|do you remember when (?:i|we))\s+(?:(last|first)\s+)?"
    r"(?:visit\s+|arrive\s+(?:at|in)\s+|enter\s+|go to\s+|return to\s+)"
    r"([^?\n]{2,80})[?.!]*$", re.I)
_ARRIVAL = (r"\byou\s+(?:arriv(?:e|ed)\s+(?:at|in)|reach(?:ed)?|enter(?:ed)?|"
            r"return(?:ed)?\s+to|step(?:ped)?\s+into|walk(?:ed)?\s+into)\s+")


def location_visit_recall(path: list[Message], query: str) -> tuple[Message, str] | None:
    """Find a witnessed arrival rather than dating a later mention of a place.

    No timestamps are inferred. The original passage supplies the time and
    context; unsupported phrasing still gets regular hybrid recall.
    """
    match = _VISIT_QUERY.search(query.strip().rstrip("?.!"))
    if not match:
        return None
    order, location = match.groups()
    location = location.strip()
    name = re.sub(r"^the\s+", "", location, flags=re.I)
    if not name:
        return None
    arrival = re.compile(_ARRIVAL + r"(?:the\s+)?" + re.escape(name) + r"(?!\w)", re.I)
    first = (order or "").casefold() == "first"
    for m in path if first else reversed(path):
        if m.role != "ai" and m.action_type != "story":
            continue
        hit = arrival.search(m.content)
        if hit:
            start = max(0, hit.start() - 110)
            excerpt = m.content[start : hit.end() + 260]
            if start:
                excerpt = "…" + excerpt
            if hit.end() + 260 < len(m.content):
                excerpt += "…"
            kind = "Earliest" if first else "Most recent"
            return m, f"{kind} explicit arrival at {location} (original passage excerpt): {excerpt}"
    return None


def _excerpt(m: Message, query_text: str) -> str:
    from .recall import quote_pattern, quoted_phrases

    content = m.content
    if len(content) <= RECALL_EXCERPT_CHARS:
        return content
    for phrase in quoted_phrases(query_text):
        if phrase and (hit := quote_pattern(phrase).search(content)):
            return _source_slice(content, max(0, hit.start() - RECALL_EXCERPT_CHARS // 3),
                                 max(hit.end(), hit.start() + RECALL_EXCERPT_CHARS * 2 // 3))
    terms = _terms(query_text)
    if not terms:
        return _source_slice(content, 0, RECALL_EXCERPT_CHARS)
    words = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(t) for t in terms) + r")(?!\w)", re.I)
    hits = [(hit.start(), hit[0].casefold()) for hit in words.finditer(content)]
    # One sliding window, rather than rescanning all hits for every term.
    left, best, start = 0, 0, 0
    counts: dict[str, int] = {}
    for pos, term in hits:
        counts[term] = counts.get(term, 0) + 1
        while pos - hits[left][0] >= RECALL_EXCERPT_CHARS * 2 // 3:
            _, old = hits[left]
            counts[old] -= 1
            if counts[old] == 0:
                del counts[old]
            left += 1
        if len(counts) > best:
            best, start = len(counts), max(0, hits[left][0] - RECALL_EXCERPT_CHARS // 3)
    return _source_slice(content, start, start + RECALL_EXCERPT_CHARS)


def _source_slice(content: str, start: int, end: int) -> str:
    return ("…" if start else "") + content[start:end] + ("…" if end < len(content) else "")


def _recall_source(message, excerpt):
    # Historical search returns raw passage text, without the original chat
    # role. Keep a question or an attempted action distinct from an outcome.
    if message.role == "user":
        label = {"do": "Player Do (check narration for outcome)",
                 "say": "Player speech (claims may be unconfirmed)",
                 "story": "Player STORY (canon at that point)"}.get(message.action_type)
        if label:
            return f"{label}: {excerpt}"
    return excerpt


_RELATIVE_EVENT = re.compile(
    r"\b(?:what (?:happened|came)|what did (?:i|we|you) do) "
    r"(?:(?:right|just|immediately) )?(before|after)\s+(.{3,400})", re.I)
_REFERENCE = re.compile(r"\b(?:it|them|(?:that|this) (?:one|place|thing|person|time)|back then)\b", re.I)
_QUESTION_FRAME = re.compile(r"\b(?:who|what|where|when|why|how|remember|recall)\b", re.I)
_HISTORY_REQUEST = re.compile(
    r"\b(?:who|what|where|when|why|how)\b[^.!?\n]{0,42}?\b(?:did|was|were|had)\b"
    r"|\b(?:remember|recall|word for word|verbatim|last time|back then)\b", re.I)


def _referent_hint(path, query):
    from .recall import _terms as search_terms

    # A bounded hint for a sparse follow-up, not an assertion of co-reference.
    if not (_REFERENCE.search(query) and _QUESTION_FRAME.search(query)) or len(search_terms(query)) > 2:
        return None, ""
    for message in reversed(path[-5:]):
        if message.role != "user":
            continue
        topic = message.content[:220].strip()
        if search_terms(topic) and not _REFERENCE.search(topic):
            return message.id, topic
    return None, ""


def _path_evidence(message, position, reason):
    from .recall import RecallEvidence
    return RecallEvidence(message, message.id, reason, (), (), position,
                          retrieval_mode="branch_path").as_dict()


# ------------------------------------------------------------------ context


WINDOW_STEP_FRAC = 0.25  # when the window must move, move it this share of its size at once


def _anchor_start(path: list[Message], start: int, min_start: int, window_room: int) -> int:
    """Make the verbatim window's first message stable across turns.

    The model server reuses its KV cache only for an identical prompt
    prefix. If the window slid forward a message every turn, the whole
    (possibly 100K-token) prompt would be re-read each turn. Instead the
    start snaps to fixed boundaries every ~25% of the window, so it moves
    rarely and in one jump."""
    if start == 0:
        return 0
    step = max(1, int(window_room * WINDOW_STEP_FRAC))
    cum = 0
    prev_bucket = 0
    for i, m in enumerate(path):
        if i >= start and cum // step > prev_bucket:
            return min(i, min_start)
        prev_bucket = cum // step
        cum += msg_tokens(m)
    return start


@dataclass
class BuiltContext:
    messages: list[dict]
    report: ContextReport | None
    summaries_used: set[str] = field(default_factory=set)
    snapshot: StateSnapshot | None = None
    recent_count: int = 0


def _fit_prompt(adv, path, recent, characters, picked_world, state, sum_texts, rec_texts,
                adult_mode, counter, budget, canon_text="", observed=""):
    """Keep the normal prompt byte-for-byte when it fits; project only on pressure.

    There is deliberately no 'minimum four messages' exemption. The latest
    player turn and instructions are indivisible. Current state/narration get
    room before old lore; all projections are strings, never ORM mutations.
    """
    note = adv.authors_note.strip()
    recent_text = " ".join(m.content for m in recent[-KEYWORD_SCAN_WINDOW:])
    blocks = {
        "essentials": essentials_section(adv), "characters": character_section(characters),
        "world": world_section(picked_world), "state": state_section(state), "decisions": decision_section(path),
        "people": people_section(characters, state, recent_text),
        "pacing": pacing_note(recent, state),
        "summaries": summary_section(sum_texts), "recalled": recall_section(rec_texts), "canon": canon_text,
        "observations": observed,
        "note": f"(Author's note: {note} — style guidance for the narrator; follow it, never mention it.)" if note else "",
    }
    history_overrides = {}

    def render(rows, overrides):
        return build_messages(adv, rows, characters, picked_world, state=state, summaries=sum_texts,
                              recalled=rec_texts, adult_mode=adult_mode, section_overrides=overrides,
                              history_overrides=history_overrides)

    # On Continue a long-ago user turn is history, not a mandatory new
    # action. Pulling it back can undo the anchored window and evict the
    # latest narration (or turn the old action into the final user role).
    latest_user = path[-1] if path and path[-1].role == "user" else None
    if path and not recent:
        recent = path[-1:]
    messages = render(recent, blocks)
    if counter(messages) <= budget:
        return messages, recent, blocks, history_overrides

    kept = [latest_user] if latest_user is not None else []
    fitted = {key: "" for key in blocks}
    fitted["canon"] = canon_text  # player corrections are not silently projected away
    mandatory = render(kept, fitted)
    if counter(mandatory) > budget:
        raise ContextBudgetError(
            f"Instructions and newest player action{' plus canon corrections' if canon_text else ''} need {counter(mandatory)} prompt tokens "
            f"({counter.method}); only {max(0, budget)} are available. "
            "Increase the context window, reduce response length, or explicitly edit those inputs."
        )

    positions = {id(m): i for i, m in enumerate(path)}
    def order(m):
        return positions[id(m)]

    def add_block(key, fraction):
        original = blocks[key]
        if not original:
            return
        limit = min(budget, counter(render(kept, fitted)) + max(0, int(budget * fraction)))

        def fits(value):
            fitted[key] = value
            return counter(render(kept, fitted)) <= limit

        fitted[key] = shorten_to_fit(original, fits)

    # Under pressure distribute room rather than letting one oversized field
    # starve all other canon. In an ordinary window none of this path runs.
    # Keep the actual ending before optional notes can crowd it out.
    newest_ai = next((m for m in reversed(recent) if m.role == "ai"), None)
    if newest_ai is not None:
        kept.append(newest_ai)
        kept.sort(key=order)
        limit = min(budget, counter(mandatory) + int(budget * .34))

        def fits_history(value):
            history_overrides[newest_ai.id] = value
            return counter(render(kept, fitted)) <= limit

        history_overrides[newest_ai.id] = shorten_to_fit(newest_ai.content, fits_history, tail=True)
        if not history_overrides[newest_ai.id]:
            kept.remove(newest_ai)
    if blocks["decisions"]:
        before = counter(render(kept, fitted))
        fitted["decisions"] = blocks["decisions"]
        if counter(render(kept, fitted)) > min(budget, before + int(budget * .14)):
            fitted["decisions"] = ""
    add_block("state", .14)
    add_block("pacing", .03)
    add_block("essentials", .24)
    add_block("characters", .16)
    add_block("people", .10)
    add_block("note", .06)
    add_block("world", .10)
    add_block("summaries", .12)
    add_block("recalled", .18)
    add_block("observations", .08)
    retained = {id(m) for m in kept}
    for message in reversed(recent):
        if id(message) in retained:
            continue
        trial = sorted(kept + [message], key=order)
        # The omitted huge head should not sneak back in via its empty override.
        history_overrides.pop(message.id, None)
        if counter(render(trial, fitted)) <= budget:
            kept = trial
    messages = render(kept, fitted)
    if counter(messages) > budget:  # fail closed even for non-monotonic counters
        raise ContextBudgetError("The fully formatted prompt does not fit the context budget")
    return messages, kept, fitted, history_overrides


_EXPERIENCE_STATE_KEYS = {
    'rpg_adventure': ('inventory', 'quests', 'conditions'),
    'character_roleplay': ('relationships', 'promises'),
    'story_cowriting': ('threads', 'promises'),
    'world_simulation': ('factions', 'places', 'schedules', 'events', 'quests'),
}
_EXPERIENCE_FOCUS_LIMIT = 6


def _experience_focus(experience, state, source_path, request, messages, fitted_state):
    """Move relevant existing records forward; never add a new memory writer.

    Split only a fully retained snapshot projection. Reconstructing a state
    block already shortened by the fitter could displace required context or
    silently restore rows that were not admitted to this prompt.
    """
    keys = _EXPERIENCE_STATE_KEYS.get(experience)
    if not keys:
        return '', fitted_state, []
    from .recall import _terms, _tokens

    # An actual new request wins over the previous scene. Continue can use
    # the last saved narration, not a stale player request or tracked clock.
    latest = source_path[-1] if source_path else None
    scene = latest.content[-1600:] if latest and latest.role == 'ai' else ''
    scope = request[:4000] if request else scene
    scope_words = ' ' + ' '.join(_tokens(scope)) + ' '
    terms = set(_terms(scope))

    def names_match(label):
        parts = _tokens(label)
        return bool(parts and set(parts).intersection(terms) and ' ' + ' '.join(parts) + ' ' in scope_words)

    def content_matches(value):
        # A whole label or two meaningful words, not a single incidental
        # token shared by unrelated threads, events or inventory records.
        return len(terms.intersection(_terms(value))) >= 2

    focused, remainder = {}, dict(state or {})
    left = _EXPERIENCE_FOCUS_LIMIT
    if state and fitted_state == state_section(state):
        for key in keys:
            rows = state.get(key)
            if isinstance(rows, dict):
                hits = [name for name, value in rows.items() if value and names_match(name)][:left]
                if hits:
                    focused[key] = {name: rows[name] for name in hits}
                    remainder[key] = {name: value for name, value in rows.items() if name not in focused[key]}
            elif isinstance(rows, list):
                hits = [i for i, value in enumerate(rows) if content_matches(value) or
                        (key == 'inventory' and names_match(value))][:left]
                if hits:
                    focused[key] = [rows[i] for i in hits]
                    remainder[key] = [value for i, value in enumerate(rows) if i not in hits]
            if key in focused:
                left -= len(focused[key])
                if not left:
                    break
    focus = state_section(focused, heading='Experience focus (tracked; check latest prose)')
    source_ids = []
    # The narrative status writer is saved AI/STORY prose, never the user's
    # unsaved action, tracker, or script ledger. Surface only requested
    # fields that are missing from the otherwise fitted prompt.
    if experience == 'rpg_adventure' and request and left and len(source_path) > 1:
        from .narrative_status import project
        already_rendered = '\n'.join(row['content'] for row in messages)
        status_rows = []
        for entry in reversed(project(source_path).fields):
            label = ' / '.join(entry.path)
            if entry.visibility != 'known' or not names_match(entry.path[-1]):
                continue
            value = entry.value if isinstance(entry.value, str) else json.dumps(entry.value, ensure_ascii=False)
            if len(value) > 240 or (label in already_rendered and value in already_rendered):
                continue
            status_rows.append(f'- {entry.section} / {label}: {value}')
            source_ids.append(entry.message_id)
            if len(status_rows) == left:
                break
        if status_rows:
            focus = '\n\n'.join(filter(None, (focus,
                '## Latest explicit status reports\nSaved passage values, not new outcomes. '
                'Player canon and later prose take precedence.\n' + '\n'.join(status_rows))))
    return focus, state_section(remainder) if focused else fitted_state, source_ids


def _field_adjustment(source_id, field_name, original, projected, *, section):
    """Describe prompt-only loss at its source, without retaining extra originals."""
    if not original or original in projected:
        return None
    # Prefix projections are used for fields. A unique leading probe locates
    # partially retained fields even after labels/macros have been formatted.
    probe = original[:min(24, len(original))]
    pos = projected.find(probe)
    retained = 0
    if pos >= 0:
        while retained < len(original) and pos + retained < len(projected) and original[retained] == projected[pos + retained]:
            retained += 1
    return {"source_id": source_id, "field": field_name, "section": section,
            "status": "shortened" if retained else "omitted", "reason": "context_budget",
            "original_tokens": est_tokens(original), "included_tokens": est_tokens(original[:retained])}


async def build_context(
    session: AsyncSession,
    adv: Adventure,
    path: list[Message],
    characters: list[Character],
    world: list[WorldEntry],
    *,
    token_counter: TokenCounter | None = None,
    retry_canon: list[dict] | None = None,
    question: str = "",
    inspect_context: bool = True,
    prefix_only: bool = False,
) -> BuiltContext:
    counter = token_counter or TokenCounter()
    characters = visible_characters(characters, path)
    framing_reserve = REPLY_SAFETY + counter.finish_overhead([])
    reserve = adv.max_tokens + SENTENCE_FINISH_TOKENS + framing_reserve
    budget = adv.context_tokens - reserve
    sections: list[ContextSection] = []

    def add_section(name: str, content: str, detail: str = "") -> int:
        t = est_tokens(content)
        if content:
            sections.append(ContextSection(name=name, tokens=t, content=content, detail=detail))
        return t

    from .settings import get_setting  # local: avoid import cycle at module load

    adult_mode = bool(await get_setting("adult_mode", False))

    # Layer 1 — fixed
    fixed = MSG_OVERHEAD * 3
    fixed += add_section("Instructions", instructions(adv, adult_mode))
    fixed += add_section("Plot essentials", essentials_section(adv))
    canon_rows = [row for message in path for row in (message.canon or [])] + list(retry_canon or [])
    canon_text = ""
    if canon_rows:
        facts = [row["text"] for row in canon_rows]
        canon_text = ("## Player-confirmed canon\n"
                      "These facts override conflicting earlier prose and automatic memory. "
                      "Later corrections win if they conflict. Continue from the corrected facts; do not quote the notes.\n"
                      + json.dumps(facts, ensure_ascii=False))
        fixed += est_tokens(canon_text)
    fixed += add_section("Characters", character_section(characters), f"{len(characters)} card(s)")
    note = adv.authors_note.strip()
    fixed += add_section("Author's note", f"[Author's note: {note}]" if note else "")

    # Layer 2 (minimum) — always keep the newest messages
    n = len(path)
    min_start = max(0, n - MIN_RECENT)
    min_recent_tokens = sum(msg_tokens(m) for m in path[min_start:])

    # Layer 3 — state
    snap = scene_snapshot(adv, path, characters, await nearest_snapshot(session, adv.id, path))
    state = {k: v for k, v in snap.state.items() if k != "_history"} if snap else None
    stale_fields = set()
    if state is not None and snap is not None:
        # A snapshot describes its own passage, not a later scene when
        # tracking is still running, disabled, or failed. Keep durable memory.
        for message in reversed(path):
            if message.id == snap.message_id:
                break
            if message.role == "ai" or (snap.source != "user" and message.role == "user"
                                        and message.action_type == "story"):
                stale_fields = {"location", "time", "scene", "present", "positions", "mood", "pacing"}
                state = {key: value for key, value in state.items() if key not in stale_fields}
                break
    if state is not None:
        state = relevant_state(state, " ".join(msg.content for msg in path[-KEYWORD_SCAN_WINDOW:]))
        # An old destination must not place someone offscreen after a
        # confirmed return. Keep the snapshot intact for undo and inspection.
        if state.get("present") and isinstance(state.get("whereabouts"), dict):
            here = {str(name).strip().casefold() for name in state["present"]}
            state["whereabouts"] = {k: v for k, v in state["whereabouts"].items()
                                    if k.strip().casefold() not in here}
    state_text = state_section(state)
    cap = int(budget * STATE_FRAC)
    # Over budget: drop the oldest key events, then the oldest facts. Open
    # promises, unresolved plotlines and relationships are never trimmed here.
    while state and est_tokens(state_text) > cap and (state.get("events") or state.get("facts")):
        key = "events" if state.get("events") else "facts"
        state[key] = state[key][1:]
        state_text = state_section(state)
    state_tokens = est_tokens(state_text)

    # Layer 4 — world entries (pinned first, then by recency of mention)
    recent_text = " ".join(m.content for m in path[-KEYWORD_SCAN_WINDOW:])
    triggered = active_world_entries(world, recent_text)
    triggered.sort(key=lambda e: (not e.always_on,))
    picked_world, world_tokens, cap = [], 0, int(budget * WORLD_FRAC)
    for e in triggered:
        t = est_tokens(f"- {e.name} ({e.kind}): {e.content}")
        if world_tokens + t > cap:
            continue
        picked_world.append(e)
        world_tokens += t
    skipped_world = [e.name for e in triggered if e not in picked_world]

    remaining = budget - fixed - state_tokens - world_tokens - min_recent_tokens

    # Layer 5 — summaries: decide how much room to hold back for them
    chain = summary_chain(path, await load_summaries(session, adv.id))
    chain_tokens = sum(est_tokens(s.content) for s, _, _ in chain)
    summary_hold = min(chain_tokens, int(budget * SUMMARY_FRAC))
    recall_hold = int(budget * RECALL_FRAC) if n > MIN_RECENT else 0

    # Layer 2 (rest) — fill recent history newest → oldest
    start = min_start
    hist_room = remaining - summary_hold - recall_hold
    window_room = hist_room + min_recent_tokens
    while start > 0 and hist_room - msg_tokens(path[start - 1]) >= 0:
        hist_room -= msg_tokens(path[start - 1])
        start -= 1
    start = _anchor_start(path, start, min_start, window_room)

    # Pick summaries ending before the recent window. A summary straddling
    # the boundary is used and the raw messages it covers are dropped.
    used_summaries: list[tuple[Summary, int, int]] = []
    for s, a, b in chain:
        if a >= start:
            break
        used_summaries.append((s, a, b))
        if b >= start:
            start = b + 1
            break
    # Trim oldest summaries if the layer overflows its cap.
    cap = int(budget * SUMMARY_FRAC)
    while used_summaries and sum(est_tokens(s.content) for s, _, _ in used_summaries) > cap:
        used_summaries.pop(0)
    sum_texts = [s.content for s, _, _ in used_summaries]
    sum_tokens = est_tokens(summary_section(sum_texts))
    covered_end = used_summaries[-1][2] if used_summaries else -1

    # Give unused summary room back to history — but only for messages no
    # summary covers (avoid saying things twice).
    leftover = remaining - sum_tokens - recall_hold - sum(msg_tokens(m) for m in path[start:min_start])
    while start > covered_end + 1 and leftover - msg_tokens(path[start - 1]) >= 0:
        leftover -= msg_tokens(path[start - 1])
        start -= 1

    # Returning unused space above can undo the cache boundary and evict the
    # whole prefix on the next turn. Anchor only a genuinely sliding window.
    if start > covered_end + 1 and start < min_start:
        start = _anchor_start(path, start, min_start, budget)

    # Layer 6 — recall of relevant earlier moments. Text older than the
    # window always qualifies. When a long story still fits verbatim, its
    # distant part qualifies too: models use facts buried deep in a very long
    # context poorly, so the relevant excerpt is repeated next to the turn.
    recalled_msgs: list[Message] = []
    rec_texts: list[str] = []
    recall_evidence = []  # kept one-to-one with the rendered excerpts
    recall_diagnostics = {"status": "not_requested", "recall_mode": "lexical_alias_concept"}
    # Continue has no new user message. Replaying an old question here can
    # promote its own wording to evidence and rerun a whole-history search.
    live_request = question or (path[-1].content if path and path[-1].role == "user" else "")
    # Exclude the question being dispatched from its own historical evidence.
    source_path = path if question or not path or path[-1].role != "user" else path[:-1]
    from .recall import _terms as recall_terms, _tokens as recall_tokens, quoted_phrases
    relative = _RELATIVE_EVENT.search(live_request)
    topic_id, topic = _referent_hint(source_path, live_request) if not relative else (None, "")
    explicit_lookup = bool(relative or quoted_phrases(live_request) or _PLAYER_ORDINAL.search(live_request)
                           or _OPENING.search(live_request) or _HISTORY_REQUEST.search(live_request) or topic)
    positions = {m.id: i for i, m in enumerate(source_path)}
    seen = set()
    # A priority is not permission to dump every pin. Use the actual request
    # (not the prior narration as a fallback) and score the selected text,
    # never the full source when the player only marked an excerpt.
    pin_query = (f"{live_request} {topic}" if topic else live_request) if live_request else ""
    query_terms = set(recall_terms(pin_query))
    scene_start = scene_observation_start(path)
    matching_pins = []
    if query_terms and not relative:
        for pin in valid_remembered(source_path):
            if pin.observation and pin.observation.get('scope') == 'scene' and pin.index < scene_start:
                continue
            overlap = query_terms.intersection(recall_tokens(pin.text))
            if overlap and (len(overlap) >= 2 or len(query_terms) <= 2):
                matching_pins.append((len(overlap), pin))
        matching_pins.sort(key=lambda pair: (-pair[0], -pair[1].index, pair[1].mark.id))
    cap = min(recall_hold + max(0, leftover), int(budget * RECALL_FRAC) * 2)
    if explicit_lookup or matching_pins:
        cap = max(cap, int(budget * RECALL_FRAC))

    def add_recall(m, excerpt, provenance):
        if m.id in seen or est_tokens(recall_section(rec_texts + [excerpt])) > cap:
            return
        seen.add(m.id)
        recalled_msgs.append(m)
        rec_texts.append(excerpt)
        recall_evidence.append(provenance)

    specific = character_dialogue_recall(source_path, characters, live_request)
    visit = location_visit_recall(source_path, live_request)
    for msg, excerpt in (specific or []) + ([visit] if visit else []):
        add_recall(msg, excerpt, _path_evidence(msg, positions[msg.id], excerpt.split(": ", 1)[0]))
    for m, excerpt in ordinal_recall(source_path, live_request) if not specific else []:
        add_recall(m, excerpt, _path_evidence(m, positions[m.id], excerpt.split(" (original", 1)[0]))
    retained_observations = set()
    for _, pin in matching_pins[:2]:
        if pin.observation:
            retained_observations.add((pin.index, pin.observation['detail']))
            continue
        reason = f"Player-remembered {pin.mark.kind}"
        excerpt = pin.text if pin.mark.selected else _excerpt(pin.passage, pin_query)
        if pin.passage.id in seen:
            continue
        provenance = _path_evidence(pin.passage, pin.index, reason)
        provenance.update(remember_id=pin.mark.id, remember_anchor_id=pin.anchor.id)
        add_recall(pin.passage, f"{reason}: {excerpt}", provenance)

    recall_end = start
    if start == 0:
        near = 0
        recall_end = len(path)
        while recall_end > 0 and near < RECALL_NEAR_TOKENS:
            recall_end -= 1
            near += msg_tokens(path[recall_end])
    recall_end = len(source_path) if explicit_lookup else min(len(source_path), recall_end)
    # Bookkeeping replaces the last user message wholesale. The semantic
    # lookup would be thrown away before the tracker sees it.
    if recall_end and not prefix_only:
        last_ai = next((m.content for m in reversed(path) if m.role == "ai"), "")
        query = relative[2].rstrip("?.! ") if relative else live_request
        # Follow the end of the active scene, especially on a long Continue.
        scene = last_ai[-480:].strip()
        if relative:
            queries = [query]
        elif topic:
            queries = [topic, query]
        else:
            queries = [query, scene] if query else [scene]
        eligible = {m.id: i for i, m in enumerate(path[:recall_end]) if m.id != topic_id}
        from .semantic_recall import hybrid_recall_with_evidence as recall_with_evidence
        evidence = await recall_with_evidence(session, adv.id, queries, eligible, RECALL_LIMIT,
                                              characters=characters, world=world, state=state,
                                              diagnostics=recall_diagnostics,
                                              semantic_query=f"{query}\n{topic}" if topic and not relative else None)
        for rank, evidence_record in enumerate(evidence):
            m = evidence_record.message
            excerpt = _recall_source(m, _excerpt(m, f"{query} {topic}" if topic else query or scene))
            if relative and rank == 0:
                excerpt = "Possible event anchor (passage order, not proof of exact timing): " + excerpt
            add_recall(m, excerpt, evidence_record.as_dict())
            if relative and rank == 0 and m.id in seen:
                direction = relative[1].lower()
                index = positions[m.id] + (-1 if direction == "before" else 1)
                if 0 <= index < len(source_path):
                    adjacent = source_path[index]
                    excerpt_start = max(0, len(adjacent.content) - 480) if direction == "before" else 0
                    verbatim = _source_slice(adjacent.content, excerpt_start, excerpt_start + 480)
                    reason = f"adjacent passage {direction} the candidate anchor in branch order"
                    add_recall(adjacent, f"{reason.capitalize()}: {_recall_source(adjacent, verbatim)}",
                               _path_evidence(adjacent, index, reason))

    recent = path[start:]
    observed = observation_reference(path, " ".join([live_request, *(m.content for m in path[-3:])]),
                                     prioritized=retained_observations, scene_start=scene_start)
    msgs, recent, blocks, history_overrides = _fit_prompt(
        adv, path, recent, characters, picked_world, state, sum_texts, rec_texts,
        adult_mode, counter, budget, canon_text, observed,
    )
    # Some native chat templates have context-dependent framing. Count the
    # finishing task against the actual formatted prefix, not an empty sample.
    for attempt in range(4):
        framing_reserve = REPLY_SAFETY + counter.finish_overhead(msgs)
        reserve = adv.max_tokens + SENTENCE_FINISH_TOKENS + framing_reserve
        final_budget = adv.context_tokens - reserve
        if counter(msgs) <= final_budget:
            budget = final_budget
            break
        budget = min(budget, final_budget)
        msgs, recent, blocks, history_overrides = _fit_prompt(
            adv, path, path[start:], characters, picked_world, state, sum_texts, rec_texts,
            adult_mode, counter, budget, canon_text, observed,
        )
    else:
        raise ContextBudgetError("Context-dependent chat-template framing cannot fit the prompt")

    # Reuse the exact fitted prefix and budgets. Focus may spend unused room,
    # but never shrinks old history, required instructions or other sections.
    if prefix_only:
        return BuiltContext(messages=msgs, report=None, snapshot=snap, recent_count=len(recent))
    baseline_state = blocks['state']
    focus, other_state, focus_sources = _experience_focus(
        adv.effective_experience, state, source_path, live_request, msgs, baseline_state)
    if focus:
        trial_blocks = {**blocks, 'experience_focus': focus, 'state': other_state}
        trial = build_messages(adv, recent, characters, picked_world, state=state, summaries=sum_texts,
                               recalled=rec_texts, adult_mode=adult_mode, section_overrides=trial_blocks,
                               history_overrides=history_overrides)
        trial_framing = REPLY_SAFETY + counter.finish_overhead(trial)
        trial_reserve = adv.max_tokens + SENTENCE_FINISH_TOKENS + trial_framing
        trial_budget = adv.context_tokens - trial_reserve
        if trial[:-1] == msgs[:-1] and counter(trial) <= trial_budget:
            msgs, blocks = trial, trial_blocks
            framing_reserve, reserve, budget = trial_framing, trial_reserve, trial_budget
            focus_sources = list(dict.fromkeys(([snap.id] if snap and other_state != baseline_state else []) + focus_sources))

    # The tracker can lag by a turn. Keep the last exchange next to the
    # live action when a long reference separates them, using only spare room.
    latest = source_path[-1] if source_path else None
    exchange = ""
    evidence, scene_text = [], ""
    if (latest and latest.role == "ai" and latest in recent and not question
            and (len(msgs[-1]["content"]) - len(live_request) > 1200 or len(recent) > 16)):
        text = history_overrides.get(latest.id, latest.content).strip()
        if text:
            tail = text[-720:]
            if len(text) > len(tail):
                tail = "…" + tail.partition(" ")[2] if " " in tail else "…" + tail
            direction = ("Respond directly to the new action or question." if live_request else
                         "Follow through on the last unfinished action or line of dialogue. "
                         "Earlier player inputs have already been addressed.")
            excerpt = ("## Last narration (already happened)\n" + json.dumps(tail, ensure_ascii=False)
                       + "\nStart AFTER this passage. " + direction + " "
                       "Keep the resulting positions, possessions, relationships and promises consistent. "
                       "Recent events supersede older tracking. Player corrections take priority.")
            trial = build_messages(adv, recent, characters, picked_world, state=state, summaries=sum_texts,
                                   recalled=rec_texts, adult_mode=adult_mode,
                                   section_overrides={**blocks, "latest_exchange": excerpt},
                                   history_overrides=history_overrides)
            framing = REPLY_SAFETY + counter.finish_overhead(trial)
            needed = adv.max_tokens + SENTENCE_FINISH_TOKENS + framing
            if trial[:-1] == msgs[:-1] and counter(trial) + needed <= adv.context_tokens:
                msgs, exchange = trial, excerpt
                framing_reserve, reserve, budget = framing, needed, adv.context_tokens - needed
                from .continuity import scene_evidence
                related = scene_evidence(source_path, live_request, skip=seen)
                if related:
                    past = ("## Earlier scene evidence (oldest first, later changes win)\n"
                            + json.dumps([s for _, s in related], ensure_ascii=False)
                            + "\nKeep claims attributed. Check for later transfers, departures and resolved commitments.")
                    candidate = [*msgs[:-1], {**msgs[-1], "content": msgs[-1]["content"].replace(
                        excerpt, past + "\n\n" + excerpt, 1)}]
                    framing = REPLY_SAFETY + counter.finish_overhead(candidate)
                    needed = adv.max_tokens + SENTENCE_FINISH_TOKENS + framing
                    if counter(candidate) + needed <= adv.context_tokens:
                        msgs, evidence, scene_text = candidate, related, past
                        framing_reserve, reserve, budget = framing, needed, adv.context_tokens - needed

    if not inspect_context:
        # Generation and cache warming need the exact fitted prompt only.
        # Omit the inspector's second walk through every source field.
        return BuiltContext(messages=msgs, report=None, snapshot=snap, recent_count=len(recent))

    # Reconcile against the formatted projection, including layers omitted before
    # final fitting. The inspector must not describe discarded originals as sent.
    sections = []
    adjustments = []
    originals = {
        "Instructions": (instructions(adv, adult_mode), instructions(adv, adult_mode), [adv.id]),
        "Player-confirmed canon": (canon_text, blocks["canon"], [r["id"] for r in canon_rows]),
        "Plot essentials": (essentials_section(adv), blocks["essentials"], [adv.id]),
        "Characters": (character_section(characters), blocks["characters"], [c.id for c in characters]),
        "World": (world_section(triggered), blocks["world"], [e.id for e in triggered]),
        "State": (state_section(snap.state if snap else None), blocks["state"], [snap.id] if snap else []),
        "Experience focus": (blocks.get('experience_focus', ''), blocks.get('experience_focus', ''), focus_sources),
        "Earlier scene evidence": (scene_text, scene_text, [mid for mid, _ in evidence]),
        "Last narration": (exchange, exchange, [latest.id] if exchange else []),
        "Recent decisions": (decision_section(path), blocks["decisions"], []),
        "Summaries": (summary_section([s.content for s, _, _ in chain]), blocks["summaries"], [s.id for s, _, _ in chain]),
        "Characters in focus": (people_section(characters, state, " ".join(m.content for m in path[-KEYWORD_SCAN_WINDOW:])),
                                blocks["people"], [c.id for c in characters if not c.is_player]),
        "Recalled": (recall_section(rec_texts), blocks["recalled"], [m.id for m in recalled_msgs]),
        "Ask observations": (observed, blocks["observations"], []),
        "Pacing": (pacing_note(path[-1:], state), blocks["pacing"], []),
        "Author's note": (f"(Author's note: {note} — style guidance for the narrator; follow it, never mention it.)" if note else "", blocks["note"], [adv.id]),
    }
    for name, (original, projected, ids) in originals.items():
        if not original:
            continue
        retained = baseline_state if name == 'State' else projected
        status = "included" if original == retained else "shortened" if retained else "omitted"
        detail = 'Relevant rows are listed separately under Experience focus.' if name == 'State' and projected != retained else ''
        sections.append(ContextSection(name=name, tokens=est_tokens(projected), content=projected,
                                       original_tokens=est_tokens(original), source_ids=ids, status=status, detail=detail))

    def record(source_id, field_name, original, projected, section):
        adjustment = _field_adjustment(source_id, field_name, original, projected, section=section)
        if adjustment:
            adjustments.append(adjustment)

    record(adv.id, "plot_essentials", adv.plot_essentials.strip(), blocks["essentials"], "Plot essentials")
    record(adv.id, "authors_note", note, blocks["note"], "Author's note")
    from .cards import fill_macros
    player = next((c.name.strip() for c in characters if c.is_player and c.name.strip()), "you")
    for c in characters:
        if not c.name.strip() or getattr(c, "auto_created", False):
            continue
        for field_name in ("name", "description", "appearance", "story_role", "personality", "speech_style", "scenario", "example_dialogue"):
            value = fill_macros((getattr(c, field_name, "") or "").strip(), c.name.strip(), player)
            if field_name == "example_dialogue":
                value = value.replace("<START>", "---").replace("\n", "\n    ")
            record(c.id, field_name, value, blocks["characters"], "Characters")
    for entry in triggered:
        for field_name in ("name", "kind", "content"):
            record(entry.id, field_name, getattr(entry, field_name).strip(), blocks["world"], "World")
    if snap:
        for key, value in snap.state.items():
            rendered = state_section({key: value}).partition("\n")[2]
            record(snap.id, key, rendered, baseline_state, "State")
    included_summaries = {s.id for s, _, _ in used_summaries if s.content in blocks["summaries"]}
    covered_ids = {m.id for _, a, b in used_summaries if _.id in included_summaries for m in path[a:b + 1]}
    for s, _, _ in chain:
        record(s.id, "content", s.content, blocks["summaries"], "Summaries")
    present_ids = {m.id for m in recent}
    for message in path:
        if message.id in covered_ids and message.id not in present_ids:
            continue
        projected = history_overrides.get(message.id, message.content) if message.id in present_ids else ""
        if projected != message.content:
            adjustments.append({"source_id": message.id, "field": "content", "section": "Recent story",
                                "status": "shortened" if projected else "omitted", "reason": "context_budget",
                                "original_tokens": est_tokens(message.content), "included_tokens": est_tokens(projected)})
    for message, excerpt in zip(recalled_msgs, rec_texts):
        record(message.id, "recalled_excerpt", excerpt, blocks["recalled"], "Recalled")
        if len(message.content) > len(excerpt):
            adjustments.append({"source_id": message.id, "field": "content", "section": "Recalled",
                                "status": "shortened", "reason": "recall_excerpt"})
    history_content = "\n\n".join(history_overrides.get(m.id, _render(m)) for m in recent)
    sections.append(ContextSection(name="Recent story", tokens=est_tokens(history_content), content="",
                                   original_tokens=sum(est_tokens(m.content) for m in path),
                                   source_ids=[m.id for m in recent], status="shortened" if any(a["section"] == "Recent story" for a in adjustments) else "included",
                                   detail=f"{len(recent)} of {n} message(s); shortened/omitted text is listed in adjustments"))
    used = counter(msgs)
    formatting = used - sum(s.tokens for s in sections)
    if formatting > 0:
        sections.append(ContextSection(name="Formatting & chat template", tokens=formatting, content="",
                                       detail="Includes separators, action/reference wrappers, and chat-template accounting"))
    warnings = ["Semantic recall diagnostic: " + json.dumps(recall_diagnostics, sort_keys=True)]
    if counter.mode != "native":
        warnings.append(f"Prompt counts are {counter.mode} ({counter.name}), not native model-tokenizer measurements; actual model usage can differ.")
    warnings.append("Section and source-field token counts are estimates; used counts the complete formatted message list with the selected counter.")
    if snap is not None and stale_fields.intersection(snap.state):
        warnings.append("An older state snapshot is shown for inspection, but its scene fields are not sent to the narrator.")
    if adjustments:
        warnings.append("Some saved context is shortened or omitted for this prompt only; stored originals are unchanged.")
    report = ContextReport(
        budget=budget, context_tokens=adv.context_tokens, reserve=reserve, used=used,
        sections=sections, recent_messages=len(recent), total_messages=n,
        dropped_messages=len({m.id for m in path} - present_ids - covered_ids),
        count_method=counter.method, warnings=warnings, adjustments=adjustments,
        output_reserve=adv.max_tokens, finish_reserve=SENTENCE_FINISH_TOKENS,
        framing_reserve=framing_reserve, fits=used <= budget,
        recall_evidence=[e for e, excerpt in zip(recall_evidence, rec_texts) if excerpt in blocks["recalled"]],
        recall_mode=recall_diagnostics["recall_mode"],
    )
    return BuiltContext(messages=msgs, report=report, summaries_used=included_summaries, snapshot=snap,
                        recent_count=len(recent))


# ------------------------------------------------------------------ invalidation


async def invalidate(session: AsyncSession, adventure_id: str, message_ids: set[str], *,
                     revised_state_ids: set[str] | None = None) -> None:
    """Drop summaries of changed passages and invalidated state snapshots.

    Edits clear cumulative automatic state on affected descendants, but keep
    explicit player state. Deletions remove all snapshots of erased nodes.
    """
    if not message_ids:
        return
    for s in await load_summaries(session, adventure_id):
        if message_ids.intersection(s.covered_ids or []) or s.end_id in message_ids or s.start_id in message_ids:
            await session.delete(s)
    ids = revised_state_ids if revised_state_ids is not None else message_ids
    query = delete(StateSnapshot).where(StateSnapshot.adventure_id == adventure_id)
    if revised_state_ids is not None:
        query = query.where(StateSnapshot.source != "user")
    ids = list(ids)
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        await session.execute(query.where(StateSnapshot.message_id.in_(batch)))
        if revised_state_ids is not None:
            # Edited prefixes no longer establish an anchor. Drop the pins in
            # the edit transaction so retyping old text cannot resurrect them.
            nodes = (await session.scalars(select(Message).where(
                Message.adventure_id == adventure_id, Message.id.in_(batch),
                func.json_array_length(Message.observations) > 0))).all()
            for node in nodes:
                rows = [row for row in node.observations if not row.get('remember')]
                if len(rows) != len(node.observations):
                    node.observations = rows


# ------------------------------------------------------------------ background update

_locks: dict[str, asyncio.Lock] = {}
_pending: dict[str, int] = {}
_tasks: set[asyncio.Task] = set()
_stopping: set[asyncio.Task] = set()
_automatic_calls: set[asyncio.Task] = set()


class _YieldToNarrator(Exception):
    """Restart an interrupted automatic update from the current branch."""


async def prioritize_narration() -> None:
    # Cancel only the provider request. Never interrupt a database checkout,
    # checkpoint, manual refresh, or another player's narration.
    loop = asyncio.get_running_loop()
    active = [call for call in _automatic_calls if call.get_loop() is loop and not call.done()]
    for call in active:
        _automatic_calls.discard(call)
        call.cancel()
    if active:
        # Let the cancelled requests start closing their transports before
        # dispatch. Never wait for provider cleanup on the interactive path.
        await asyncio.sleep(0)


def is_pending(adventure_id: str) -> bool:
    return _pending.get(adventure_id, 0) > 0


def schedule_update(adventure_id: str) -> None:
    _pending[adventure_id] = _pending.get(adventure_id, 0) + 1
    task = asyncio.create_task(_run_update(adventure_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    schedule_semantic_warm(adventure_id)


async def prepare_story(session, adv, path):
    """Start a cold import's live scene before prewarming its full prompt."""
    from . import generation
    if is_pending(adv.id):
        return
    if (adv.track_state and path and generation.get_adapter().name != "fake"
            and sum(msg_tokens(m) for m in path) > BACKFILL_CHUNK_TOKENS):
        snap = await nearest_snapshot(session, adv.id, path)
        if (snap is None or snap.state.get("_history")) and not is_pending(adv.id):
            schedule_update(adv.id)
            return
    request_prewarm(adv.id)


# Semantic long-term-memory backfill: CPU only, fire-and-forget, never awaited by
# generation or wait_idle(), never holds the GPU lock. Vectors are a disposable
# content-addressed cache; recall always re-scopes authoritative rows.
SEMANTIC_WARM_DELAY_S = 2.0
_warm_tasks: set[asyncio.Task] = set()
_warm_running: set[str] = set()
_warm_again: set[str] = set()


def schedule_semantic_warm(adventure_id: str) -> bool:
    import os
    if os.environ.get("NEXUS_SEMANTIC_WARM", "1").lower() in {"0", "false", "off"}:
        return False
    try:
        from . import semantic_recall
        if not semantic_recall.model_files_present():
            return False
        asyncio.get_running_loop()
    except Exception:  # noqa: BLE001 - optional feature must never affect a turn
        return False
    if adventure_id in _warm_running:
        _warm_again.add(adventure_id)
        return True
    _warm_running.add(adventure_id)
    task = asyncio.create_task(_run_semantic_warm(adventure_id))
    _warm_tasks.add(task)
    task.add_done_callback(_warm_tasks.discard)
    return True


async def _run_semantic_warm(adventure_id: str) -> None:
    from . import semantic_recall
    try:
        await asyncio.sleep(SEMANTIC_WARM_DELAY_S)
        while True:
            _warm_again.discard(adventure_id)
            result = await semantic_recall.warm_adventure(adventure_id)
            log.info("semantic warm %s: %s", adventure_id,
                     {k: result.get(k) for k in ("status", "passages", "embedded_passages", "unembedded_passages", "seconds")})
            if adventure_id not in _warm_again:
                break
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        log.exception("semantic warm failed for %s", adventure_id)
    finally:
        _warm_running.discard(adventure_id)
        _warm_again.discard(adventure_id)


async def _drain_tasks(tasks: set[asyncio.Task]) -> None:
    loop = asyncio.get_running_loop()
    while True:
        # A lifespan owns the tasks created on its loop. An overlapping
        # TestClient (or embedded app) must leave the other loop's jobs alone.
        batch = tuple(task for task in tasks if task.get_loop() is loop)
        if not batch:
            return
        await asyncio.gather(*batch, return_exceptions=True)
        # gather can return without yielding when all inputs have finished.
        # Retire this batch directly rather than spinning until callbacks run.
        tasks.difference_update(batch)


async def wait_semantic_idle() -> None:
    """Tests/explicit callers only; generation never awaits semantic warming."""
    await _drain_tasks(_warm_tasks)


async def wait_idle() -> None:
    """Wait for all background memory jobs (tests, shutdown)."""
    await _drain_tasks(_tasks)


async def stop_updates() -> None:
    """Finish DB checkpoints, without making exit wait for an entire imported book."""
    loop = asyncio.get_running_loop()
    jobs = {task for task in _tasks if task.get_loop() is loop}
    _stopping.update(jobs)
    try:
        await prioritize_narration()
        await wait_idle()
    finally:
        _stopping.difference_update(jobs)


async def _run_update(adventure_id: str) -> None:
    from . import generation
    from .gpu import gpu

    lock = _locks.setdefault(adventure_id, asyncio.Lock())
    rewarm = False
    try:
        async with lock:
            while True:
                # A subsequent turn covers the same work. If it fails or is
                # stopped without saving, resume this update instead.
                if asyncio.current_task() in _stopping or _pending.get(adventure_id, 0) > 1:
                    return
                await wait_for_interactive(adventure_id)
                if generation.is_busy(adventure_id):
                    await asyncio.sleep(.05)
                    continue
                try:
                    async with gpu.text():
                        done = await update_memory(adventure_id)
                    rewarm = bool(done.get("model_calls"))
                    break
                except _YieldToNarrator:
                    continue
    except Exception:  # noqa: BLE001
        log.exception("memory update failed for %s", adventure_id)
    else:
        await _portraits_for_new_characters(adventure_id, done.get("new_characters") or [])
    finally:
        _pending[adventure_id] = max(0, _pending.get(adventure_id, 1) - 1)
    if rewarm and not _pending.get(adventure_id):
        # Memory prompts replace the model server's single cached prompt. For
        # sliding-window models (Gemma 4: MeroMero, Orion) llama.cpp then
        # cannot reuse the story's KV cache and reprocesses the whole story
        # on the next turn. Rebuilding it now moves that cost off the turn.
        request_prewarm(adventure_id)


_prewarm_tasks: dict[str, asyncio.Task] = {}
_prewarm_running: set[str] = set()


def background_busy(adventure_id: str) -> bool:
    """A memory or warm-up request may be ahead of the player's turn at the model server."""
    return bool(_pending.get(adventure_id)) or adventure_id in _prewarm_running


def request_prewarm(adventure_id: str) -> None:
    """Best-effort background warm-up; reading a story never awaits inference."""
    from . import generation
    from .adapters.base import ModelAdapter

    adapter = generation.get_adapter()
    if adapter.name == "fake" or type(adapter).prewarm is ModelAdapter.prewarm:
        return
    task = _prewarm_tasks.get(adventure_id)
    if task is not None and not task.done():
        return
    task = asyncio.create_task(prewarm(adventure_id))
    _prewarm_tasks[adventure_id] = task
    task.add_done_callback(lambda done: _prewarm_tasks.pop(adventure_id, None)
                           if _prewarm_tasks.get(adventure_id) is done else None)


async def stop_prewarm() -> None:
    """Cancel owned speculative work before disposing database/provider state."""
    tasks = list(_prewarm_tasks.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _prewarm_tasks.clear()


async def prewarm(adventure_id: str) -> bool:
    """Load the selected story model and prefill the next turn's prompt on
    story open, startup, or after image eviction. Skip duplicate work and
    turns/memory jobs that are already loading it."""
    from . import generation
    from .gpu import gpu

    from .adapters.base import ModelAdapter

    adapter = generation.get_adapter()
    if type(adapter).prewarm is ModelAdapter.prewarm:
        return False  # this backend has no prompt cache to warm
    if adventure_id in _prewarm_running or generation.is_busy(adventure_id) or is_pending(adventure_id):
        return False
    _prewarm_running.add(adventure_id)
    try:
        async with gpu.text():
            if generation.is_busy(adventure_id) or is_pending(adventure_id):
                return False

            async def prepare():
                async with SessionLocal() as session:
                    adv = await session.get(Adventure, adventure_id)
                    if adv is None:
                        return None
                    # Opening a story must not load a substitute until the player takes a turn.
                    model = await generation.resolve_model(adv.model_name, adv)
                    if not model:
                        return None
                    path = await load_path(session, adventure_id, adv.head_id)
                    if adv.track_state and sum(msg_tokens(m) for m in path) > BACKFILL_CHUNK_TOKENS:
                        saved = await nearest_snapshot(session, adventure_id, path)
                        if not saved or saved.state.get("_history"):
                            return None  # scene extraction on open takes precedence
                    chars = list((await session.execute(select(Character).where(Character.adventure_id == adventure_id))).scalars().all())
                    world = list((await session.execute(select(WorldEntry).where(WorldEntry.adventure_id == adventure_id))).scalars().all())
                    ctx = await build_context(session, adv, path, chars, world, inspect_context=False)
                    return ctx.messages, model, adv.context_tokens

            # Cancelling aiosqlite during checkout can leave its connector
            # thread returning into a closed loop. Drain the read and session
            # close, but keep the speculative provider call cancellable.
            prepared = await drain_io(prepare())
            if prepared is None or generation.is_busy(adventure_id) or is_pending(adventure_id):
                return False
            messages, model, num_ctx = prepared
            if gpu.interactive_busy:
                return False
            call = asyncio.create_task(adapter.prewarm(messages, model, num_ctx=num_ctx))
            _automatic_calls.add(call)
            try:
                return await call
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling() or call in _automatic_calls:
                    raise
                return False
            finally:
                _automatic_calls.discard(call)
    except Exception:  # noqa: BLE001 — best effort; the next turn simply loads normally
        log.exception("prewarm failed for %s", adventure_id)
        return False
    finally:
        _prewarm_running.discard(adventure_id)


async def _portraits_for_new_characters(adventure_id: str, character_ids: list[str]) -> None:
    """Queue a portrait for every named NPC the narrator just introduced. The
    portrait then serves as that character's reference image."""
    if not character_ids:
        return
    from . import images
    await images.queue_portraits(adventure_id, character_ids)


async def wait_for_interactive(adventure_id: str) -> None:
    from .gpu import gpu
    if not await gpu.wait_interactive_idle():
        log.info("memory update for %s proceeding after waiting 180 s for interactive work", adventure_id)


class _StaleBranch(Exception):
    """The story changed while memory was being computed; drop the rest."""


class _CommitBeforeInference:
    """Adapter proxy for background memory work.

    Memory jobs make several long model calls (each can include a cold model
    load). SQLite allows one writer, so a flushed-but-uncommitted snapshot or
    summary held across one of those calls blocks every player action's
    BEGIN IMMEDIATE until busy_timeout and surfaces as HTTP 500 "database is
    locked". Before each call, pending work is committed in a short write
    transaction that first re-checks the branch revision; the session then
    holds no transaction (read or write) while the model runs.
    """

    def __init__(self, adapter, session, adventure_id: str, revision):
        self._adapter, self._session, self._id, self._revision = adapter, session, adventure_id, revision

    def __getattr__(self, name):
        return getattr(self._adapter, name)

    async def checkpoint(self) -> None:
        session = self._session
        if not session.in_transaction():
            return
        # Flushed rows are no longer in session.new/dirty, so always verify:
        # a revision change since this job started discards everything pending.
        await session.flush()  # takes the writer lock (if anything is pending) for milliseconds
        saved = await session.scalar(select(Adventure.updated_at).where(Adventure.id == self._id))
        if saved != self._revision:
            await session.rollback()
            raise _StaleBranch
        await session.commit()

    calls = 0

    async def complete(self, *args, **kwargs):
        self.calls += 1
        await self.checkpoint()
        if asyncio.current_task() not in _tasks:
            await wait_for_interactive(self._id)
            return await self._adapter.complete(*args, **kwargs)

        from .gpu import gpu
        if asyncio.current_task() in _stopping or gpu.interactive_busy:
            raise _YieldToNarrator
        call = asyncio.create_task(self._adapter.complete(*args, **kwargs))
        _automatic_calls.add(call)
        try:
            return await call
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() or call in _automatic_calls:
                raise
            raise _YieldToNarrator from None
        finally:
            _automatic_calls.discard(call)


async def update_memory(adventure_id: str) -> dict:
    """Bring state + summaries up to date for the adventure's active branch."""
    try:
        return await _update_memory(adventure_id)
    except _StaleBranch:
        return {"state": False, "summaries": 0, "merged": 0}


async def _update_memory(adventure_id: str) -> dict:
    from . import generation  # local import: generation imports this module

    done = {"state": False, "summaries": 0, "merged": 0}
    async with SessionLocal() as session:
        adv = await session.get(Adventure, adventure_id)
        if adv is None or not adv.head_id or not (adv.track_state or adv.auto_summarize):
            return done
        model = await generation.resolve_model(None, adv)
        if not model:
            return done
        adapter = _CommitBeforeInference(generation.get_adapter(), session, adventure_id, adv.updated_at)
        path = await load_path(session, adventure_id, adv.head_id)
        if not path:
            return done

        # The story prompt the *next* turn will use. Background calls reuse
        # it as their prefix (same model, same num_ctx) so the model server's
        # KV cache for the story survives them.
        async def prefix():
            chars = list(await session.scalars(select(Character).where(Character.adventure_id == adventure_id)))
            world = list(await session.scalars(select(WorldEntry).where(WorldEntry.adventure_id == adventure_id)))
            return await build_context(session, adv, path, chars, world, inspect_context=False, prefix_only=True)

        # During historical catch-up the cache contains a different chapter.
        # Avoid constructing a 120K narration prompt before the live scene.
        cold = False
        if adv.track_state and sum(msg_tokens(m) for m in path[:-1]) > BACKFILL_CHUNK_TOKENS:
            last = await nearest_snapshot(session, adv.id, path)
            cold = not last or bool(last.state.get("_history"))
        ctx = None if cold else await prefix()

        if adv.track_state:
            created: list[str] = []
            done["state"] = await _update_state(session, adapter, model, adv, path, ctx.messages if ctx else [], created)
            done["new_characters"] = created
            snap = await nearest_snapshot(session, adv.id, path)
            if snap and snap.message_id == path[-1].id and snap.source == "auto" and snap.state.get("_history"):
                await adapter.checkpoint()
                done["summaries"] = await _catch_up(session, adapter, model, adv, path, snap)
        if adv.auto_summarize:
            # Where the next prompt's verbatim window starts: anything older
            # must be summarised or it is effectively forgotten.
            ctx = ctx or await prefix()
            window_start = len(path) - ctx.recent_count
            made, merged = await _summarize(session, adapter, model, adv, path, window_start, [] if cold else ctx.messages)
            done["summaries"] += made
            done["merged"] = merged
        # Same short revision-checked write as before each model call.
        await adapter.checkpoint()
        done["model_calls"] = adapter.calls
    return done


LIST_CAPS = {"inventory": 30, "party": 15, "quests": 40, "threads": 100, "promises": 100, "present": 15,
             "events": 40, "facts": 25, "beliefs": 25, "conditions": 15}
DICT_CAPS = {"npcs": 40, "relationships": 40, "positions": 15, "goals": 40, "whereabouts": 40,
             "places": 40, "factions": 25}
# Capped from the old end. Open threads/promises/quests keep the oldest: an
# unresolved plotline from long ago must not be pushed out by new ones.
KEEP_NEWEST = {"events", "facts", "beliefs", "conditions"}


_NAME_WORDS = re.compile(r"[A-Za-z][A-Za-z'’-]{2,}")


def _mentioned(name: str, text: str) -> bool:
    """A tracked name (or a distinctive word of it) occurs in the recent text."""
    lowered = text.casefold()
    if name.casefold() in lowered:
        return True
    words = [w for w in _NAME_WORDS.findall(name) if w.casefold() not in _FILLER and len(w) >= 4]
    return any(re.search(r"(?<!\w)" + re.escape(w.casefold()) + r"(?!\w)", lowered) for w in words)


_TRACKED_MAP_CAPS = {**DICT_CAPS, "schedules": 16}


def relevant_state(state: dict, recent_text: str) -> dict:
    """Keep world detail that matters now, so long stories don't flood the prompt.

    Places, factions and schedules appear when named recently or tied to the
    scene; goals for people present or named; whereabouts for absent people
    who were mentioned. Everything stays stored on the branch.
    """
    present = {str(n).casefold() for n in state.get("present") or []}
    scope = " ".join([recent_text, str(state.get("location") or ""), str(state.get("scene") or "")])
    out = dict(state)
    for key in ("places", "factions"):
        out[key] = {k: v for k, v in (state.get(key) or {}).items() if _mentioned(k, scope)}
    out["goals"] = {k: v for k, v in (state.get("goals") or {}).items()
                    if k.casefold() in present or _mentioned(k, recent_text)}
    out["whereabouts"] = {k: v for k, v in (state.get("whereabouts") or {}).items()
                          if k.casefold() not in present and _mentioned(k, recent_text)}
    out["schedules"] = {k: v for k, v in (state.get("schedules") or {}).items()
                        if k.casefold() in present or _mentioned(k, scope)}
    return out


def normalize_state(raw: object) -> dict:
    """Coerce model JSON into StoryState shape, tolerating common slips."""
    d = raw if isinstance(raw, dict) else {}

    def as_list(v, cap: int, newest: bool = False) -> list[str]:
        if isinstance(v, str):
            v = [x for x in re.split(r"[;\n]", v) if x.strip()]
        if not isinstance(v, list):
            return []
        out, seen = [], set()
        for x in v:
            if isinstance(x, dict):
                x = x.get("name") or x.get("item") or x.get("description") or json.dumps(x)
            x = str(x).strip()
            if x and x.lower() not in ("none", "n/a", "unknown") and _norm(x) not in seen:
                seen.add(_norm(x))
                out.append(x[:240])
        return out[-cap:] if newest else out[:cap]

    def as_dict(v, cap: int, newest: bool = False) -> dict[str, str]:
        if isinstance(v, list):
            conv = {}
            for x in v:
                if isinstance(x, dict) and x.get("name"):
                    conv[str(x["name"])] = str(x.get("status") or x.get("relationship") or x.get("description") or "")
                elif isinstance(x, str):
                    conv[x] = ""
            v = conv
        if not isinstance(v, dict):
            return {}
        items = list(v.items())
        return {str(k).strip()[:80]: str(val or "").strip()[:240]
                for k, val in (items[-cap:] if newest else items[:cap]) if str(k).strip()}

    st = StoryState(
        location=str(d.get("location") or "")[:200],
        time=str(d.get("time") or "")[:120],
        scene=str(d.get("scene") or "")[:300],
        mood=str(d.get("mood") or "")[:120],
        pacing=str(d.get("pacing") or "")[:40],
        **{k: as_list(d.get(k), cap, k in KEEP_NEWEST) for k, cap in LIST_CAPS.items()},
        **{k: as_dict(d.get(k), cap, newest=(k == "schedules")) for k, cap in _TRACKED_MAP_CAPS.items()},
        character_memories=_as_memories(d.get("character_memories")),
        backfilled=bool(d.get("backfilled")),
    )
    present = {name.casefold() for name in st.present}
    if "present" in d:
        # A complete roster outranks a conflicting position record.
        st.positions = {name: value for name, value in st.positions.items()
                        if name.casefold() in present or name.casefold() == "you"}
    st.whereabouts = {name: value for name, value in st.whereabouts.items() if name.casefold() not in present}
    return st.model_dump()


def _as_memories(v) -> dict[str, list[str]]:
    if not isinstance(v, dict):
        return {}
    out = {}
    for name, items in list(v.items())[:60]:
        if isinstance(items, str):
            items = [x for x in items.splitlines() if x.strip()]
        if isinstance(items, list) and str(name).strip():
            out[str(name).strip()[:80]] = [str(x).strip()[:240] for x in items if str(x).strip()][-MAX_MEMORY_LINES:]
    return out


def visible_characters(characters: list[Character], path: list[Message]) -> list[Character]:
    """Characters on this branch: everything the user made or imported, plus
    narrator-introduced characters seen on a passage of this path."""
    ids = {m.id for m in path}
    return [c for c in characters
            if not getattr(c, "auto_created", False) or not c.seen_in or ids.intersection(c.seen_in)]


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", str(text).lower()))


REVISABLE = ("promises", "threads", "quests", "facts", "beliefs", "conditions")
_FILLER = set("""a an the and or but of to in on at for with by from as is are was were be been will would shall can could
may might must do does did has have had not no only if then than that this these those it its his her their them they he she
you your yours protagonist player i me my we our who whom what which when where why how tonight today tomorrow""".split())


def _content_words(text: str) -> set[str]:
    words = set()
    for w in _norm(text).split():
        if w in _FILLER or len(w) < 3:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 4:
                w = w[: -len(suffix)]
                break
        words.add(w)
    return words


def _revises(old: str, new: str) -> bool:
    """`new` restates `old` (same commitment / plotline, reworded or with
    updated terms): most of their content words are shared."""
    a, b = _content_words(old), _content_words(new)
    if not a or not b:
        return False
    shared = len(a & b)
    jaccard = shared / len(a | b)
    return (shared >= 3 and (jaccard >= 0.35 or shared / min(len(a), len(b)) >= 0.75)) or (shared >= 4 and jaccard >= 0.25)


def _same_item(a: str, b: str, loose: bool = True) -> bool:
    """Whole-word match. Loose (resolving/removing): one item's words contain
    the other's, or they mostly overlap, so the model need not copy the text
    exactly. Strict (de-duplicating additions): near-identical wording only."""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = set(na.split()), set(nb.split())
    overlap = len(ta & tb) / max(1, len(ta | tb))
    if not loose:
        return overlap >= 0.8
    small, large = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    return (small <= large and len(small) * 2 >= len(large)) or overlap >= 0.6


def apply_state_update(prev: dict, update: object) -> dict:
    """Merge one turn's changes into the previous state.

    The tracker reports only what changed (`*_add` / `*_remove` / resolved
    keys, changed map entries), so long-lived items — a promise made 200
    turns ago, an open plotline — persist until the story resolves them.
    A full list (legacy full-state output) replaces that list."""
    state = normalize_state(prev)
    prev_lists = {k: list(state[k]) for k in LIST_CAPS}
    u = update if isinstance(update, dict) else {}
    location = u.get("location")
    if isinstance(location, str) and location.strip().casefold() != state["location"].strip().casefold():
        # A scene transition cannot inherit an unreported roster or physical beat.
        state.update(scene="", present=[], positions={}, mood="", pacing="")
    for key in ("location", "time", "scene", "mood", "pacing"):
        value = u.get(key)
        if isinstance(value, str):
            state[key] = value.strip()
    removed_aliases = ("_remove", "_removed", "_resolved", "_done", "_completed", "_lost", "_left")
    for key in LIST_CAPS:
        if isinstance(u.get(key), (list, str)):
            state[key] = list(u[key]) if isinstance(u[key], list) else u[key]
            if isinstance(state[key], str):
                state[key] = [state[key]]
        added = u.get(key + "_add") or u.get(key + "_added") or u.get(key + "_new")
        corrections = set()
        if isinstance(added, str):
            added = [added]
        if isinstance(added, list):
            for item in added:
                item = str(item if not isinstance(item, dict) else item.get("name") or item.get("text") or json.dumps(item)).strip()
                if not item or any(_same_item(x, item, loose=False) for x in state[key]):
                    continue
                if key in REVISABLE:
                    corrections.add(item)
                    # A restated promise / plotline with new wording replaces the old entry in place.
                    match = next((i for i, x in enumerate(state[key]) if _revises(x, item)), None)
                    if match is not None:
                        state[key][match] = item
                        continue
                state[key].append(item)
        for suffix in removed_aliases:
            gone = u.get(key + suffix)
            if isinstance(gone, str):
                gone = [gone]
            if not isinstance(gone, list):
                continue
            for item in gone:
                if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
                    index = int(item) - 1  # 1-based position in the previous state's list
                    item = prev_lists.get(key, [])[index] if 0 <= index < len(prev_lists.get(key, [])) else ""
                item = str(item if not isinstance(item, dict) else item.get("name") or item.get("text") or "").strip()
                if not item:
                    continue
                # Numbered removals refer to the previous snapshot. A
                # correction with nearly identical wording may already have
                # replaced that entry in place. Keep the corrected version.
                kept = [x for x in state[key] if x in corrections or not _same_item(x, item)]
                if len(kept) != len(state[key]) and key in ("promises", "threads", "quests"):
                    label = {"promises": "Promise resolved", "threads": "Plotline resolved", "quests": "Goal completed"}[key]
                    state["events"].append(f"{label}: {item}")
                state[key] = kept
    if isinstance(u.get("positions"), dict):
        state["positions"] = {}  # always the full current picture: people who left drop out
    for key in _TRACKED_MAP_CAPS:
        changed = u.get(key)
        if isinstance(changed, list):
            changed = {str(x.get("name")): x.get("status") or x.get("relationship") or ""
                       for x in changed if isinstance(x, dict) and x.get("name")}
        if not isinstance(changed, dict):
            continue
        for name, value in changed.items():
            name = str(name).strip()
            if not name:
                continue
            existing = next((k for k in state[key] if k.lower() == name.lower()), name)
            if value is None or str(value).strip().lower() in ("remove", "removed", "gone"):
                state[key].pop(existing, None)
            else:
                state[key].pop(existing, None)
                state[key][name] = str(value).strip()
    return normalize_state(state)


def grounded_promises(prev, update, source):
    """Apply indexed promise changes atomically, never via fuzzy removal."""
    changes = {key: value for key, value in update.items()
               if key != "promises" and not key.startswith("promises_")}
    original = list(prev["promises"])
    revised, resolved, additions = {}, {}, []

    def rows(key):
        value = update.get(key)
        return value if isinstance(value, list) else []

    def valid_index(index):
        return type(index) is int and 1 <= index <= len(original)

    for row in rows("promises_add"):
        if isinstance(row, str):
            # Older models can propose new promises, but cannot modify one by
            # paraphrase. Numeric additions need a matching source value.
            nums = numeric_terms(row)
            eligible = (m for m in source if m.role == "ai" or (m.role == "user" and m.action_type == "story"))
            if nums and not any(nums <= numeric_terms(m.content) for m in eligible):
                continue
            item, index = row, None
        elif isinstance(row, dict) and isinstance(row.get("text"), str):
            item, index, quote = row["text"], row.get("replaces"), row.get("evidence")
            if not evidence_in_source(quote, source):
                continue
            old_numbers = numeric_terms(original[index - 1]) if valid_index(index) else set()
            if not (numeric_terms(item) - old_numbers) <= numeric_terms(quote):
                continue
        else:
            continue
        item = item.strip()
        if not item:
            continue
        if valid_index(index):
            revised[index] = item
        elif index is None and not any(_same_item(x, item, loose=False) or _revises(x, item)
                                      for x in original + additions):
            additions.append(item)
    for row in rows("promises_resolved"):
        if not isinstance(row, dict):
            continue
        index, quote = row.get("index"), row.get("evidence")
        if valid_index(index) and index not in revised and resolution_evidence(quote) and evidence_in_source(quote, source):
            resolved[index] = f"Promise resolved: {original[index - 1]}"
    changes["promises"] = [revised.get(i, item) for i, item in enumerate(original, 1) if i not in resolved] + additions
    if resolved:
        events = changes.get("events_add")
        changes["events_add"] = (events if isinstance(events, list) else []) + list(resolved.values())
    return changes


STATE_PROMPT = """You keep the long-term memory of an interactive story. Return a JSON update using only the verbatim source turns below; earlier context and previous state are background, not evidence of new changes. Player STORY text is canon. Never record an attempted action as successful unless narration confirms it. Distinguish completed actions from attempts, wishes and plans. Do not turn dialogue, rumours, plans or guesses into facts. Omit unknown durable details.
ALWAYS include these six keys, describing the moment at the END of the latest narration (write them fresh every turn; preserve unchanged details if still established, otherwise use empty values):
  "location": string — where the protagonist is now. When changing it, also supply "move_evidence": a verbatim excerpt showing the protagonist actually moving or arriving. When only another character travels, keep the protagonist's location and put the traveler's destination under whereabouts. An invitation, "we must go", or a change of viewpoint does not move the protagonist.
  "scene": string — one sentence: what is happening at this exact moment (never copy the previous scene sentence)
  "present": list of names physically with the protagonist at the end. Remove anyone who left, even if still visible or audible elsewhere. If the protagonist ends up alone, return [].
  "positions": object mapping names in present and "You" to short strings. Record only established final positions, posture, worn clothes and held objects. Check transfers and losses first. A lost object cannot still be held. Example: {"Oswin": "standing in the stern in a wet oilskin"}
  "mood": string — the atmosphere / tension in a few words
  "pacing": one of "conversation", "exploration", "rising tension", "action", "aftermath", "quiet"
For everything else report only changes across the supplied source turns, in order. Omit unchanged or empty collections. Keep the final result of each change, not intermediate states.
  "time": {"text": new time or duration, "evidence": exact narration or STORY excerpt establishing it}. Track ordinary time from travel, waiting or sleep; never invent an exact time or guess from atmosphere. Omit if unchanged or unsupported. Use "" to clear an obsolete time.
  "schedules": object — person, place or service → established hours, next appointment, shift or deadline (changed ones only); use null when fulfilled, expired, or cancelled. Do not record guesses as schedules
  "inventory_add" / "inventory_remove": lists of item names the protagonist gained / lost in the supplied turns
  "party_add" / "party_remove": companions who joined / left
  "quests_add": list of {"text": goal the player actually took on, "evidence": verbatim excerpt establishing their decision}. An NPC request, threat, signal or possible next step alone is not a player decision. Put unresolved questions in threads_add.
  "quests_done": goals actually completed
  "threads_add" / "threads_resolved": unresolved plotlines — open questions and mysteries the story has raised but not answered, each phrased as a question. Not descriptions, atmosphere or facts (those go in facts_add). Resolve one when the story answers it
  "promises_add": objects {"text": short open commitment, "evidence": verbatim source excerpt, "replaces": optional 1-based previous promise index}. Update a count only after a narrated event or explicit renegotiation, never a request or repetition.
  "promises_resolved": objects {"index": 1-based previous promise index, "evidence": verbatim source showing fulfillment, cancellation or release}. Never output a complete replacement list.
  "relationships": object — character name → {"text": changed practical relationship or stance toward the protagonist and its cause, "evidence": verbatim narration or STORY excerpt showing that change}. Do not infer trust, agreement, or feelings from the player's wishes or routine politeness
  "npcs": object — character name → very short current status (people or creatures only, changed ones only)
  "events_add": list — at most 2 genuinely important events from this turn (decisions, revelations, betrayals, deaths, first meetings); skip routine actions
  "facts_add": list of {"text": lasting fact, "evidence": exact narration or STORY excerpt establishing it}. Keep claims attributed; a question or a plan does not establish a fact
  "facts_remove": facts from the previous state that are no longer true (repeat the text or give the 1-based number); add the corrected fact to facts_add
  "beliefs_add" / "beliefs_remove": rumours, guesses, suspicions, lies and beliefs that are NOT confirmed, each naming who holds it, e.g. "Mara believes the ferryman is a smuggler (unconfirmed)"; remove one when confirmed (then add it to facts_add) or disproved
  "conditions_add" / "conditions_remove": temporary conditions that will end — injuries healing, drunk, soaked, a storm, a locked door, a disguise
  "goals": object — character name → what they currently want or intend and why (changed ones only, including established off-screen developments)
  "whereabouts": object — character name → last confirmed whereabouts or destination when absent. Clear on return with null. Keep travel times, obstacles and deadlines distinct from actual arrivals
  "places": object — location name → short description and anything that changed there (new or changed places only)
  "factions": object — faction, settlement or group name → who they are, their stance and current situation (new or changed only)
  "characters": list — meaningful named NPCs who appeared or were described. Keys: "name", "appearance" (stable features only: face, hair, build, lasting marks; not clothing, held objects, or temporary conditions), "personality", "role", "motivation", "memory". Omit unknown fields. For "memory" give {"text": one significant new thing this NPC personally witnessed or was told, "evidence": verbatim narration or STORY excerpt establishing how they learned it}. Keep hearsay attributed; omit private events and conjecture they had no access to
To remove or resolve a list item, repeat its existing text or give its 1-based number in the previous state's list. Keep every value short. Output compact JSON only, with no indentation or blank lines."""

STATE_TASK = (
    "[Out of character — bookkeeping task, not part of the story.]\n"
    + STATE_PROMPT.replace("{", "{{").replace("}", "}}")
    + "\n\nPrevious state:\n{prev}\n\nSource turns (oldest first, verbatim text in JSON):\n{source}"
)

MAX_NEW_CHARACTERS_PER_TURN = 4
MAX_MEMORY_LINES = 40
_PLACEHOLDER_NAME = re.compile(r"^(?:unnamed|unknown|nameless|mysterious|the|a|an|some|another)\b", re.I)
_GENERIC_NAMES = {"you", "player", "protagonist", "narrator", "man", "woman", "stranger", "guard", "figure", "voice",
                  "someone", "unknown", "the man", "the woman", "the stranger", "the guard", "the figure", "a voice"}


_TITLES = re.compile(r"^(?:captain|capt|lady|lord|sir|dame|mistress|master|mister|mr|mrs|ms|miss|dr|doctor|king|queen|"
                     r"prince|princess|old|young|sister|brother|father|mother|aunt|uncle|madam|madame|commander|"
                     r"sergeant|general|elder|high priestess|priestess|priest)\s+", re.I)


def _character_key(name: str) -> str:
    key = _norm(name)
    stripped = _TITLES.sub("", key)
    return stripped if stripped else key


def _match_character(name: str, characters: list[Character]) -> Character | None:
    key = _character_key(name)
    if not key:
        return None
    for c in characters:
        names = [c.name]
        extra = c.card_extra if isinstance(c.card_extra, dict) else {}
        nexus = ((extra.get("extensions") or {}).get("nexus") or {}) if isinstance(extra.get("extensions"), dict) else {}
        if isinstance(nexus, dict) and isinstance(nexus.get("aliases"), list):
            names += [a for a in nexus["aliases"] if isinstance(a, str)]
        if any(_character_key(n) == key for n in names):
            return c
    # "Kara" ↔ "Kara Voss": a single-word name matching another's first name.
    matches = [c for c in characters if (ck := _character_key(c.name)) and
               (" " not in key and ck.split(" ")[0] == key or " " not in ck and key.split(" ")[0] == ck)]
    return matches[0] if len(matches) == 1 else None


def scene_snapshot(adv, path, characters, snap):
    """Shared read-only view for the narrator, memory inspector and cast panel."""
    if not path or not adv.track_state or not characters:
        return snap
    untracked = []
    for message in reversed(path[-12:]):
        if snap and message.id == snap.message_id:
            break
        untracked.append(message)
    state = snap.state if snap else {}
    view, changed = scene_presence.reconcile(state, characters, untracked[::-1])
    if changed:
        # New evidence is only for the roster. Do not promote an old scene,
        # timestamp or location to a new passage along with it.
        for key in ("scene", "time", "location", "mood", "pacing"):
            view.pop(key, None)
        return StateSnapshot(adventure_id=adv.id, message_id=path[-1].id, source="passage", state=view)
    if snap and view != state:
        return StateSnapshot(adventure_id=adv.id, message_id=snap.message_id, source=snap.source, state=view)
    return snap


def _tracked_note(value, source: list[Message]) -> str:
    if isinstance(value, str):
        return value  # Older provider/fixture format; not source-verified.
    if isinstance(value, dict) and isinstance(value.get("text"), str) and evidence_in_source(value.get("evidence"), source):
        return value["text"]
    return ""


_PLAYER_GOAL = re.compile(
    r"\b(?:you (?:have )?(?:agree|agreed|accept|accepted|decide|decided|promise|promised|"
    r"vow|vowed|commit|committed|take on|took on|are tasked|were tasked)\b|"
    r"your (?:new )?(?:quest|objective|mission|task|goal)\b|"
    r"(?:quest|objective|mission) (?:accepted|started|assigned)\b)", re.I)


def _check_continue_location(previous, changes, source, characters=()):
    """Reconcile the tracker's camera with the player's last known position.

    Only automatic tracking after pure Continue can have this ambiguity.
    A user turn (including authored prose), a new story, or an actual player
    transition keeps the usual extraction path.
    """
    quote = changes.pop("move_evidence", None)
    old, new = previous.get("location"), changes.get("location")
    if not old or not isinstance(new, str) or not new.strip() or old.casefold() == new.strip().casefold():
        return
    if not source or any(m.role != "ai" for m in source):
        return
    positions = changes.get("positions")
    if not isinstance(positions, dict):
        return
    prose = "\n".join(m.content for m in source)
    from .prompting import _names
    players = {"you", "protagonist", *(name.casefold() for c in characters if c.is_player for name in _names(c))}
    travel = re.compile(r"\b(?:walk|run|climb|descend|ascend|cross|follow|mov|travel|rid|sail|head|leav|step)\w*ing\b", re.I)
    movers = {name.casefold() for name, note in positions.items() if name.casefold() not in players
              and isinstance(note, str) and travel.search(note)
              and re.search(r"\b" + re.escape(name) + r"\b", prose, re.I)}
    if not movers:
        return
    # A visible destination is not an arrival. The quoted change has to
    # involve the player, even if the tracker left their position blank.
    subjects = players | {"i", "we", "both", "together", "everyone", "party", "group"}
    if evidence_in_source(quote, source) and any(
            re.search(r"\b" + re.escape(name) + r"\b", quote, re.I) for name in subjects):
        return
    if not quote:
        # Older providers give no movement quote. Only resolve a conflict
        # when the tracker copied a companion's trip onto the player.
        reported = next((v for k, v in positions.items() if k.casefold() in players), "")
        movement = travel.search(reported) if isinstance(reported, str) else None
        if not movement or not any(k.casefold() in movers and movement[0].casefold() in v.casefold()
                                   for k, v in positions.items()):
            return
    if re.search(r"\byou\s+(?:(?:both|finally|also|now|all|are|were|have|had)\s+)?"
                 r"(?:follow|reach|arriv|cross|walk|enter|stepp?|climb|descend|ascend|run|ran|"
                 r"return|move|leav|left|ride|rode|sail|carried|taken|find yourself|stand|stood|wake|woke)\w*\b"
                 r"|\b(?:leads?|takes?|carries|brings?|pulls?|drags?|carrie[ds]|brought|took|led) you\b",
                 prose, re.I):
        return
    changes["location"] = old
    changes["scene"] = ""
    traveling = movers | players
    changes["positions"] = {k: v for k, v in positions.items() if k.casefold() not in traveling}
    if isinstance(changes.get("present"), list):
        changes["present"] = [name for name in changes["present"] if str(name).casefold() not in traveling]


def _ground_changes(changes: dict, source: list[Message]) -> None:
    """Verify quoted automatic updates against saved prose on this branch.

    Older adapters may still send plain strings. A structured update with
    missing or invented support must not replace an established record.
    """
    def supported(value):
        note = _tracked_note(value, source).strip()
        if note and isinstance(value, dict) and not numeric_terms(note) <= numeric_terms(value["evidence"]):
            return ""
        return note

    if isinstance(changes.get("time"), dict):
        clock = supported(changes.pop("time"))
        if clock:
            changes["time"] = clock
    for key in ("facts_add", "events_add", "conditions_add", "beliefs_add", "threads_add"):
        if isinstance(changes.get(key), list):
            changes[key] = [note for value in changes[key] if (note := supported(value))]
    for key in ("relationships", "whereabouts", "goals", "schedules", "places", "npcs", "factions"):
        if isinstance(changes.get(key), dict):
            grounded = {}
            for name, value in changes[key].items():
                if value is None or isinstance(value, str):
                    grounded[name] = value
                elif note := supported(value):
                    grounded[name] = note
            changes[key] = grounded
    if isinstance(changes.get("quests_add"), list):
        # A player's explicit commitment can also be made in Say or Do.
        # Accept the quote as evidence of their goal, not its completion.
        goals = []
        for value in changes["quests_add"]:
            if isinstance(value, dict):
                quote = value.get("evidence")
                if not isinstance(quote, str) or not quote.strip() or len(quote) > 300:
                    continue
                words = " ".join(quote.casefold().split())
                if not any((m.role == "user" or _PLAYER_GOAL.search(words))
                           and words in " ".join(m.content.casefold().split()) for m in source):
                    continue
                value = value.get("text")
            if isinstance(value, str) and value.strip():
                goals.append(value.strip())
        changes["quests_add"] = goals
    # Some providers return nested lists of clothing and held items. Never
    # stringify that payload into a durable position (including objects
    # the same update says were lost). Keep established text records.
    if isinstance(changes.get("positions"), dict):
        changes["positions"] = {name: note for name, value in changes["positions"].items()
                                if (note := supported(value))}
    for key in ("inventory_add", "inventory_remove"):
        if not isinstance(changes.get(key), list):
            continue
        items = []
        for value in changes[key]:
            if isinstance(value, dict):
                item = value.get("item") or value.get("name") or value.get("text")
                if not isinstance(item, str):
                    continue
                if "evidence" in value and not supported({**value, "text": item}):
                    continue
                value = item
            items.append(value)
        changes[key] = items


def track_characters(session: AsyncSession, adv: Adventure, characters: list[Character], update: dict, state: dict,
                     message_id: str | None = None, source: list[Message] | None = None) -> dict:
    """Create tracked characters for meaningful NPCs the narrator introduced
    and fill empty profile fields of existing ones (never overwriting user or
    card text). What a character remembers goes into this branch's state
    (`character_memories`), so memories never leak between story branches."""
    result = {"created": [], "updated": [], "new": []}
    entries = update.get("characters") if isinstance(update, dict) else None
    if isinstance(entries, dict):
        entries = [{"name": k, **(v if isinstance(v, dict) else {"appearance": str(v)})} for k, v in entries.items()]
    entries = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
    player = next((c for c in characters if c.is_player), None)
    roster = scene_presence.roster(characters)
    created = 0
    seen = set()
    for e in entries:
        name = " ".join(str(e.get("name") or "").split())[:80]
        name = roster.get(name.casefold(), name)
        key = _character_key(name)
        if (not key or key in seen or key in _GENERIC_NAMES or len(name) < 2 or not name[0].isupper()
                or _PLACEHOLDER_NAME.match(name)):
            continue
        seen.add(key)
        if player is not None and _match_character(name, [player]) is not None:
            continue
        ch = _match_character(name, characters)
        if ch is not None and ch.is_player:
            continue
        clean = {f: " ".join(str(e.get(src) or "").split())[:600]
                 for f, src in (("appearance", "appearance"), ("personality", "personality"), ("story_role", "role"))}
        memory = " ".join(_tracked_note(e.get("memory"), source or []).split())[:240]
        motivation = " ".join(str(e.get("motivation") or e.get("goal") or "").split())[:240]
        if ch is None:
            if created >= MAX_NEW_CHARACTERS_PER_TURN:
                continue
            ch = Character(adventure_id=adv.id, name=name, auto_created=True, description="", speech_style="",
                           appearance=clean["appearance"], personality=clean["personality"],
                           story_role=clean["story_role"], relationships="", memories="",
                           seen_in=[message_id] if message_id else None)
            session.add(ch)
            characters.append(ch)
            created += 1
            result["created"].append(name)
            result["new"].append(ch)
        else:
            changed = False
            for f, value in clean.items():
                if value and not (getattr(ch, f) or "").strip():
                    setattr(ch, f, value)
                    changed = True
            if changed:
                result["updated"].append(ch.name)
        if ch.auto_created and message_id and message_id not in (ch.seen_in or []):
            ch.seen_in = [*(ch.seen_in or []), message_id][-500:]
        if motivation:
            goals = state.setdefault("goals", {})
            if not any(k.casefold() == ch.name.strip().casefold() for k in goals):
                goals[ch.name.strip()] = motivation
        if memory:
            memories = state.setdefault("character_memories", {})
            key = next((k for k in memories if k.lower() == ch.name.strip().lower()), ch.name.strip())
            lines = memories.get(key, [])
            known = set().union(*(_content_words(x) for x in lines[-6:])) if lines else set()
            new_words = _content_words(memory)
            # Skip a line that only restates what the character already remembers.
            if new_words and len(new_words - known) >= max(1, len(new_words) // 3):
                memories[key] = (lines + [memory])[-MAX_MEMORY_LINES:]
    return result


async def _update_state(
    session: AsyncSession, adapter, model: str, adv: Adventure, path: list[Message], story_messages: list[dict],
    created: list | None = None,
) -> bool:
    head = path[-1]
    prev = await nearest_snapshot(session, adv.id, path)
    if head.role != "ai" and (prev or len(path) < 2):
        return False
    if prev is not None and prev.message_id == head.id:
        return False
    prev_state = normalize_state(prev.state if prev else StoryState().model_dump())
    progress = prev.state.get("_history") if prev and prev.source == "auto" else None
    cold = prev is None and sum(msg_tokens(m) for m in path[:-1]) > BACKFILL_CHUNK_TOKENS
    if not prev_state["backfilled"] and not cold and not progress:
        prev_state = await _backfill(session, adapter, model, adv, path[:-1], prev_state)
    # Use the saved transcript, not the narration prompt's projected tail (it
    # may have shortened/omitted the player or merged AI messages). Keep the
    # story prefix for KV reuse; only the explicitly quoted source is required.
    latest_start = len(path) - (2 if len(path) > 1 and path[-2].role == "user" else 1)
    start = next((i + 1 for i, m in enumerate(path[:-1]) if prev and m.id == prev.message_id), latest_start)
    if cold:
        size = sum(msg_tokens(m) for m in path[start:])
        while start > 0 and size + msg_tokens(path[start - 1]) <= min(2800, adv.context_tokens // 3):
            start -= 1
            size += msg_tokens(path[start])
    elif prev is None:
        # If the very first update yielded, there is no checkpoint to look
        # up. Include the untracked turns of a short opening too. Long
        # histories are already handled by the backfill above.
        if sum(msg_tokens(m) for m in path[:-1]) <= BACKFILL_MIN_TOKENS:
            start = 0
    previous_json = json.dumps({k: v for k, v in prev_state.items() if v and k != "backfilled"},
                               ensure_ascii=False, separators=(",", ":"))
    characters = list((await session.execute(select(Character).where(Character.adventure_id == adv.id))).scalars().all())
    cast = visible_characters(characters, path)

    def instruction(source):
        rows = [{"role": m.role, "action": m.action_type, "text": m.content} for m in source]
        names = [c.name for c in cast if not c.is_player and c.name][:40]
        guide = ("\nCard names for spelling only (no evidence of presence): " +
                 json.dumps(names, ensure_ascii=False)) if names else ""
        return STATE_TASK.format(prev=previous_json + guide, source=json.dumps(rows, ensure_ascii=False))

    # Catch up missed turns in one call when possible, without an unbounded
    # extraction pass after a large import, edit, or history gap.
    budget = adv.context_tokens - STATE_MAX_TOKENS - REPLY_SAFETY
    source = path[start:]
    task_text = instruction(source) if sum(len(m.content) + 40 for m in source) <= max(0, budget) * 3.5 else ""
    if not task_text or TokenCounter()([{"role": "user", "content": task_text}]) > budget:
        source = path[max(start, latest_start):]
        task_text = instruction(source)
    try:
        task = continuation_task([] if cold or progress else story_messages, task_text,
                                 context_tokens=adv.context_tokens, max_tokens=STATE_MAX_TOKENS)
    except ContextBudgetError:
        log.warning("state extraction skipped: required source text exceeds context budget")
        return False
    raw = await adapter.complete(
        task,
        model,
        temperature=0.1,
        max_tokens=STATE_MAX_TOKENS,
        num_ctx=adv.context_tokens,  # same as story turns, or Ollama reloads the model
        json_mode=True,
    )
    try:
        parsed = loads_partial_json(raw)
    except (ValueError, json.JSONDecodeError):
        log.warning("state extraction returned non-JSON")
        return False
    if not isinstance(parsed, dict):
        return False
    changes = grounded_promises(prev_state, parsed, source)
    _ground_changes(changes, source)
    _check_continue_location(prev_state, changes, source, cast)
    new_state = apply_state_update(prev_state, changes)
    tracked = track_characters(session, adv, characters, parsed, new_state, message_id=head.id, source=source)
    new_state, _ = scene_presence.reconcile(new_state, cast + tracked["new"], source, extracted=True)
    saved = normalize_state(new_state)
    if cold:
        progress = {"cursor": 0, "end": len(path) - len(source), "state": {}}
    if progress:
        saved["_history"] = progress
    session.add(StateSnapshot(adventure_id=adv.id, message_id=head.id, state=saved, source="auto"))
    await session.flush()
    if created is not None:
        created.extend(c.id for c in tracked["new"])
    return True


STATE_MAX_TOKENS = 900
BACKFILL_MIN_TOKENS = 6000  # shorter earlier text: the per-turn tracker already covered it
BACKFILL_CHUNK_TOKENS = 12000
BACKFILL_MAX_TOKENS = 2000


def loads_partial_json(raw: str):
    """Parse model JSON, recovering the complete part of an output that was
    cut off by the token limit (close open strings/arrays/objects)."""
    text = raw[raw.find("{"):] if "{" in raw else raw
    try:
        return json.loads(text[: text.rfind("}") + 1])
    except (ValueError, json.JSONDecodeError):
        pass
    # Walk back to the last complete value, then close every open bracket.
    for cut in range(len(text), 0, -1):
        if text[cut - 1] not in ",[{\"]}0123456789el":
            continue
        head = text[:cut].rstrip().rstrip(",")
        stack, in_str, esc = [], False, False
        for ch in head:
            if in_str:
                esc = ch == "\\" and not esc
                if ch == '"' and not esc:
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "[{":
                stack.append("]" if ch == "[" else "}")
            elif ch in "]}" and stack:
                stack.pop()
        if in_str:
            continue
        try:
            return json.loads(head + "".join(reversed(stack)))
        except (ValueError, json.JSONDecodeError):
            continue
    raise ValueError("no JSON object")
BACKFILL_PROMPT = """[Out of character — bookkeeping task, not part of the story.]
Below is part {part} of {parts} of the EARLIER story, oldest first. The long-term memory so far is:
{prev}
Read the passage and return one JSON object with only what it adds or changes (omit empty keys):
{overview}\
  "promises_add": at most 2 objects {{"text": short commitment, "evidence": verbatim source excerpt, "replaces": optional 1-based previous index}}.
  "promises_resolved": objects {{"index": 1-based previous index, "evidence": verbatim proof of fulfillment or cancellation}}. Ignore player attempts and mere requests.
  "threads_add" / "threads_resolved": the central open questions and mysteries raised / answered, each phrased as a question; at most 3
  "quests_add" / "quests_done": goals taken on / completed
  "relationships": object — for characters whose relationship with the protagonist is established or CHANGES in this passage (a betrayal, a rescue, a debt), name → how they now relate; include what they did
  "events_add": list — at most 4 genuinely important events (betrayals, oaths, deaths, discoveries, first meetings)
  "facts_add": list — lasting facts: ownership of important objects, permanent marks and their cause, identities, names of ships and places; omit current clothing, posture, or temporary conditions from earlier scenes
  "characters": list of {{"name", "appearance", "personality", "role"}} for meaningful named characters (never the protagonist). In appearance record stable features only; no current outfits, held items, or transient conditions
Use only what the passage states. At most 6 items per list, each one short. Output compact JSON only.

Passage:
{text}"""


async def _backfill(session: AsyncSession, adapter, model: str, adv: Adventure, earlier: list[Message], state: dict) -> dict:
    """Read the earlier story into long-term memory once, oldest first.

    Adventures imported with a long history (or tracked before promises,
    plotlines and relationships existed) would otherwise only know what the
    per-turn tracker saw afterwards. Runs once per branch; the result is
    marked `backfilled` and carried forward like any other state."""
    total = sum(msg_tokens(m) for m in earlier)
    state = dict(state)
    if total <= BACKFILL_MIN_TOKENS:
        state["backfilled"] = True
        return state
    overhead = est_tokens(BACKFILL_PROMPT) + est_tokens(json.dumps(
        {k: state[k] for k in ("promises", "threads", "quests", "relationships", "facts")}, ensure_ascii=False)) + 400
    chunk_cap = min(BACKFILL_CHUNK_TOKENS, int((adv.context_tokens - STATE_MAX_TOKENS - REPLY_SAFETY - overhead) * 0.8))
    if chunk_cap < 300:
        state["backfilled"] = True  # window too small to read anything usefully
        return state
    chunks, current, size = [], [], 0
    for m in earlier:
        t = msg_tokens(m)
        if current and size + t > chunk_cap:
            chunks.append(current)
            current, size = [], 0
        current.append(m)
        size += t
    if current:
        chunks.append(current)
    characters = list((await session.execute(select(Character).where(Character.adventure_id == adv.id))).scalars().all())
    for i, chunk in enumerate(chunks, 1):
        text = "\n\n".join(_render(m) for m in chunk)[: int(chunk_cap * CHARS_PER_TOKEN)]
        memory_view = {k: state[k] for k in ("promises", "threads", "quests", "relationships", "facts")}
        prompt = BACKFILL_PROMPT.format(part=i, parts=len(chunks), prev=json.dumps(memory_view, ensure_ascii=False),
                                        overview="", text=text)
        try:
            raw = await adapter.complete([{"role": "user", "content": prompt}], model, temperature=0.1,
                                         max_tokens=BACKFILL_MAX_TOKENS, num_ctx=adv.context_tokens, json_mode=True)
            parsed = loads_partial_json(raw)
        except (_YieldToNarrator, _StaleBranch):
            raise
        except Exception as exc:  # noqa: BLE001 — skip an unreadable part, keep the rest
            log.warning("backfill part %d/%d failed for %s: %s", i, len(chunks), adv.id, exc.__class__.__name__)
            continue
        if not isinstance(parsed, dict):
            continue
        scene_keys = {"location", "time", "scene", "present", "positions", "mood", "pacing"}
        parsed = {k: v for k, v in parsed.items() if k not in scene_keys}
        changes = grounded_promises(state, parsed, chunk)
        _ground_changes(changes, chunk)
        state = apply_state_update(state, changes)
        for entry in parsed.get("characters") or []:
            if isinstance(entry, dict):
                entry.pop("memory", None)
        track_characters(session, adv, characters, parsed, state, message_id=chunk[-1].id)
    state["backfilled"] = True
    log.info("backfilled long-term memory for %s from %d earlier passages", adv.id, len(chunks))
    return normalize_state(state)


SUMMARY_PROMPT = (
    "[Out of character — bookkeeping task, not part of the story.] "
    "Summarise this passage of an interactive story in 2-5 dense sentences. Keep names, places, items, decisions, "
    "promises, relationship changes, injuries and unresolved threads. Keep relationship and intimate developments "
    "specific — who did what with whom, what changed between them, what was agreed or refused — in the story's own "
    "plain terms, not generic phrases like 'they grew closer'. Mark rumours, guesses and beliefs as such, and note "
    "what is still uncertain. Distinguish who witnessed or learned each secret. Preserve changes of possession, "
    "actual routes, elapsed time and outstanding deadlines. Past tense. Output only the summary."
)
MERGE_PROMPT = (
    "[Out of character — bookkeeping task, not part of the story.] "
    "Combine these consecutive story summaries into one shorter summary (3-6 sentences) that keeps every important "
    "name, event, item and unresolved thread, in chronological order. Keep relationship and intimate developments "
    "concrete rather than flattened into generic phrases. When a later summary changes or contradicts an earlier fact, "
    "keep only the current state. Keep outstanding commitments, their owners and terms distinct from resolved "
    "ones. Retain who knows what, the causes of changed loyalties, distances and remaining consequences. "
    "Keep rumours and guesses marked as such. Past tense. Output only the summary."
)


def _render(m: Message) -> str:
    return format_user_turn(m.action_type, m.content) if m.role == "user" else m.content


async def _catch_up(session, adapter, model, adv, path, snap):
    """One chronological pass for both historical records and summaries.

    The cursor lives on the automatic snapshot, so edits, forks and undo share
    the existing snapshot invalidation rules. Never place historical characters
    in the live scene. A new turn may interrupt any provider call.
    """
    job = snap.state["_history"]
    if not (isinstance(job, dict) and type(job.get("cursor")) is int and type(job.get("end")) is int
            and 0 <= job["cursor"] <= job["end"] < len(path)):
        snap.state = normalize_state(snap.state)
        return 0
    cursor, end = job["cursor"], job["end"]
    history = normalize_state(job.get("state"))
    chain = summary_chain(path, await load_summaries(session, adv.id))
    covered = chain[-1][2] + 1 if chain else 0
    cast = list(await session.scalars(select(Character).where(Character.adventure_id == adv.id)))
    made = 0
    output = min(1050, adv.context_tokens // 4)
    budget = adv.context_tokens - output - REPLY_SAFETY
    target = min(BACKFILL_CHUNK_TOKENS, budget * 2 // 3)
    while cursor < end:
        summarise = adv.auto_summarize and cursor >= covered
        summary_instruction = (
            '  "summary": required first key, a concise 5-8 sentence chronological summary of this passage alone. '
            'Keep names, decisions, relationships, ownership, unresolved commitments and who knows what. '
            'Distinguish intentions from outcomes and rumours from facts.\n' if summarise else "")
        prior = {key: history[key] for key in ("promises", "threads", "quests", "relationships", "facts") if history[key]}
        context = json.dumps(prior, ensure_ascii=False)
        header = BACKFILL_PROMPT.format(part=cursor + 1, parts=end, overview=summary_instruction,
                                        prev=context if est_tokens(context) < budget // 3 else "{}", text="")
        size, stop = 0, cursor
        boundary = min(end, covered) if cursor < covered else end
        while stop < boundary:
            extra = msg_tokens(path[stop])
            if stop > cursor and size + extra > target:
                break
            size += extra
            stop += 1
        while stop > cursor:
            chunk = path[cursor:stop]
            task = [{"role": "user", "content": header + "\n\n".join(_render(m) for m in chunk)}]
            if TokenCounter()(task) <= budget:
                break
            stop -= 1
        else:
            log.warning("Earlier passage exceeds the current memory budget")
            return made
        raw = await adapter.complete(task, model, temperature=0.1, max_tokens=output,
                                     num_ctx=adv.context_tokens, json_mode=True)
        try:
            parsed = loads_partial_json(raw)
        except ValueError:
            return made
        if not isinstance(parsed, dict):
            return made
        summary = parsed.get("summary")
        if summarise and (not isinstance(summary, str) or not summary.strip()):
            fallback = continuation_task([], SUMMARY_PROMPT + "\n\nPassage:\n" + "\n\n".join(_render(m) for m in chunk),
                                         context_tokens=adv.context_tokens, max_tokens=300)
            summary = await adapter.complete(fallback, model, temperature=0.2, max_tokens=300, num_ctx=adv.context_tokens)
        if summarise and isinstance(summary, str) and summary.strip():
            session.add(Summary(adventure_id=adv.id, start_id=chunk[0].id, end_id=chunk[-1].id,
                                covered_ids=[m.id for m in chunk], level=0, content=summary.strip()))
            covered = stop
            made += 1
        changes = grounded_promises(history, parsed, chunk)
        _ground_changes(changes, chunk)
        history = apply_state_update(history, changes)
        # Keep established, stable profiles. Old events do not establish what
        # a character remembers now or where they are in the current room.
        entries = parsed.get("characters")
        if isinstance(entries, list):
            profiles = [{k: e[k] for k in ("name", "appearance", "personality", "role") if k in e}
                        for e in entries if isinstance(e, dict) and isinstance(e.get("name"), str)
                        and any(_mentioned(e["name"], m.content) for m in chunk)]
            track_characters(session, adv, cast, {"characters": profiles}, history, message_id=chunk[-1].id)
        cursor = stop
        snap.state = {**snap.state, "_history": {"cursor": cursor, "end": end, "state": history}}
        await adapter.checkpoint()

    live = normalize_state(snap.state)
    # Current records win, including the entire scene, inventory and whereabouts.
    for key in ("promises", "threads", "quests", "facts", "events"):
        older = [v for v in history[key] if not any(_same_item(v, n) for n in live[key])]
        live[key] = (older + live[key])[-LIST_CAPS[key]:]
    live["relationships"] = {**history["relationships"], **live["relationships"]}
    live["backfilled"] = True
    snap.state = normalize_state(live)
    await adapter.checkpoint()
    return made


async def _summarize(
    session: AsyncSession,
    adapter,
    model: str,
    adv: Adventure,
    path: list[Message],
    window_start: int,
    story_messages: list[dict],
) -> tuple[int, int]:
    """Summarise old text. Pre-emptively summarises anything outside the
    newest KEEP_RAW_FRAC of the budget (in chunks of a useful size), and
    always covers everything older than `window_start` — the part of the
    story the next prompt can no longer hold verbatim."""
    budget = max(1024, adv.context_tokens - adv.max_tokens - REPLY_SAFETY)
    keep_raw = int(budget * KEEP_RAW_FRAC)
    chunk_min = min(CHUNK_MIN_TOKENS, int(budget * 0.15))
    chunk_max = min(CHUNK_MAX_TOKENS, max(400, int(budget * 0.35)))
    summaries = await load_summaries(session, adv.id)
    chain = summary_chain(path, summaries)
    u = chain[-1][2] + 1 if chain else 0

    # limit: first position whose suffix fits in keep_raw
    limit, acc = len(path), 0
    while limit > 0 and acc + msg_tokens(path[limit - 1]) <= keep_raw:
        acc += msg_tokens(path[limit - 1])
        limit -= 1
    limit = min(max(limit, window_start), len(path) - MIN_RECENT)
    # While the whole story still fits verbatim with room to spare, nothing
    # is summarised: summaries would never be used and each one costs a call.
    # Pre-emptive summarising starts only as the story nears the window size.
    story_tokens = sum(msg_tokens(m) for m in path)
    if story_tokens > BACKFILL_CHUNK_TOKENS and u < window_start:
        # For a backlog each chunk is self-contained. Replaying a 120K context
        # here both wastes time and lets future passages leak into summaries.
        story_messages = []
        chunk_max = min(7000, max(chunk_max, budget // 3))
    if window_start <= 0 and story_tokens < budget * PREEMPT_START_FRAC:
        limit = 0

    made = 0
    while u < limit and made < (MAX_CATCHUP_CHUNKS if u < window_start else MAX_CHUNKS_PER_RUN):
        avail = sum(msg_tokens(m) for m in path[u:limit])
        if avail < chunk_min and u >= window_start:
            break  # nothing urgent, and not enough for a worthwhile summary yet
        end, t = u, 0
        while end < limit and (t < chunk_max or end - u < 2):
            t += msg_tokens(path[end])
            end += 1
            if t >= chunk_max:
                break
        task = None
        chunk = []
        while end > u:
            chunk = path[u:end]
            try:
                task = continuation_task(story_messages, SUMMARY_PROMPT + "\n\nPassage:\n" + "\n\n".join(_render(m) for m in chunk),
                                         context_tokens=adv.context_tokens, max_tokens=300)
                break
            except ContextBudgetError:
                end -= 1
        if end == u or task is None:
            log.warning("summarisation skipped: an individual passage exceeds context budget")
            break
        content = (
            await adapter.complete(
                task,
                model,
                temperature=0.2,
                max_tokens=300,
                num_ctx=adv.context_tokens,
            )
        ).strip()
        if not content:
            break
        s = Summary(adventure_id=adv.id, start_id=chunk[0].id, end_id=chunk[-1].id, covered_ids=[m.id for m in chunk], level=0, content=content)
        session.add(s)
        await session.flush()
        summaries.append(s)
        made += 1
        u = end

    # Merge the oldest summaries once the layer gets big.
    merged = 0
    cap = int(budget * SUMMARY_FRAC * 0.6)
    while merged < 2:
        chain = summary_chain(path, summaries)
        if len(chain) < 2 or sum(est_tokens(s.content) for s, _, _ in chain) <= cap:
            break
        group = chain[: min(MERGE_GROUP, len(chain))]
        task = None
        while len(group) >= 2:
            try:
                task = continuation_task(story_messages, MERGE_PROMPT + "\n\nSummaries:\n" + "\n\n".join(s.content for s, _, _ in group),
                                         context_tokens=adv.context_tokens, max_tokens=400)
                break
            except ContextBudgetError:
                group = group[:-1]
        if len(group) < 2 or task is None:
            log.warning("summary merge skipped: required summaries exceed context budget")
            break
        from .generation import thinking_mode, think_kwargs, wants_thinking
        reasoning = think_kwargs(adapter, wants_thinking(await thinking_mode(), "memory_merge"))
        content = (
            await adapter.complete(
                task,
                model,
                temperature=0.2,
                max_tokens=400,
                num_ctx=adv.context_tokens,
                **reasoning,
            )
        ).strip()
        if not content:
            break
        covered = [cid for s, _, _ in group for cid in (s.covered_ids or [])]
        s = Summary(
            adventure_id=adv.id,
            start_id=group[0][0].start_id,
            end_id=group[-1][0].end_id,
            covered_ids=covered,
            level=max(s.level for s, _, _ in group) + 1,
            content=content,
        )
        session.add(s)
        await session.flush()
        summaries.append(s)  # the originals stay (other branches / undo may still want them)
        merged += 1
    return made, merged
