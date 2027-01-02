"""Resolve a branch's physical cast without waiting for historical summaries."""

import re


def _key(name):
    return " ".join(str(name).casefold().split())


def roster(characters):
    """Full names take precedence. A shared first name or trigger is ambiguous."""
    exact, short = {}, {}
    for c in characters:
        if not c.name.strip():
            continue
        name = c.name.strip()
        exact.setdefault(_key(name), []).append(c)
        extra = c.card_extra if isinstance(c.card_extra, dict) else {}
        extensions = extra.get("extensions")
        meta = extensions.get("nexus") if isinstance(extensions, dict) else None
        aliases = [name.split()[0]]
        if isinstance(meta, dict):
            for field in ("aliases", "triggers"):
                if isinstance(meta.get(field), list):
                    aliases.extend(meta[field])
        for alias in aliases:
            if isinstance(alias, str) and 1 < len(alias.strip()) <= 80:
                short.setdefault(_key(alias), set()).add(c)
    return {k: next(iter(group)).name.strip() for k, group in (short | exact).items()
            if len(group) == 1 and not next(iter(group)).is_player}


_SPEECH = re.compile(r'"[^"]*(?:"|$)|“[^”]*(?:”|$)|‘[^’]*(?:’|$)')
_BREAK = re.compile(r"(?:^|[.!?;\n]\s*|,\s+(?:and |but )?)(?:then |now )?", re.I)
_MOVE = re.compile(r"you (?:enter|entered|walk(?:ed)? into|step(?:ped)? into|leave|left|return(?:ed)? to) "
                   r"(?:the |a |your )?(?:\w+ ){0,2}(?:room|hall|kitchen|bedroom|office|house|building|chamber)\b"
                   r"|you (?:are|were|stand|stood|find yourself) (?:now |here )?alone\b", re.I)
_EXIT = re.compile(r"(?:(?:has |have )?(?:left|leaves?|exits?|exited)(?=\s*(?:[.!?,;]|$)| (?:the |this |your )?"
                   r"(?:room|building|house|hall|kitchen|bedroom|office|chamber|scene)\b| for (?:the |home\b))"
                   r"|(?:walks?|walked|steps?|stepped|runs?|ran|slips?|slipped|heads?|headed|storms?|stormed) "
                   r"(?:out(?! of (?:breath|reach|sight))|away)|(?:is|was|are|were) (?:gone|absent)"
                   r"|(?:(?:is|was|are|were) (?:not|no longer)|(?:is|was|are|were)n['’]t) "
                   r"(?:here|with you|in (?:the |this |your )?room))\b", re.I)
_HERE = re.compile(r"(?:enters?|entered|returns?|returned)(?=\s*(?:[.!?,;]|$)| (?:the |this |your )?room\b| to your side\b)"
                   r"|(?:walks?|walked|steps?|stepped|comes?|came|slips?|slipped) (?:back )?in(?=\s*(?:[.!?,;]|$))"
                   r"|(?:walks?|walked|steps?|stepped|comes?|came) (?:back )?into (?:the |this |your )?room\b"
                   r"|(?:joins?|joined|rejoins?|rejoined) you\b"
                   r"|(?:is|was|are|were|stands?|stood|sits?|sat|remains?|remained|kneels?|knelt) (?:still )?"
                   r"(?:here|beside you|next to you|with you|at your side|in (?:the |this |your )?room|in front of you)\b", re.I)


def reconcile(state, characters, source=(), *, extracted=False):
    """Only explicit movement or co-location changes presence between extractions.

    Ignore attempted actions, addressed speech, mere mentions and remote voices.
    An unrecorded change of room invalidates the previous roster.
    """
    names = roster(characters)
    def full(name):
        return names.get(_key(name), name)

    out = dict(state)
    for key in ("positions", "whereabouts", "npcs", "relationships", "goals", "character_memories"):
        if out.get(key):
            out[key] = {full(k): v for k, v in out[key].items()}
    present = dict.fromkeys(full(n) for n in state.get("present") or []
                            if not extracted or _key(n) not in {"you", "player", "protagonist"})
    away = dict(out.get("whereabouts") or {})
    positions = dict(out.get("positions") or {})
    changed = False
    for m in source[-12:]:
        if m.role != "ai" and m.action_type != "story":
            continue
        prose = _SPEECH.sub(" ", m.content[-12000:])
        for clause in _BREAK.split(prose):
            clause = clause.strip()
            if not clause or re.match(r"(if|when|as|perhaps|maybe|unless|before|after)\b", clause, re.I):
                continue
            if _MOVE.match(clause) and (not extracted or "alone" in clause.casefold()):
                present.clear()
                positions.clear()
                changed = True
                continue
            words = clause.split(None, 16)
            for i in reversed(range(1, len(words))):
                subject = _key(" ".join(words[:i]))
                group = [names.get(n) for n in subject.split(" and ")]
                if not all(group):
                    continue
                action = " ".join(words[i:])
                if _EXIT.match(action):
                    for name in group:
                        present.pop(name, None)
                        positions.pop(name, None)
                        away.setdefault(name, "Away from the scene")
                    changed = True
                elif _HERE.match(action):
                    for name in group:
                        present[name] = None
                        away.pop(name, None)
                    changed = True
                break
    if changed or "present" in state:
        out["present"] = list(present)
        out["positions"] = {n: v for n, v in positions.items() if n in present or _key(n) == "you"}
        out["whereabouts"] = {n: v for n, v in away.items() if n not in present}
    return out, changed
