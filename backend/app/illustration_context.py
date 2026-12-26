"""Read-only visual references, deliberately independent of narrative memory.

No summarisation, recall calls, or history writes. The normal path reads only
the newest 12 bodies. Only a selected branch carrying Ask observations needs
its earlier prose to validate prefix hashes and check for later visual changes.
"""
import re
from dataclasses import dataclass, field
from types import SimpleNamespace

from sqlalchemy import func, select

from .models import Character, Message, StateSnapshot, WorldEntry
from .observations import observation_key, valid_observations


@dataclass
class VisualSource:
    adventure_id: str
    head_id: str | None
    ancestry: list[str]
    recent: list[dict]
    characters: list[dict]
    world: list[dict]
    state: dict
    setting: str = ""
    focus_id: str | None = None
    state_message_id: str | None = None
    observations: list[dict] = field(default_factory=list)

    @property
    def passage(self) -> dict:
        return self.recent[-1] if self.recent else {}

    @property
    def state_is_exact(self) -> bool:
        return self.state_message_id is not None and self.state_message_id == self.head_id


async def load_source(session, adv, head_id=None, focus_id=None, *, include_observations=True) -> VisualSource:
    head = head_id or adv.head_id
    ancestry, recent, state, state_message_id, branch = [], [], {}, None, None
    if head:
        first = await session.get(Message, head)
        if first is None or first.adventure_id != adv.id:
            raise ValueError("Illustration message is not in this adventure")
        # UNION (not UNION ALL) terminates even a corrupt cyclic ancestry.
        # No historical message bodies enter this recursive query.
        branch = select(Message.id, Message.parent_id).where(
            Message.id == head, Message.adventure_id == adv.id
        ).cte("visual_branch", recursive=True)
        branch = branch.union(select(Message.id, Message.parent_id).join(
            branch, Message.id == branch.c.parent_id
        ).where(Message.adventure_id == adv.id))
        parents = dict((await session.execute(select(branch.c.id, branch.c.parent_id))).all())
        order, cursor = {}, head
        while cursor and cursor not in order and cursor in parents:
            order[cursor] = len(order)
            cursor = parents[cursor]
        ancestry = list(order)
        recent_ids = ancestry[:12]
        by_id = {m.id: m for m in (await session.execute(select(Message).where(
            Message.adventure_id == adv.id, Message.id.in_(recent_ids)
        ))).scalars()}
        recent = [{"id": by_id[i].id, "parent_id": by_id[i].parent_id,
                   "role": by_id[i].role, "action_type": by_id[i].action_type, "content": by_id[i].content or ""}
                  for i in reversed(recent_ids) if i in by_id]
        snapshots = (await session.execute(select(StateSnapshot.id, StateSnapshot.message_id).join(
            branch, StateSnapshot.message_id == branch.c.id
        ).where(StateSnapshot.adventure_id == adv.id).order_by(
            StateSnapshot.created_at.desc(), StateSnapshot.id.desc()
        ))).all()
        if snapshots:
            winner = min(snapshots, key=lambda x: order[x.message_id])
            snap = await session.get(StateSnapshot, winner.id)
            state = dict(snap.state or {})
            state_message_id = snap.message_id
    on_branch = set(ancestry)
    chars = [c for c in (await session.execute(select(Character).where(Character.adventure_id == adv.id).order_by(Character.id))).scalars()
             if not c.auto_created or not c.seen_in or on_branch.intersection(c.seen_in)]
    world = (await session.execute(select(WorldEntry).where(WorldEntry.adventure_id == adv.id).order_by(WorldEntry.id))).scalars()
    source = VisualSource(
        adv.id, head, ancestry, recent,
        [{"id": c.id, "name": c.name, "description": c.description, "appearance": c.appearance or "",
          "is_player": c.is_player, "portrait_id": c.portrait_id, "names": character_names(c)} for c in chars],
        [{"id": e.id, "name": e.name, "kind": e.kind, "content": e.content, "keywords": e.keywords} for e in world],
        state, adv.description or "", focus_id, state_message_id,
    )
    if branch is not None and include_observations:
        # Check metadata first so sight of a story with no Ask rows stays cheap.
        has_observations = await session.scalar(select(Message.id).join(
            branch, Message.id == branch.c.id
        ).where(func.json_array_length(Message.observations) > 0).limit(1))
        if has_observations:
            rows = (await session.execute(select(Message.id, Message.role, Message.action_type,
                Message.content, Message.observations, Message.canon).join(branch, Message.id == branch.c.id))).all()
            by_path_id = {row.id: row for row in rows}
            path = [SimpleNamespace(**by_path_id[i]._mapping) for i in reversed(ancestry)]
            source.observations = _visual_observations(source, path)
    return source


