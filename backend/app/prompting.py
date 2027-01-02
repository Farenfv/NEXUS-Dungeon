"""Prompt assembly.

Builds a chat-style message list:
  system  — mode instructions, plot essentials, characters, world entries,
            current story state, summaries of earlier events, recalled moments
  history — the recent part of the active story path
  system  — author's note, placed just before the newest turn so it steers
            style without getting buried

*What* goes in (and how much) is decided by memory.build_context under a
token budget; this module only formats.
"""

import re

from .models import Adventure, Character, Message, WorldEntry
from .defaults import DEFAULT_NARRATION_TOKENS

KEYWORD_SCAN_WINDOW = 6  # how many recent messages trigger world entries

DEFAULT_SYSTEM_PROMPTS = {
    "adventure": (
        "You are the narrator and game master of an interactive text adventure. "
        "Write vivid, specific second-person narration (\"you\"). Describe the outcome "
        "of the player's latest action, how the world and its characters respond, and what "
        "the player now perceives. Never decide the player's actions, thoughts or words for "
        "them. End at a natural point where the player can act."
    ),
    "story": (
        "You are a collaborative fiction co-writer. Continue the story in the "
        "established tone, tense and point of view. When the user adds story text, "
        "treat it as canon and continue seamlessly from it. Usually 1-3 paragraphs."
    ),
    "roleplay": (
        "You are roleplaying the non-player characters described below. Stay in "
        "character: keep each one's personality, knowledge and speech style "
        "consistent. Write their dialogue and actions, plus brief scene narration. "
        "Never write dialogue or actions for the player's character."
    ),
    "world": (
        "You narrate a persistent, living world. Track places, factions and "
        "characters described below; let events unfold with consequences, and let "
        "the world move on its own between the player's actions. Never decide the "
        "player's actions for them."
    ),
}


def _player_name(characters: list[Character]) -> str | None:
    for c in characters:
        if c.is_player and c.name.strip():
            return c.name.strip()
    return None


def format_user_turn(action_type: str, content: str, player: str | None = None, *, for_narrator: bool = False) -> str:
    content = content.strip()
    who = player or "You"
    if action_type == "do":
        has_subject = re.match(r"^(you|i)\b", content, re.IGNORECASE)
        # Full statements may mix completed actions, attempts, and desires.
        # Reserve the legacy shorthand for bare commands, not those statements.
        if for_narrator and (has_subject or re.search(r"[.!?;]\s+\S", content)
                             or re.match(r"^(?:already|just|want|wish|hope|plan|intend|would like)\b", content, re.I)):
            return f"> Do: {content}"
        if not has_subject:
            content = f"{who} {content[0].lower()}{content[1:]}" if content else who
        return f"> Attempt: {content}" if for_narrator else f"> {content}"
    if action_type == "say":
        delivery, speech = parse_say(content)
        verb = "say" if who == "You" else "says"
        if for_narrator and delivery:
            return f'> {who} {verb} ({delivery}): "{speech}"'
        return f'> {who} {verb}: "{speech}"'
    if action_type == "story":
        return f"[The player adds to the story — treat as canon and continue from it]\n{content}"
    return content


_SAY_LEAD = re.compile(
    r"^(?:i|you)\s+(?P<verb>say|said|ask|asked|reply|replied|answer|answered|whisper|whispered|shout|shouted|"
    r"mutter|muttered|murmur|murmured|call|called|yell|yelled|tell her|tell him|tell them)\b[\s,:]*", re.I)
