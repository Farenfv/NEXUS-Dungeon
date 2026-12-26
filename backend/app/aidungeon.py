"""Import the user's own AI Dungeon exports.

AI Dungeon has no public API and its terms forbid downloading content from
the service, so NEXUS never talks to it. This module only converts files the
user exported from their own account, e.g. with AIDungeon_Exporter
(github.com/andrew36999/AIDungeon_Exporter) or AI Dungeon's own story-card
export. Shapes accepted (all tolerant of missing fields):

* adventure  — {"title", "description", "memory", "authorsNote",
                "storyCards": [...], "actions": [{"text", "type"}], "state": {"instructions": {"custom"}}}
* scenario   — {"title", "description", "prompt", "memory", "authorsNote", "storyCards", "options"?}
* story cards — [{"keys", "value"|"entry", "type", "title"}]
* a list of adventures/scenarios, or a dict wrapping one under "adventure"/"scenario"/"data".
"""

from __future__ import annotations

import re
import uuid
from typing import Any
from datetime import datetime, timezone

_KIND = {"location": "location", "place": "location", "faction": "faction", "item": "item", "object": "item"}
_PLACEHOLDER = re.compile(r"\$\{([^}]*)\}")


def _date(v) -> str | None:
    if isinstance(v, dict):  # BSON-style {"$date": ...}
        v = v.get("$date")
    return v if isinstance(v, str) else None


def _s(v) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _unwrap(obj):
    if isinstance(obj, dict):
        for k in ("adventure", "scenario"):
            if isinstance(obj.get(k), dict):
                return obj[k]
        if isinstance(obj.get("data"), dict) and not obj.get("spec"):
            inner = obj["data"]
            for k in ("adventure", "scenario"):
                if isinstance(inner.get(k), dict):
                    return inner[k]
    return obj


def _is_card_list(obj) -> bool:
    return (isinstance(obj, list) and bool(obj) and all(isinstance(c, dict) for c in obj)
            and all(("value" in c or "entry" in c) and ("keys" in c or "title" in c) for c in obj))


def detect(obj) -> str | None:
    """'adventure' | 'scenario' | 'story_cards' | 'list' | None."""
    obj = _unwrap(obj)
    if _is_card_list(obj):
        return "story_cards"
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj):
        kinds = {detect(x) for x in obj}
        return "list" if kinds & {"adventure", "scenario"} else None
    if not isinstance(obj, dict) or obj.get("spec") or obj.get("format"):
        return None  # character cards / NEXUS exports are handled elsewhere
    if isinstance(obj.get("actions"), list):
        return "adventure"
    state = obj.get("state")
    has_prompt = "prompt" in obj or (isinstance(state, dict) and isinstance(state.get("prompt"), str))
    if has_prompt and any(key in obj for key in ("memory", "plotEssentials", "storyCards", "authorsNote", "title")):
        return "scenario"
    return None


def items(obj) -> list[tuple[str, Any]]:
    """Flatten a file into (kind, payload) pairs."""
    kind = detect(obj)
    obj = _unwrap(obj)
    if kind == "list":
        out = []
        for x in obj:
            k = detect(x)
            if k in ("adventure", "scenario"):
                out.append((k, _unwrap(x)))
        return out
    return [(kind, obj)] if kind else []


def story_card_entries(cards_in) -> list[dict]:
    out = []
    for c in cards_in if isinstance(cards_in, list) else []:
        if not isinstance(c, dict) or c.get("deletedAt"):
            continue
        content = _s(c.get("value") or c.get("entry") or c.get("description")).strip()
        if not content:
            continue
        keys = c.get("keys") or []
        if isinstance(keys, str):
            keys = [k.strip() for k in keys.split(",")]
        keys = [_s(k).strip() for k in keys if _s(k).strip()]
        name = _s(c.get("title")).strip() or (keys[0] if keys else "Story card")
        if is_character_card(c):
            continue  # becomes a Character (story_card_characters), not a World entry
        out.append({"name": name[:200], "kind": _KIND.get(_s(c.get("type")).lower(), "lore"), "content": content,
                    "keywords": ", ".join(keys)[:2000], "always_on": False})
    return out


def is_character_card(c: dict) -> bool:
    return _s(c.get("type")).strip().lower() in ("character", "characters", "npc", "person")


_PLAYER_MARK = re.compile(r"\b(you|protagonist|player|main character|mc)\b", re.I)