def mentioned(name: str, text: str) -> bool:
    return bool(name.strip() and re.search(r"(?<!\w)" + re.escape(name.strip()) + r"(?!\w)", text, re.I))


def _names(name: str) -> list[str]:
    words = name.strip().split()
    return [name.strip()] + ([words[0]] if len(words) > 1 and len(words[0]) >= 3 else [])


def character_names(ch: Character) -> list[str]:
    extra = ch.card_extra if isinstance(ch.card_extra, dict) else {}
    ext = extra.get("extensions")
    nexus = ext.get("nexus") if isinstance(ext, dict) else None
    aliases = nexus.get("aliases") if isinstance(nexus, dict) else None
    return _names(ch.name) + ([alias.strip() for alias in aliases if isinstance(alias, str) and alias.strip()]
                               if isinstance(aliases, list) else [])


_QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”|(?<!\w)‘[^’\n]*’')
_TRANSITION = re.compile(r"\b(?:the next (?:morning|day|evening)|(?:hours|days|weeks) later|meanwhile|elsewhere|"
                         r"(?:steps?|walks?|heads?|moves?|runs?|travels?) into|(?:enters?|entered|arrives? at|arrived at))\b", re.I)
_ABSENT = re.compile(r"\s+(?:(?:is|was|stays?|remains?)\s+(?:still\s+)?(?:back\b|away\b|elsewhere\b|absent\b|"
                     r"not (?:here|there|present)\b)|(?:has\s+)?(?:left|leaves|departed|departs|walked away|walks away)\b)", re.I)
_INDIRECT = re.compile(r"\b(?:(?:thinks?|thought|dreams?|dreamed|speaks?|spoke|talks?|talked) (?:of|about)|"
                       r"(?:mentions?|mentioned|remembers?|remembered|imagines?|imagined|recalls?|recalled)|"
                       r"(?:look(?:s|ed|ing)?|wait(?:s|ed|ing)?|search(?:es|ed|ing)?) for|"
                       r"(?:letter|message|note|portrait|painting|photo|voice|story|news|memory) (?:of|about|from))\s+(?:the\s+)?$", re.I)
_UNCERTAIN = re.compile(r"\b(?:if|maybe|perhaps|would|could|might|will|should|wish(?:es|ed)?|"
                        r"(?:said|heard|believed|hoped|told|read|wrote|remembered|imagined) that)\b", re.I)
_VISIBLE_AFTER = re.compile(r"^\s+(?:(?:still|now|slowly|quietly|already)\s+)*(?:(?:is|was|are|were)\s+"
                            r"(?:here|beside|next to|near|sitting|standing|lying|kneeling|wearing|on the bed|in bed)|"
                            r"(?:sat|sits?|stood|stands?|ran|runs?|walks?|walked|steps?|stepped|"
                            r"enters?|entered|arrives?|arrived|kneels?|knelt|leans?|leaned|lies|lay|rests?|rested|"
                            r"sleeps?|slept|wakes?|woke|laughs?|laughed|smiles?|smiled|frowns?|frowned|"
                            r"looks?|looked|glances?|glanced|waits?|waited|holds?|held|grabs?|grabbed|"
                            r"reaches?|reached|raises?|raised|lowers?|lowered|waves?|waved|turns?|turned|"
                            r"speaks?|spoke|says?|said|asks?|asked|answers?|answered|whispers?|whispered|"
                            r"laughs?|fights?|fought|draws?|drew|wears?|wore|opens?|opened|closes?|closed|"
                            r"lifts?|lifted|pulls?|pulled|puts?|placed|takes?|took|shakes?|shook|nods?|nodded|"
                            r"crosses?|crossed|meets?|met|joins?|joined|runs?|ran|crouches?|crouched))\b", re.I)