_SPOKEN_VERBS = {"say", "said", "tell her", "tell him", "tell them", "ask", "asked", "reply", "replied", "answer", "answered"}
_MANNER = r"[a-z]+ly|[a-z]+ing|with a [a-z]+(?: [a-z]+)?|in a [a-z]+(?: [a-z]+)? voice"
_LEAD_MANNER = re.compile(rf"^(?P<d>(?:{_MANNER})(?:\s+and\s+(?:{_MANNER}))?)\s*(?:[,:—–-]\s*|\s+(?=\S))(?P<rest>.+)$", re.I | re.S)
_BARE_MANNER = re.compile(rf"^(?P<d>(?:[a-z]+ly|[a-z]+ing)(?:\s+and\s+(?:[a-z]+ly|[a-z]+ing))?)\s*[,:—–]\s*(?P<rest>.+)$", re.I | re.S)
_STAGE_HEAD = re.compile(r"^\s*(?:\(([^()]{1,80})\)|\*([^*]{1,80})\*|\[([^\[\]]{1,80})\])\s*")
_STAGE_TAIL = re.compile(r"\s*(?:\(([^()]{1,80})\)|\*([^*]{1,80})\*|\[([^\[\]]{1,80})\])\s*$")
_QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”')


def parse_say(content: str) -> tuple[str, str]:
    """Split a Say entry into (delivery direction, spoken words).

    "I say laughingly, hello", "(laughing) hello", "*grins* hello", "hello
    (softly)" and 'I lean in and whisper "come here"' keep the direction out of
    the spoken words. Plain text is spoken verbatim; nothing is reworded.
    """
    text = " ".join(content.strip().split())
    quoted = [x or y for x, y in _QUOTED.findall(text)]
    if quoted:
        rest = " ".join(_QUOTED.sub(" ", text).split())
        rest = _SAY_LEAD.sub("", rest)
        rest = re.sub(r"^(?:i|you)\s+", "", rest, flags=re.I).strip(" ,.:;—–-")
        return rest, " … ".join(q.strip() for q in quoted if q.strip())
    directions: list[str] = []
    while (m := _STAGE_HEAD.match(text)):
        directions.append(next(g for g in m.groups() if g).strip())
        text = text[m.end():]
    while (m := _STAGE_TAIL.search(text)) and m.start() > 0:
        directions.append(next(g for g in m.groups() if g).strip())
        text = text[:m.start()]
    if (lead := _SAY_LEAD.match(text)):
        text = text[lead.end():]
        if lead["verb"].lower() not in _SPOKEN_VERBS:
            directions.append(lead["verb"].lower())
        if (m := _LEAD_MANNER.match(text)):
            directions.append(m["d"])
            text = m["rest"]
    elif (m := _BARE_MANNER.match(text)) and m["d"].split()[0].lower() not in _NOT_MANNER:
        directions.append(m["d"])
        text = m["rest"]
    speech = text.strip().strip('"“”').strip()
    if not speech:
        return "", content.strip()
    return ", ".join(d for d in directions if d), speech


# Ordinary first words that end in -ly/-ing but are speech, not a delivery cue.
_NOT_MANNER = {"only", "really", "early", "family", "sorry", "lovely", "holy", "ugly", "silly", "nothing", "something",
               "anything", "everything", "darling", "king", "morning", "evening", "thing", "sing", "bring", "ring",
               "nearly", "finally", "honestly", "seriously", "actually", "literally", "basically", "obviously"}


def _character_block(characters: list[Character]) -> str:
    from .cards import fill_macros

    user = _player_name(characters) or "you"
    parts = []
    for c in characters:
        # Narrator-introduced characters are tracked per turn in the
        # "characters in focus" reference, so the cached prefix stays stable.
        if not c.name.strip() or getattr(c, "auto_created", False):
            continue
        name = c.name.strip()
        fill = lambda s: fill_macros(s.strip(), name, user)  # noqa: E731
        header = f"- {name}" + (" (the player's character)" if c.is_player else "")
        lines = [header]
        if c.description.strip():
            lines.append(f"  Description: {fill(c.description)}")
        if (getattr(c, "appearance", "") or "").strip():
            lines.append(f"  Appearance: {fill(c.appearance)}")
        if (getattr(c, "story_role", "") or "").strip():
            lines.append(f"  Role in the story: {fill(c.story_role)}")
        if c.personality.strip():
            lines.append(f"  Personality: {fill(c.personality)}")
        if c.speech_style.strip():
            lines.append(f"  Speech style: {fill(c.speech_style)}")
        if (getattr(c, "scenario", "") or "").strip():
            lines.append(f"  Situation: {fill(c.scenario)}")
        if (getattr(c, "example_dialogue", "") or "").strip():
            ex = fill(c.example_dialogue).replace("<START>", "---")
            lines.append("  Example dialogue (voice and style reference only — not events in this story):")
            lines.append("    " + ex.replace(NL, NL + "    "))
        guidance = card_guidance(c)
        if guidance:
            lines.append(f"  Card notes for portraying {name}: {fill(guidance)}")
        parts.append(NL.join(lines))
    return NL.join(parts)