def card_character(title: str, value: str, keys: str = "", description: str = "") -> dict:
    """A Character from an AI Dungeon character card. 'Caitlin Chen (Prime Minister)'
    -> name 'Caitlin Chen', role 'Prime Minister'; 'Re (You/Protagonist)' -> the player."""
    title = title.strip()
    m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", title)
    name, note = (m.group(1).strip(), m.group(2).strip()) if m else (title, "")
    is_player = bool(note and _PLAYER_MARK.search(note))
    aliases = [a for a in {title, re.sub(r"^the\s+", "", name, flags=re.I)} if a and a != name]
    if note and not is_player:
        aliases.append(note)
    triggers = [k.strip() for k in (keys or "").split(",") if k.strip()]
    return {"name": (name or "Unnamed")[:200], "description": value.strip(), "is_player": is_player,
            "story_role": "" if is_player else note[:300],
            "creator_notes": description.strip()[:2000],
            "card_extra": {"extensions": {"nexus": {"aliases": aliases[:20], "triggers": triggers[:50],
                                                    "source": "aidungeon_story_card"}}}}


_PERSON = re.compile(r"\b(he|she|his|her|him|they|years? old|girl|boy|man|woman|student|instructor|captain|"
                     r"professor|commander|king|queen|personality|appearance|eyes|hair)\b", re.I)
_PLACE = re.compile(r"\b(city|town|room|office|academy|forest|woods|area|dorm|classroom|center|building|void|"
                    r"located|district|kingdom)\b", re.I)


def looks_like_character(name: str, content: str) -> bool:
    """For repairing older imports that stored every card as World 'lore'."""
    head = f"{name} {content[:400]}"
    return len(_PERSON.findall(head)) >= 2 and not _PLACE.search(name)


def story_card_characters(cards_in) -> list[dict]:
    out = []
    for c in cards_in or []:
        if not isinstance(c, dict) or c.get("deletedAt") or not is_character_card(c):
            continue
        value = _s(c.get("value") or c.get("entry")).strip()
        keys = c.get("keys") or []
        keys = ", ".join(_s(k) for k in keys) if isinstance(keys, list) else _s(keys)
        if value:
            out.append(card_character(_s(c.get("title")) or keys.split(",")[0], value, keys, _s(c.get("description"))))
    return out


def _fill_placeholders(text: str) -> str:
    """AI Dungeon scenario prompts ask the player things like ${Your name?}.
    NEXUS has no prompt-time questions, so `${character.name}`-style names
    become {{user}} and other questions become a bracketed note."""
    def sub(m):
        inner = m.group(1).strip()
        if re.search(r"\bname\b", inner, re.I):
            return "{{user}}"
        return f"[{inner}]"

    return _PLACEHOLDER.sub(sub, text)


def _text_fields(obj: dict) -> dict[str, str]:
    """Flat exporter fields take precedence over known state/details fields."""
    out: dict[str, str] = dict.fromkeys(("opening", "plot_essentials", "authors_note", "instructions"), "")
    for part in (obj, obj.get("state"), obj.get("details")):
        if not isinstance(part, dict):
            continue
        for target, keys in (("opening", ("prompt",)), ("plot_essentials", ("memory", "plotEssentials")),
                             ("authors_note", ("authorsNote",)), ("instructions", ("instructions",))):
            if out[target]:
                continue
            for key in keys:
                value = part.get(key)
                if key == "instructions" and isinstance(value, dict):
                    value = next((value[k] for k in ("custom", "scenario", "text", "instructions")
                                  if isinstance(value.get(k), str) and value[k].strip()), "")
                if isinstance(value, str) and value.strip():
                    out[target] = value.strip()
                    break
    return out


_SAY = re.compile(r'^(?:you|i)\s+(?:say|says|said|ask|asks|shout|shouts|whisper|whispers)\s*[:,]?\s*["“](.*?)["”]?\s*$',
                  re.IGNORECASE | re.DOTALL)


# Exporter headings that mark the next player input ("**You say**", "**You do**").
_HEADING = re.compile(r"^\s*\*\*\s*(?:you\s+)?(?:say|do|story|continue|see)\s*\*\*\s*$", re.I)
_SEPARATOR = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")