_VISIBLE_BEFORE = re.compile(r"\b(?:beside|alongside|next to|face to face with|hand in hand with|"
                             r"(?:meet|meets|met|hug|hugs|hugged|shake hands with|shakes hands with))\s+$", re.I)
_WARDROBE = re.compile(r"\b(?:cloth(?:es|ing)|outfit|cloak|coat|jacket|scarf|robe|armou?r|uniform|dress|shirt|"
                       r"nightshirt|pajamas|trousers|boots?|gloves?|hat|mask|helmet|disguise)\b", re.I)
_LOOK_CHANGE = re.compile(r"\b(?:chang\w* into|pull\w* on|put\w* on|puts? on|tak\w* off|took off|"
                         r"remov\w*|shed\w*|unfasten\w*|disrob\w*|undress\w*|change(?:s|d)? (?:clothes|outfit)|"
                         r"shav\w*|dy(?:es?|ed|eing)|dyes?|new haircut|disguis\w*|transform\w*|unmask\w*|"
                         r"no longer wear\w*)\b", re.I)
_IDENTITY = re.compile(r"\b(?:hair|braid|eyes|scar\w*|tattoo\w*|freckl\w*|skin|face|beard)\b", re.I)
_VISUAL_FACT = re.compile(r"\b(?:windows?|stone|wooden|glowing|lantern|sunlight|moonlight|quilt|bed|blanket)\b", re.I)
_CONTINUATION = re.compile(r"\b(?:still|remains? |continues? |sits? up|wakes? up|woke up|same room|"
                           r"(?:he|she|they)\s+(?:sits?|stands?|leans?|turns?|looks?|reaches?|pulls?|lies|lay|wakes?))\b", re.I)


def _narration(msg: dict) -> bool:
    return msg.get("role") != "user" or msg.get("action_type") in ("story", "opening")


def _name_patterns(characters: list[dict]) -> dict[str, tuple[re.Pattern[str], set[str]]]:
    owners: dict[str, set[str]] = {}
    for ch in characters:
        for name in ch.get("names", _names(ch["name"])):
            if name:
                owners.setdefault(name.casefold(), set()).add(ch["id"])
    # Match longest names first across the cast: 'Mara Holt' must not
    # accidentally trigger the shorter 'Mara' alias of a different person.
    tokens = sorted((re.escape(n) for n in owners), key=lambda n: (-len(n), n))
    if not tokens:
        return {}
    vocab = re.compile(r"(?<!\w)(?:" + "|".join(tokens) + r")(?!\w)", re.I)
    return {ch["id"]: (vocab, {n for n, ids in owners.items() if ids == {ch["id"]}}) for ch in characters}


def _evidence(text, pattern):
    """(visible offset, off-screen/indirect mention, explicit visual change).

    Deliberately conservative English rules. Unknown phrasing remains in the
    prose for the prompt writer; it doesn't get automatic image conditioning.
    """
    vocab, names = pattern
    visible, indirect, change, departed = None, False, False, False
    text = _QUOTED.sub(lambda m: " " * len(m[0]), text)
    start = 0
    for clause in re.split(r"[.!?;\n]", text):
        for hit in vocab.finditer(clause):
            if hit[0].casefold() not in names:
                continue
            before, after = clause[:hit.start()], clause[hit.end():]
            if _INDIRECT.search(before) or _UNCERTAIN.search(before):
                indirect = True
                continue
            if _ABSENT.match(after):
                visible, indirect, departed = None, True, True
                continue
            after_group = re.sub(r"^\s+(?:and|&)\s+", "", after, count=1, flags=re.I)
            group = vocab.match(after_group) if after_group != after else None
            action = after_group[group.end():] if group else after
            if _VISIBLE_AFTER.match(action) or _VISIBLE_BEFORE.search(before):
                if visible is None:
                    visible = start + hit.start()
                departed = False
                change |= _changes_look(action)
        start += len(clause) + 1
    # Quoted names and object/possessive mentions cannot be rescued by an
    # optimistic tracker list. A separately visible action can establish them.
    named = any(hit[0].casefold() in names for hit in vocab.finditer(text))
    return visible, departed or (visible is None and (named or indirect)), change