def card_guidance(c) -> str:
    """The imported card's own character instructions (system prompt,
    post-history instructions, character note), so a card transfers whole."""
    extra = getattr(c, "card_extra", None) or {}
    if not isinstance(extra, dict):
        return ""
    texts = [extra.get("system_prompt"), extra.get("post_history_instructions")]
    ext = extra.get("extensions") if isinstance(extra.get("extensions"), dict) else {}
    depth = ext.get("depth_prompt") if isinstance(ext.get("depth_prompt"), dict) else {}
    texts.append(depth.get("prompt"))
    out = []
    for t in texts:
        t = " ".join(str(t or "").split())
        if t and t not in out:
            out.append(t[:1500])
    return " ".join(out)


def _mentioned(name: str, text: str) -> bool:
    name = name.strip()
    return bool(name) and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I) is not None


def _names(c) -> list[str]:
    names = [c.name.strip()]
    extra = getattr(c, "card_extra", None) or {}
    nexus = ((extra.get("extensions") or {}).get("nexus") or {}) if isinstance(extra, dict) else {}
    aliases = nexus.get("aliases") if isinstance(nexus, dict) else None
    if isinstance(aliases, list):
        names += [a.strip() for a in aliases if isinstance(a, str) and a.strip()]
    first = c.name.strip().split(" ")[0] if c.name.strip() else ""
    if len(first) >= 3 and first != c.name.strip():
        names.append(first)
    return names


MEMORIES_IN_PROMPT = 8


def _triggers(c) -> list[str]:
    """AI Dungeon card keys: bring a character into focus, never used for name matching."""
    extra = getattr(c, "card_extra", None) or {}
    nexus = ((extra.get("extensions") or {}).get("nexus") or {}) if isinstance(extra, dict) else {}
    keys = nexus.get("triggers") if isinstance(nexus, dict) else None
    return [k.strip() for k in keys if isinstance(k, str) and len(k.strip()) >= 3] if isinstance(keys, list) else []


def people_section(characters: list[Character], state: dict | None, recent_text: str) -> str:
    """Per-turn character memory: full tracked profiles of the characters
    in focus (present, in the party, or mentioned recently), with their
    current relationship and remembered moments. Others get one line."""
    state = state or {}
    focus_text = " ".join([recent_text, " ".join(str(x) for x in state.get("present") or []),
                           " ".join(str(x) for x in state.get("party") or [])])
    rel = state.get("relationships") if isinstance(state.get("relationships"), dict) else {}
    focus, others = [], []
    for c in characters:
        if not c.name.strip() or c.is_player:
            continue
        (focus if any(_mentioned(n, focus_text) for n in _names(c) + _triggers(c)) else others).append(c)
    lines = []
    for c in focus:
        auto = getattr(c, "auto_created", False)
        bits = []
        if auto:
            for label, value in (("Appearance", c.appearance), ("Role", c.story_role),
                                 ("Personality", c.personality), ("Description", c.description)):
                if (value or "").strip():
                    bits.append(f"{label}: {' '.join(value.split())}")
        branch_rel = next((str(v) for k, v in rel.items() if k.lower() == c.name.strip().lower()), "")
        relation = branch_rel.strip() or (getattr(c, "relationships", "") or "").strip()
        if relation:
            bits.append(f"Relationship: {' '.join(relation.split())}")
        branch = state.get("character_memories") if isinstance(state.get("character_memories"), dict) else {}
        own = next((v for k, v in branch.items() if k.lower() == c.name.strip().lower()), [])
        pinned = [m.strip(" -•\t") for m in (getattr(c, "memories", "") or "").splitlines() if m.strip(" -•\t")]
        # Tracker churn must not evict the player's notes. Keep branch memories
        # in chronological order after removing duplicates and pinned repeats.
        seen = {m.casefold() for m in pinned}
        tracked = []
        for value in reversed(own if isinstance(own, list) else []):
            value = value.strip() if isinstance(value, str) else ""
            if value and value.casefold() not in seen:
                seen.add(value.casefold())
                tracked.append(value)
                if len(tracked) == MEMORIES_IN_PROMPT:
                    break
        memories = list(dict.fromkeys(pinned)) + tracked[::-1]
        if memories:
            bits.append("Remembers: " + "; ".join(memories))
        if bits:
            lines.append(f"- {c.name.strip()} — " + " | ".join(bits))
    known = [c for c in others if getattr(c, "auto_created", False)]
    if known:
        lines.append("Other known characters (presence not established): " + "; ".join(
            c.name.strip() + (f" ({' '.join(c.story_role.split())[:80]})" if (c.story_role or "").strip() else "")
            for c in known[:30]))
    return ("## Characters in focus (tracked; keep them consistent)" + NL + CHARACTER_KNOWLEDGE + NL + NL.join(lines)) if lines else ""