def clean_narration(text: str, *, first: bool = False) -> str:
    """Remove exporter structure (input headings, separators, a leading '# Title')
    without touching story prose."""
    lines = text.replace("\r\n", "\n").split("\n")
    if first:
        while lines and not lines[0].strip():
            lines.pop(0)
        if lines and re.match(r"^#\s+\S", lines[0]):
            lines.pop(0)
    kept = [line for line in lines if not _HEADING.match(line)]
    while kept and (not kept[-1].strip() or _SEPARATOR.match(kept[-1])):
        kept.pop()
    while kept and (not kept[0].strip() or _SEPARATOR.match(kept[0])):
        kept.pop(0)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def normalize_player_turn(action: str, text: str) -> tuple[str, str]:
    """('do', 'You say "Where am I?"') -> ('say', 'Where am I?'); drops '> ' and
    doubled 'You You'. Story entries are kept verbatim."""
    t = re.sub(r"^>\s*", "", text.strip())
    if action == "story":
        return action, t
    t = re.sub(r"^(?:you\s+)+(?=you\b)", "", t, flags=re.I)
    m = _SAY.match(t)
    if m and m.group(1).strip() and re.search(r'["”]\s*$', t) and not re.search(r'["“”]', m.group(1)):
        return "say", m.group(1).strip()
    return action, t


def _player_turn(kind: str, text: str) -> tuple[str, str]:
    """AI Dungeon stores inputs already formatted ("\\n> You open the door.").
    NEXUS stores the raw action and formats it at prompt time."""
    t = text.strip()
    t = re.sub(r"^>\s*", "", t)
    if kind == "say":
        m = _SAY.match(t)
        if m:
            return "say", m.group(1).strip()
        return normalize_player_turn("do", t)
    if kind == "story":
        return "story", t
    return "do", t


def adventure_bundle(adv: dict) -> dict:
    """A NEXUS adventure export (format nexus-adventure) built from an AI Dungeon adventure."""
    msgs = []
    parent = None
    seq = 0
    for a in adv.get("actions") or []:
        if not isinstance(a, dict) or a.get("undoneAt") or a.get("deletedAt"):
            continue
        text = _s(a.get("text"))
        if not text.strip():
            continue
        kind = _s(a.get("type")).lower() or "continue"
        if kind == "see":
            continue  # image requests carry no story text
        mid = str(uuid.uuid4())
        if kind in ("start", "continue") or (not msgs and kind == "story"):
            role, action, content = "ai", ("opening" if not msgs else "continue"), clean_narration(text, first=not msgs)
        else:
            role = "user"
            action, content = _player_turn(kind, text)
            if kind == "do":
                action, content = normalize_player_turn(action, content)
        if not content.strip():
            continue
        msgs.append({"id": mid, "parent_id": parent, "role": role, "action_type": action, "content": content,
                     "seq": seq, "created_at": _date(a.get("createdAt"))})
        parent, seq = mid, seq + 1
    fields = _text_fields(adv)
    return {
        "format": "nexus-adventure", "format_version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "adventure": {
            "title": (_s(adv.get("title")).strip() or "AI Dungeon adventure")[:300], "mode": "adventure",
            "description": _s(adv.get("description")).strip(), "plot_essentials": fields["plot_essentials"],
            "authors_note": fields["authors_note"], "system_prompt": fields["instructions"],
            "head_id": parent, "created_at": _date(adv.get("createdAt")),
        },
        "messages": msgs,
        "world_entries": story_card_entries(adv.get("storyCards")),
        "characters": story_card_characters(adv.get("storyCards")),
    }


def scenario_fields(sc: dict) -> dict:
    """Fields for a NEXUS Scenario built from an AI Dungeon scenario."""
    desc = _s(sc.get("description")).strip()
    fields = _text_fields(sc)
    tags = sc.get("tags")
    tags = ", ".join(t.strip() for t in tags if isinstance(t, str) and t.strip()) if isinstance(tags, list) else _s(tags)
    return {
        "title": (_s(sc.get("title")).strip() or "AI Dungeon scenario")[:300],
        "description": desc[:600], "mode": "adventure",
        "tags": tags[:1000], "opening": _fill_placeholders(fields["opening"]),
        "plot_essentials": _fill_placeholders(fields["plot_essentials"]),
        "authors_note": fields["authors_note"], "system_prompt": fields["instructions"],
        "characters": story_card_characters(sc.get("storyCards")), "world_entries": story_card_entries(sc.get("storyCards")),
    }