def _changes_look(text: str) -> bool:
    return bool(_LOOK_CHANGE.search(text) and (_WARDROBE.search(text) or _IDENTITY.search(text)
                                               or re.search(r"\b(?:undress\w*|disrob\w*|transform\w*|unmask\w*)\b", text, re.I)))


@dataclass
class SceneCast:
    visible: list[dict]
    reference_ids: list[str]  # character IDs, ordered by visible passage evidence
    changed_ids: set[str]


def scene_cast(source: VisualSource, direction: str = "") -> SceneCast:
    if source.focus_id:
        return SceneCast([c for c in source.characters if c["id"] == source.focus_id], [], set())
    text = source.passage.get("content", "")
    patterns = _name_patterns(source.characters)
    earlier = _previous_scene(source)
    previous = earlier[-1]["content"] if earlier and _narration(earlier[-1]) else ""
    continuity = _CONTINUATION.search(text) and not _TRANSITION.search(text)
    present = _strings(source.state.get("present")) if source.state_is_exact else []
    visible, references, changed_ids = [], [], set()
    for ch in source.characters:
        cid = ch["id"]
        if cid not in patterns:
            continue
        pattern = patterns[cid]
        offset, indirect, changed = _evidence(text, pattern)
        # Quoted dialogue names are never evidence of who is speaking.
        mentioned_here = any(m[0].casefold() in pattern[1] for m in pattern[0].finditer(text))
        cast_anchor = any(p.strip().casefold() in pattern[1] for p in present)
        prior_offset = _evidence(previous, pattern)[0] if continuity else None
        player_anchor = ch.get("is_player") and re.search(r"\byou\b", _QUOTED.sub("", text), re.I)
        if not _narration(source.passage):
            offset, changed, indirect = None, False, mentioned_here
        if offset is not None:
            visible.append((offset, ch))
            if changed or (_changes_look(direction) and (mentioned_here or len(source.characters) == 1)):
                changed_ids.add(cid)
            else:
                references.append((offset, cid))
        elif not indirect and not mentioned_here and (player_anchor or (continuity and (cast_anchor or prior_offset is not None))):
            visible.append((len(text), ch))  # text-only: not enough to attach a portrait
    # A pronoun-led outfit change remains authoritative even without a named
    # subject. Be conservative about conditioning that beat.
    if _changes_look(text) and not changed_ids:
        changed_ids.update(ch["id"] for _, ch in visible)
    return SceneCast([ch for _, ch in sorted(visible, key=lambda row: (row[0], row[1]["id"]))],
                     [cid for _, cid in sorted(references) if cid not in changed_ids], changed_ids)