CHARACTER_KNOWLEDGE = (
    "They know only what they witnessed or were told; the narrator knows more. What they witnessed, they recall as it "
    "happened. Keep reports attributed; recalled excerpts and private goals do not confer knowledge. No invented "
    "past conversations or player motives.")


PACING_BY_ACTION = {
    "say": "The player just spoke. Address the player's actual question or remark first, in the addressee's own "
           "voice. If they cannot or won't answer, show a meaningful refusal, uncertainty, or silence; no cutaway, "
           "summary or time skip in place of a response.",
    "do": "Respond to what the player actually did, tried or wanted. Show the result and others' reactions without "
          "inventing the player's next step.",
    "story": "Treat the player's addition as canon and continue directly from its last line.",
    "continue": "Pick up the unfinished action or dialogue at the end of the passage. "
                "The player has given no new action. Stay at their last established position and viewpoint. "
                "Show what happens around them next. If someone leaves, asks or beckons, leave it to the "
                "player to decide whether to follow or answer. Move one consequence forward through a character's "
                "own motives or an ongoing event. Vary the beat instead of repeating the last invitation, "
                "gesture or scenery. Let surprises grow from established causes.",
}
PACING_BY_PHASE = {
    "conversation": "This is a conversation: let it breathe — reactions, subtext and body language over plot jumps.",
    "exploration": "Exploration: reward attention with concrete sensory detail; reveal one thing at a time.",
    "rising tension": "Tension is building: let it escalate, break or resolve according to what the characters actually do.",
    "action": "Action: moment-to-moment, short and concrete; one exchange at a time; outcomes follow from the player's choices.",
    "aftermath": "Aftermath: give room for consequences, injuries, emotions and characters' reactions before moving on.",
    "quiet": "A quiet moment: low stakes, character and atmosphere; a gentle hook is fine if nothing has moved for a while.",
}


def _variety(recent: list[Message], characters: list[Character]) -> str:
    from .continuity import variety_note
    texts = []
    for m in reversed(recent):
        if m.role == "ai":
            texts.append(m.content[-3000:])
            if len(texts) == 5:
                break
    texts.reverse()
    return variety_note(texts, names=[c.name for c in characters if c.name.strip()]) if len(texts) >= 2 else ""


def pacing_note(recent: list[Message], state: dict | None) -> str:
    """Deterministic per-turn pacing guidance from the latest action type
    and the tracked scene phase."""
    latest = recent[-1] if recent else None
    action = latest.action_type if latest is not None and latest.role == "user" else "continue"
    parts = [PACING_BY_ACTION.get(action, PACING_BY_ACTION["continue"])]
    if action in ("do", "say"):
        parts.append("Resolve references in the new input from the immediate exchange first. Carry forward the "
                     "same person, object or body part when clear; don't switch to an older subject just because it is recalled. "
                     "If genuinely unclear, keep the reply noncommittal rather than silently picking a new referent. "
                     "Follow the established register and the author's tone; use direct, concrete words instead of vague substitutes.")
    if action == "say":
        if "?" in latest.content:
            parts.append("Open with the addressee's in-character reaction to the question. "
                         "Answer from their knowledge of the scene as it stands after the last exchange.")
        parts.append("If the line has a named addressee, let that character respond first when present and able. "
                     "Name speakers at their first line and each speaker change, without changing who the player addressed.")
    phase = str((state or {}).get("pacing") or "").strip().lower()
    if phase in PACING_BY_PHASE:
        parts.append(PACING_BY_PHASE[phase])
    return "(Pacing: " + " ".join(parts) + ")"


def active_world_entries(entries: list[WorldEntry], recent_text: str) -> list[WorldEntry]:
    hay = recent_text.lower()
    picked = []
    for e in entries:
        if not e.content.strip():
            continue
        if e.always_on:
            picked.append(e)
            continue
        kws = [k.strip().lower() for k in (e.keywords or "").split(",") if k.strip()]
        if e.name.strip():
            kws.append(e.name.strip().lower())
        if any(re.search(rf"\b{re.escape(k)}\b", hay) for k in kws):
            picked.append(e)
    return picked


NL = "\n"