def _strings(value) -> list[str]:
    return [item for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def _previous_scene(source: VisualSource) -> list[dict]:
    if _TRANSITION.search(source.passage.get("content", "")):
        return []
    previous = []
    for msg in reversed(source.recent[:-1][-3:]):
        if msg["content"].strip():
            previous.append(msg)
        if _TRANSITION.search(msg["content"]):
            break
    return list(reversed(previous))


_DIRECTIVE = re.compile(r"\b(?:ignore (?:all|previous)|system prompt|author.?s note|narrat(?:or|ion)|roleplay|output only|write (?:the|a|in|one)|you (?:must|should|are)|always (?:say|write|respond)|never (?:say|write|respond))\b", re.I)


def descriptive(text: str, cap: int) -> str:
    # This is a conservative field filter, not a prompt-injection security
    # boundary or semantic classifier. The final task also labels data as data.
    sentences = re.split(r"(?<=[.!?])\s+|\n+", str(text or ""))
    return " ".join(s.strip() for s in sentences if not _DIRECTIVE.search(s))[:cap]


_OBS_TRAITS = tuple(re.compile(r"\b(?:" + facet + r")\b", re.I) for facet in (
    r"eyes?|irises?|iris", r"hair|braid\w*|haircut|bald|beard\w*|moustach\w*", r"freckl\w*",
    r"scar\w*", r"tattoo\w*", r"skin|complexion", r"face|jaw\w*|cheek\w*|nose", r"height|build|stature",
    r"materials?|wood\w*|brass|copper|pewter|silver|iron|glass|leather|metal\w*|ceramic\w*|stone",
    r"colou?r\w*|white|black|red|blue|yellow|green|violet|pink|brown|gr[ae]y|orange|purple|teal|amber",
    r"shape|round\w*|rectang\w*|triang\w*|square", r"frost\w*|icing", r"pattern\w*|strip\w*|plaid|checked",
    r"texture|smooth\w*|rough\w*|silky|grain\w*", r"size|large|small|tiny|oversiz\w*",
    r"pose|posture|position|sit\w*|sat|stand\w*|stood|kneel\w*|knelt|lying|lean\w*|crouch\w*",
    r"clothing|outfit|wardrobe|fabric|wear\w*|wore|robe|cloak|coat|shirt|trousers|boots?",
    r"lighting|light level|daylight|moonlight|sunlight|dim|bright|lit|dark", r"expression|smil\w*|frown\w*",
))
_OBS_TRANSIENT = re.compile(r"\b(?:pose|posture|position|expression|lighting|light level|time of day|weather|"
                            r"mood|outfit|clothing|wardrobe|wearing|room|location|meal|frosting|icing)\b", re.I)
_PROP_ABSENT = re.compile(r"\b(?:miss(?:ing|es)|without|imagines?|remembers?|forgot|lost|absent|gone|"
                          r"talks? about|mentioned|mentions?|story about|picture of|photo of|letter about|"
                          r"no longer|no sign of|not here|not there)\b", re.I)


def _legacy_subject(detail):
    # v8 rows have no structured scope. Recover only a simple named subject
    # from a standalone declarative detail, and never carry it across beats.
    match = re.match(r"(?:the\s+|an?\s+)?([\w -]{1,100}?)\s+(?:has|is|are|stands|wears|shows)\b", detail, re.I)
    return match[1].strip() if match else ""


def _prop_clauses(subject, text):
    return [clause for clause in re.split(r"[.!?;\n]", _QUOTED.sub("", text)) if mentioned(subject, clause)]


def _prop_visible(subject, text):
    for clause in _prop_clauses(subject, text):
        before = re.split(r"(?<!\w)" + re.escape(subject) + r"(?!\w)", clause, maxsplit=1, flags=re.I)[0]
        if not (_PROP_ABSENT.search(clause) or _UNCERTAIN.search(clause) or _INDIRECT.search(before)):
            return True
    return False


def _visual_observations(source, path):
    """Select lower-priority observations; never add cast or establish a prop."""
    target = source.passage.get("content", "")
    if not _narration(source.passage):
        return []
    cast = scene_cast(source)
    names = _name_patterns(source.characters)
    corrections = [str(row.get("text") or "") for message in path for row in (message.canon or [])
                   if isinstance(row, dict)]
    accepted, seen_keys, seen_details = [], set(), set()
    for index, row in reversed(list(valid_observations(path))[-48:]):
        detail = str(row.get("detail") or "").strip()
        key = observation_key(row)
        if not detail or detail != descriptive(detail, 500) or (key and key in seen_keys):
            continue
        if key:
            seen_keys.add(key)
        scope = row.get("scope")
        same_beat = index == len(path) - 1
        if not same_beat and scope != "lasting":
            continue
        subject = str(row.get("subject") or _legacy_subject(detail)).strip()
        trait = str(row.get("trait") or "")
        if not subject or not mentioned(subject, detail):
            continue
        if not same_beat and (_OBS_TRANSIENT.search(trait) or _WARDROBE.search(subject + " " + trait + " " + detail)):
            continue
        owners = [c for c in source.characters if any(subject.casefold() == n.casefold()
                  for n in c.get("names", _names(c["name"])))]
        if len(owners) > 1:
            continue
        owner = owners[0] if owners else None
        # Never let an otherwise valid observation smuggle names of other
        # characters into the visual prompt or portrait.
        if any(mentioned(alias, detail) for c in source.characters if c is not owner
               for alias in c.get("names", _names(c["name"]))):
            continue
        if owner:
            cid = owner["id"]
            owner_names = names.get(cid, (None, set()))[1]
            if owner not in cast.visible or cid in cast.changed_ids or subject.casefold() not in owner_names:
                continue
            if source.focus_id and (scope != "lasting" or _OBS_TRANSIENT.search(trait) or _WARDROBE.search(detail)):
                continue
            matches = lambda text: any(mentioned(n, text) for n in owner_names)
            catalog = [owner.get("appearance", ""), owner.get("description", "")]
        else:
            cid = None
            if source.focus_id or not _prop_visible(subject, target):
                continue
            matches = lambda text: mentioned(subject, text)
            catalog = [entry["content"] for entry in source.world if matches(entry["name"])]
        # Different vocabularies can describe the same facet (iris/eyes,
        # wood/material). Prefer withholding over resurrecting a stale value.
        comparable = [facet for facet in _OBS_TRAITS if facet.search(trait or detail)]
        if not comparable:
            continue
        def declares(text):
            return (trait and mentioned(trait, text)) or any(f.search(text) for f in comparable)
        # Any branch-local correction naming this subject or an overlapping
        # visual trait can supersede it; never read canon appended at a later head.
        if any(matches(correction) or declares(correction) for correction in corrections):
            continue
        if any(declares(text) for text in catalog):
            continue
        # Recent and intervening explicit descriptions override Ask. Do not
        # treat spoken claims or attempted actions as a visual update.
        later = [m.content for m in path[index:] if _narration(vars(m))]
        if owner:
            prose = [clause for text in later for clause in re.split(r"[.!?;\n]", _QUOTED.sub("", text))
                     if matches(clause) or re.search(r"\b(?:her|his|their|its)\b", clause, re.I)]
            if not same_beat and any(_changes_look(clause) for clause in prose):
                continue
        else:
            prose = [clause for text in later for clause in _prop_clauses(subject, text)]
        if any(declares(clause) for clause in prose):
            continue
        if detail.casefold() not in seen_details:
            seen_details.add(detail.casefold())
            accepted.append({"character_id": cid, "detail": detail})
            if len(accepted) == 4:
                break
    return accepted


def _excerpt(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    if cap <= 4:
        return text[-cap:] if cap > 0 else ""
    front = cap // 4
    return text[:front] + " … " + text[-max(0, cap - front - 3):]


def build_visual_context(source: VisualSource, char_budget: int, cast: SceneCast | None = None) -> str:
    if char_budget <= 0:
        return ""
    # Independently capped sections prevent a long narration/card from
    # evicting every visual anchor. Headers count against the same budget.
    sections = []
    def add(label, text, share):
        cap = int(char_budget * share)
        prefix = label + ":\n"
        if text and cap > len(prefix) + 1:
            sections.append(prefix + text[:cap - len(prefix) - 1])

    cast = cast if cast is not None else scene_cast(source)
    chars = cast.visible
    eligible_ids = {c["id"] for c in chars} - cast.changed_ids
    observed = "\n".join(row["detail"] for row in source.observations
                         if (row["character_id"] in eligible_ids or row["character_id"] is None and not source.focus_id))
    observed_label = "Ask details (only if compatible with passage and player canon)"

    def look(c):
        # Established appearance first (face, hair, build, clothing), then the card description.
        # The appearance field is what the player edits to correct a look: it wins on conflict.
        appearance = descriptive(c.get("appearance", ""), 600)
        rest = descriptive(c["description"], 700)
        if appearance and rest:
            return (f"CURRENT APPEARANCE (authoritative): {appearance} | Background (older notes; where they "
                    f"conflict with the current appearance, ignore them): {rest}")[:1100]
        return (appearance or rest)[:1000]

    if source.focus_id:
        add("Portrait subject only", "\n".join(f"{c['name'][:100]}: {look(c)}" for c in chars), .60)
        target = source.passage.get("content", "")
        pattern = _name_patterns(source.characters).get(source.focus_id)
        if pattern and _narration(source.passage) and _evidence(target, pattern)[0] is not None and not _changes_look(target):
            add("Selected passage (expression only; not portrait outfit, setting or cast)", _excerpt(target, 450), .30)
        add(observed_label, observed, .10)
        return "\n".join(sections)

    passage = source.passage
    target = passage.get("content", "")
    label = "Selected passage"
    if not _narration(passage):
        label += " (player dialogue)" if passage.get("action_type") == "say" else " (player attempt, not an outcome)"
    add(label, _excerpt(target, max(1, int(char_budget * .41) - len(label) - 3)), .41)
    earlier = _previous_scene(source)
    previous = "\n".join(("Narrated: " if _narration(msg) else "Player input, not an outcome: ") + _excerpt(msg["content"], 650)
                         for msg in earlier)
    continuity_share = .12 if observed else .17
    add("Earlier nearby beats (continuity only)", _excerpt(previous, max(1, int(char_budget * continuity_share) - 43)), continuity_share)
    cards = "\n".join(f"{c['name'][:100]}: {look(c)}" for c in chars[:8])
    add("Visible character baselines (passage wins for scene-specific changes)", cards, .20)

    state = source.state
    raw_location = state.get("location")
    location = raw_location if isinstance(raw_location, str) else ""
    # An older state can support a continuous beat, not decide the current
    # cast/posture. Drop scene-local fields on a cut, including cuts between
    # the winning snapshot and the selected passage.
    newer = []
    for msg in reversed(source.recent):
        if msg.get("id") == source.state_message_id:
            break
        if _narration(msg):
            newer.append(msg["content"])
    on_cut = any(_TRANSITION.search(text) for text in newer)
    near_state = source.state_message_id is not None and any(
        msg.get("id") == source.state_message_id for msg in [*earlier, passage]
    )
    # An exact tracker can still describe the start of a transition instead
    # of its destination. On a cut, only trust an exact anchor named in prose.
    exact_state = source.state_is_exact and (not _TRANSITION.search(target) or mentioned(location, target))
    scene_state = exact_state or (near_state and not on_cut and not _TRANSITION.search(target))
    memory = []
    if scene_state:
        for key in (("location", "time", "scene", "mood") if source.state_is_exact else ("location", "time", "mood")):
            if isinstance(state.get(key), str) and state[key].strip():
                memory.append(f"{key}: {descriptive(state[key], 220)}")
        inventory = _strings(state.get("inventory"))
        if inventory:
            memory.append("inventory (not necessarily in frame): " + "; ".join(descriptive(x, 80) for x in inventory[:5]))
    if exact_state and isinstance(state.get("positions"), dict):
        for name, position in state["positions"].items():
            if isinstance(position, str) and any(name.casefold() in {n.casefold() for n in c.get("names", _names(c["name"]))}
                                                 and c["id"] not in cast.changed_ids for c in chars):
                memory.append(f"tracked pose for {name}: {descriptive(position, 120)}")
    for fact in _strings(state.get("facts")):
        if _DIRECTIVE.search(fact):
            continue
        people = [c for c in chars if any(mentioned(name, fact) for name in c.get("names", _names(c["name"])))]
        if _WARDROBE.search(fact):
            if not scene_state or _WARDROBE.search(target) or any(c["id"] in cast.changed_ids for c in people):
                continue
        if (people and (_IDENTITY.search(fact) or _WARDROBE.search(fact))) or (
            scene_state and mentioned(location, fact) and _VISUAL_FACT.search(fact)
        ):
            memory.append("visible fact: " + descriptive(fact, 180))
    add("Passage snapshot (prose wins)" if source.state_is_exact else "Earlier tracked details (only if still applicable)",
        "\n".join(memory), .10 if observed else .13)

    lore = []
    relevance = _QUOTED.sub("", target) + " " + (location if scene_state else "")
    for entry in source.world:
        keys = [entry["name"], *(entry.get("keywords") or "").split(",")]
        if any(mentioned(k, relevance) for k in keys):
            content = descriptive(entry["content"], 700)
            if content:
                lore.append(f"{entry['name'][:100]}: {content}")
    add("Relevant visual lore", "\n".join(lore[:4]), .07)
    add("General setting (not necessarily in frame)", descriptive(source.setting, 350), .02)
    add(observed_label, observed, .08)
    return "\n".join(sections)[:char_budget]