def target_words(adventure: Adventure) -> int:
    budget = getattr(adventure, "max_tokens", None) or DEFAULT_NARRATION_TOKENS
    # Leave room for dialogue/punctuation and a closing sentence; tokens are
    # not words. This is a soft writing target, never a larger output cap.
    return max(5, (budget * 55 // 100) // 5 * 5)


def length_reminder(adventure: Adventure) -> str:
    """Short per-turn reminder on the final user turn. Measured with a real
    model (docs/evidence/narrator-readiness): system-prompt guidance alone
    left ~77% of 160-token turns hitting the cap. It rides with the other
    per-turn material, so the cached prompt prefix is unchanged."""
    return f"(Narrator: about {target_words(adventure)} words this turn, ending on a complete sentence.)"


def _scope(budget: int) -> str:
    """What a turn of this size should accomplish; short turns stay fast but complete."""
    if budget <= 220:
        return ("Short turn: show the result of the player's input and one meaningful development (a reaction, "
                "a reveal, a decision, a change in the scene). No recap, no filler.")
    if budget <= 480:
        return ("Medium turn: show the result, the characters' reactions and dialogue, and concrete sensory detail; "
                "let the scene progress as far as it naturally would.")
    return ("Long turn: develop the scene fully with specific detail, dialogue and the other characters' actions and "
            "intentions, progressing as far as the situation naturally goes without taking the player's choices.")


def instructions(adventure: Adventure, adult_mode: bool = False) -> str:
    mode = adventure.mode if adventure.mode in DEFAULT_SYSTEM_PROMPTS else "adventure"
    base = adventure.system_prompt.strip() or DEFAULT_SYSTEM_PROMPTS[mode]
    budget = getattr(adventure, "max_tokens", None) or DEFAULT_NARRATION_TOKENS
    words = target_words(adventure)
    length = (
        f"Response budget: at most {budget} tokens. Aim for about {words} words or fewer; "
        "this length guidance overrides paragraph counts above. " + _scope(budget) + " "
        "End on a complete sentence, where the player naturally acts; do not end every turn on a cliffhanger "
        "or a question. Never end with a dangling dialogue lead-in such as 'You say'. "
        "Never invent the player's next actions, thoughts or dialogue. DO: Accept completed, unopposed actions "
        "within the player's control. Start after completed actions; resolve an attempt without guaranteeing success or agreement; "
        "a wish or plan is not an action. Read mixed input clause by clause. SAY responds to the "
        "supplied words, and a parenthesis after 'say' is how the player delivers the line, never part of it; "
        "STORY treats the supplied text as canon; CONTINUE advances the surroundings and NPCs while leaving the "
        "player's choices open."
    )
    return (base + NL + NL + length + NL + NL + NARRATION_CRAFT)


NARRATION_CRAFT = (
    "Narration craft:\n"
    "- Continuity: begin where the passage ended. No scene jumps, time skips or moves without cause. Time passes "
    "in proportion to talk, work, travel and rest. Keep the time of day unless enough time passes. Respect schedules. "
    "Use established routes, distances and obstacles. A destination is not an arrival.\n"
    "- Pacing: let each scene move at its natural speed. Play out meaningful beats; compress uneventful time the "
    "player has committed to. Quiet beats and settled outcomes don't need a new crisis.\n"
    "- Characters: keep distinct voices, relationships and boundaries. Let them take initiative on- or off-screen "
    "according to their goals, routines and elapsed time. Reveal relevant changes through evidence. They know only "
    "what they witnessed or were told, never private thoughts; don't re-ask settled questions. Let trust, tensions "
    "and loyalties change through specific choices. Carry their consequences into later encounters.\n"
    "- Player agency: leave the player's choices, speech, thoughts and feelings to them.\n"
    "- Physical continuity: track arrivals, departures, positions, posture, injuries, clothing and objects from the "
    "latest prose. The tracked cast may be incomplete. Keep stable features, but continuity of identity does not "
    "mean continuity of outfit.\n"
    "- Writing: vary gestures, imagery and rhythm; avoid repeating recent phrasing. Prefer specific, concrete wording; "
    "in intimate or explicit scenes, name bodies and acts plainly "
    "in the words these characters would use rather than vague stand-ins.\n"
    "- Identity: keep each character's exact name, titles, appearance and history distinct.\n"
    "- Memory: player canon and the latest passage outrank automatic notes. Keep established promises and facts; "
    "leave uncertain history uncertain."
)


def character_section(characters: list[Character]) -> str:
    block = _character_block(characters)
    return "## Characters" + NL + block if block else ""


def world_section(entries: list[WorldEntry]) -> str:
    if not entries:
        return ""
    return "## World" + NL + NL.join(f"- {e.name} ({e.kind}): {e.content.strip()}" for e in entries)


def essentials_section(adventure: Adventure) -> str:
    pe = adventure.plot_essentials.strip()
    return "## Plot essentials (always true)" + NL + pe if pe else ""


def state_section(state: dict | None, *, heading: str = "Current state (tracked; latest prose and player corrections take priority)") -> str:
    if not state:
        return ""
    lines = []
    if state.get("location"):
        lines.append(f"Location: {state['location']}")
    if state.get("time"):
        lines.append(f"Time: {state['time']}")
    if state.get("scene"):
        lines.append(f"Scene now: {state['scene']}")
    if state.get("present") or state.get("positions"):
        positions = {name.casefold(): value for name, value in (state.get("positions") or {}).items()}
        names = list(state.get("present") or []) if "present" in state else list(state["positions"])
        if positions.get("you") and not any(n.casefold() == "you" for n in names):
            names.append("You")
        if names:
            lines.append("Present (tracked; others may be here): " + "; ".join(
                f"{n} — {positions[n.casefold()]}" if positions.get(n.casefold()) else n for n in names))
    if state.get("mood"):
        lines.append(f"Mood: {state['mood']}")
    for key, label in (("inventory", "Inventory"), ("party", "Companions"), ("quests", "Goals/quests")):
        if state.get(key):
            lines.append(f"{label}: " + "; ".join(state[key]))
    if state.get("promises"):
        lines.append("Promises and debts (still open):" + NL + NL.join(f"- {p}" for p in state["promises"]))
    if state.get("threads"):
        lines.append("Unresolved plotlines:" + NL + NL.join(f"- {t}" for t in state["threads"]))
    if state.get("relationships"):
        lines.append("Relationships: " + "; ".join(f"{k} — {v}" for k, v in state["relationships"].items() if v))
    if state.get("npcs"):
        lines.append("Characters met: " + "; ".join(f"{k} — {v}" if v else k for k, v in state["npcs"].items()))
    if state.get("events"):
        label = "Key events so far (oldest first)" if heading == "Current state (tracked)" else "Relevant recorded events (in story order)"
        lines.append(label + ":" + NL + NL.join(f"- {e}" for e in state["events"]))
    if state.get("facts"):
        lines.append("Established facts:" + NL + NL.join(f"- {f}" for f in state["facts"]))
    if state.get("beliefs"):
        lines.append("Unconfirmed (rumours, guesses, beliefs — not facts):" + NL + NL.join(f"- {b}" for b in state["beliefs"]))
    if state.get("conditions"):
        lines.append("Temporary conditions (last recorded; check latest prose): " + "; ".join(state["conditions"]))
    for key, label in (("goals", "Current goals and motives (narrator only)"), ("whereabouts", "Last known whereabouts (not present)"),
                       ("schedules", "Established schedules and deadlines"), ("places", "Places"),
                       ("factions", "Factions and settlements")):
        if state.get(key):
            lines.append(f"{label}: " + "; ".join(f"{k} — {v}" for k, v in state[key].items() if v))
    # character_memories are rendered per character in "Characters in focus".
    return "## " + heading + NL + NL.join(lines) if lines else ""


def summary_section(summaries: list[str]) -> str:
    if not summaries:
        return ""
    return "## Story so far (summary of earlier events, oldest first)" + NL + (NL + NL).join(summaries)


def recall_section(recalled: list[str], boundary: bool = False) -> str:
    if not recalled:
        return ""
    from .recall import HISTORICAL_CAVEAT
    # The player is asking about the past (opening-turn records present): spell out
    # what characters may know about it. Kept out of ordinary turns to save context.
    boundary = boundary or any(r.startswith("Player's ") for r in recalled)
    head = HISTORICAL_CAVEAT + NL + (KNOWLEDGE_BOUNDARY + NL if boundary else "")
    return "## Relevant earlier moments (verbatim excerpts)" + NL + head + NL.join(f"- {r}" for r in recalled)


# The narrator knows the record; characters don't automatically.
KNOWLEDGE_BOUNDARY = (
    "Narrator's record of what happened: a character knows an event only if they were present or were told about it. "
    "A character who was there remembers it as recorded, especially a significant moment they are asked about; they may "
    "be vague about minor details or choose to lie in character, but never invent events or quotes that contradict "
    "the record.")


def build_messages(
    adventure: Adventure,
    recent: list[Message],
    characters: list[Character],
    world_entries: list[WorldEntry],
    *,
    state: dict | None = None,
    summaries: list[str] | None = None,
    recalled: list[str] | None = None,
    adult_mode: bool = False,
    section_overrides: dict[str, str] | None = None,
    history_overrides: dict[str, str] | None = None,
) -> list[dict]:
    """`recent` is the tail of the story path that fits in the budget;
    `world_entries` are already selected (see memory.build_context).

    Ordering is chosen for KV-cache reuse: everything that rarely changes
    (instructions, essentials, characters, summaries, the story itself)
    forms a stable prefix; per-turn material (state, triggered world
    entries, recalled excerpts, author's note) rides on the final user
    turn, so each new turn only costs the new tokens."""
    player = _player_name(characters)
    overrides = section_overrides or {}
    parts = [
        instructions(adventure, adult_mode),
        overrides["essentials"] if "essentials" in overrides else essentials_section(adventure),
        overrides["characters"] if "characters" in overrides else character_section(characters),
        overrides["summaries"] if "summaries" in overrides else summary_section(summaries or []),
    ]
    msgs: list[dict] = [{"role": "system", "content": (NL + NL).join(p for p in parts if p)}]
    recent_text = " ".join(m.content for m in recent[-KEYWORD_SCAN_WINDOW:])
    volatile = [p for p in (overrides.get("decisions", ""), overrides.get("experience_focus", ""),
                           overrides["world"] if "world" in overrides else world_section(world_entries),
                           overrides["people"] if "people" in overrides else people_section(characters, state, recent_text),
                           overrides["state"] if "state" in overrides else state_section(state), overrides.get("observations", ""),
                           overrides["recalled"] if "recalled" in overrides else recall_section(recalled or []),
                           overrides.get("latest_exchange", "")) if p]

    # A long chain of Continue turns is one assistant message. Join once
    # instead of copying the entire growing transcript for each passage.
    narration = []
    for m in recent:
        raw = (history_overrides or {}).get(m.id, m.content)
        if m.role == "user":
            if narration:
                msgs.append({"role": "assistant", "content": (NL + NL).join(narration)})
                narration.clear()
            msgs.append({"role": "user", "content": format_user_turn(m.action_type, raw, player, for_narrator=True)})
        else:
            narration.append(raw)
    if narration:
        msgs.append({"role": "assistant", "content": (NL + NL).join(narration)})

    # Chat models need a user turn to answer: nudge for "continue" / empty story.
    if msgs[-1]["role"] != "user":
        cue = "Begin the story." if not recent and not summaries else "Continue."
        msgs.append({"role": "user", "content": cue})

    # Per-turn context and the author's note ride on the final user turn.
    # (Many chat templates — Gemma, Mistral — mangle a mid-conversation
    # system message, and models then echo it back as story text.)
    content = msgs[-1]["content"]
    if volatile:
        content = (
            "[Narrator reference — use each section according to its source; never quote this block]"
            + NL + (NL + NL).join(volatile) + NL + "[End of reference]" + NL + NL + content
        )
    note = adventure.authors_note.strip()
    if corrections := overrides.get("canon"):
        content += NL + NL + corrections
    note_block = overrides.get("note", f"(Author's note: {note} — style guidance for the narrator; follow it, never mention it.)" if note else "")
    if note_block:
        content += NL + NL + note_block
    variety = overrides["variety"] if "variety" in overrides else _variety(recent, characters)
    if variety:
        content += NL + NL + variety
    pacing = overrides["pacing"] if "pacing" in overrides else pacing_note(recent, state)
    if pacing:
        content += NL + NL + pacing
    reminder = overrides.get("length", length_reminder(adventure))
    if reminder:
        content += NL + NL + reminder
    msgs[-1] = {"role": "user", "content": content}
    return msgs


def continuation_task(
    story_messages: list[dict], instruction: str, *, context_tokens: int | None = None,
    max_tokens: int = 0, token_counter=None, preserve_last_assistant: bool = False,
) -> list[dict]:
    """Reuse the story prompt as a prefix for a background task (state
    extraction, summarising) so the model server's KV cache for the story
    stays valid — swap only the final user turn for the task."""
    prefix = list(story_messages[:-1])
    task = {"role": "user", "content": instruction}
    if context_tokens is None:
        return prefix + [task]
    from .context_budget import ContextBudgetError, REPLY_SAFETY, TokenCounter, shorten_to_fit
    counter = token_counter or TokenCounter()
    budget = context_tokens - max_tokens - REPLY_SAFETY
    protected = next((m for m in reversed(prefix) if m["role"] == "assistant"), None) if preserve_last_assistant else None
    # Keep the byte-identical prefix when possible, then remove old history.
    # Never truncate a bookkeeping passage and later claim full coverage of it.
    while counter(prefix + [task]) > budget:
        removable = next((i for i, m in enumerate(prefix) if m is not protected and m["role"] != "system"), None)
        if removable is None and protected is not None:
            # Imports can merge dozens of narration passages into a single
            # assistant message. Keep its current-scene tail and the system
            # context rather than dropping either one whole to make room.
            slot = next(i for i, m in enumerate(prefix) if m is protected)
            def fits_scene(value):
                prefix[slot] = {**protected, "content": value}
                return counter(prefix + [task]) <= budget
            scene = shorten_to_fit(protected["content"], fits_scene, tail=True)
            if scene and fits_scene(scene):
                return prefix + [task]
            raise ContextBudgetError("Question, story instructions and current scene do not fit. Increase the context window.")
        if removable is None:
            removable = next((i for i, m in enumerate(prefix) if m is not protected), None)
        if removable is None:
            raise ContextBudgetError("Bookkeeping instruction and required source text do not fit the context window")
        prefix.pop(removable)
    return prefix + [task]
