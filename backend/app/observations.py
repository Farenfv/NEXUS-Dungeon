"""Passage-local evidence: Ask observations and explicit Remember priorities."""
from dataclasses import dataclass
import hashlib
import json
import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_serializer

if TYPE_CHECKING:
    from .models import Message

MAX_PER_PASSAGE = 16
MAX_REMEMBER_TEXT = 500
ORIGIN_PATTERN = r"^[a-f0-9]{64}$"


class RememberOrigin(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    source: str = Field(pattern=ORIGIN_PATTERN)
    kind: Literal['passage', 'observation']
    selected: bool = False


class Observation(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    detail: str = Field(min_length=1, max_length=500)
    origin: str = Field(pattern=ORIGIN_PATTERN)
    # Optional for existing v8 observations and archives.
    subject: str | None = Field(default=None, max_length=100)
    trait: str | None = Field(default=None, max_length=60)
    scope: Literal['lasting', 'scene'] | None = None
    # Same passage JSON carrier and archive validation; never an Ask fact.
    remember: RememberOrigin | None = None

    @model_serializer(mode='wrap')
    def omit_absent_remember(self, handler):
        data = handler(self)
        if self.remember is None:
            data.pop('remember', None)
        return data


class ProposedObservation(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    subject: str = Field(min_length=1, max_length=100)
    trait: str = Field(min_length=1, max_length=60)
    scope: Literal['lasting', 'scene']
    detail: str = Field(min_length=1, max_length=500)

    @field_validator('subject', 'trait', 'detail')
    @classmethod
    def single_line(cls, value: str) -> str:
        if any(ord(c) < 32 for c in value):
            raise ValueError('Observation fields must be single-line text')
        return value


# Negative-only guard for clear retrospective or inaccessible questions. All
# other questions are interpreted in story context by the *answering* call;
# there is no positive phrase whitelist and no extra classification inference.
_READ_ONLY = re.compile(
    r"(?:^\s*(?:why\b|(?:when|where|who|what) did\b)|\b(?:yesterday|last night|\w+ ago|"
    r"do you remember|originally|used to|secret(?:ly)?|hidden motives?|true intentions?|"
    r"(?:their|her|his) motives?|what (?:is|are) \w+ thinking)\b)", re.I)
_CLOSED_VIEW = re.compile(r"\b(?:inside|behind) (?:the |a )?(?:closed|locked)\b", re.I)
_MEDIATED_SENSE = re.compile(r"\b(?:hear|sound|smell|scent|odor|odour)\b", re.I)
_MARKER = re.compile(r"(?m)^[ \t]*(?:NEW_)?OBSERVATION[ \t]*:[ \t]*", re.I)
_EYE_COLOR = re.compile(r'\b(?:eye|eyes|iris|irises)\b', re.I)
_NON_COLOR_EYE = re.compile(r'\b(?:shape|lashes|brows|size|gaze|expression|vision)\b', re.I)
_WARDROBE_QUESTION = re.compile(r"\b(?:wearing|dressed|outfit|clothing|clothes|attire)\b", re.I)
_WARDROBE_TRAIT = re.compile(r'\b(?:clothing|clothes|wear|wardrobe|attire|outfit|uniform|coat|jacket|shirt|blouse|dress|robe|trousers|pants|boots|hat|shoes|scarf|suit)\b', re.I)
_TRANSIENT_TRAITS = (
    ('smell', re.compile(r'\b(?:smell|odor|odour|scent|aroma)\b', re.I)),
    ('taste', re.compile(r'\b(?:taste|flavou?r|aftertaste)\b', re.I)),
    ('ambient sound', re.compile(r'\b(?:ambient sound|noise|humming|creak(?:s|ing)?|echo(?:es)?|footsteps)\b', re.I)),
    ('lighting', re.compile(r'\b(?:lighting|lamplight|sunlight|shadow|shadows|illumination)\b', re.I)),
    ('weather', re.compile(r'\b(?:weather|rainfall|drizzle|wind|fog)\b', re.I)),
    ('posture', re.compile(r'\b(?:posture|pose|stance)\b', re.I)),
)
_SCENE_BREAK = re.compile(r'(?m)^[ \t]*(?:\* *\* *\*|---+)[ \t]*$')


def read_only_question(question: str) -> bool:
    return bool(_READ_ONLY.search(question) or (_CLOSED_VIEW.search(question) and not _MEDIATED_SENSE.search(question)))


def split_answer(raw: str) -> tuple[str, ProposedObservation | None]:
    """One final structured trailer or no write. Never return trailer text."""
    marker = _MARKER.search(raw)
    if marker is None:
        return raw.strip(), None
    answer, payload = raw[:marker.start()].strip(), raw[marker.end():].strip()
    if not answer or len(payload) > 1000 or '\n' in payload:
        return answer, None
    try:
        return answer, ProposedObservation.model_validate_json(payload)
    except ValidationError:
        return answer, None


def _normalize_trait(trait: str) -> str:
    # Models sometimes return the value ("pale grey eyes") as the key. Keep
    # the observed form in detail, but don't let a different color bypass dedupe.
    if _EYE_COLOR.search(trait) and not _NON_COLOR_EYE.search(trait):
        return 'eye color'
    if _WARDROBE_TRAIT.search(trait):
        return 'clothing'
    for prop, pattern in _TRANSIENT_TRAITS:
        if pattern.search(trait):
            return prop
    return trait


def normalize_observation(question: str, proposal: ProposedObservation) -> ProposedObservation | None:
    trait = _normalize_trait(proposal.trait)
    if _WARDROBE_QUESTION.search(question) and trait != 'clothing':
        return None  # don't turn incidental hair/appearance prose into wardrobe memory
    scene = trait == 'clothing' or any(trait == prop for prop, _ in _TRANSIENT_TRAITS)
    return proposal.model_copy(update={'trait': trait, 'scope': 'scene' if scene else proposal.scope})


def observation_key(row: dict) -> tuple[str, str] | None:
    def normalized(value: str) -> str:
        return ' '.join(re.findall(r'\w+', value.casefold()))
    if row.get('subject') and row.get('trait'):
        return normalized(row['subject']), normalized(_normalize_trait(row['trait']))
    return None


def branch_origins(path):
    """Hash the original text, not IDs, so a fork or export can remap IDs.

    A passage edit changes downstream hashes; discarded observations cannot
    leak back in through undo, replay, or a different branch.
    """
    digest = hashlib.sha256()
    for message in path:
        digest.update(json.dumps([message.role, message.action_type, message.content],
                                 ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        yield message, digest.hexdigest()


def valid_observations(path):
    if not any(getattr(m, 'observations', None) for m in path):
        return
    for index, (message, origin) in enumerate(branch_origins(path)):
        for row in message.observations or []:
            if row.get('origin') == origin and not row.get('remember'):
                yield index, row


@dataclass(frozen=True)
class Remembered:
    mark: RememberOrigin
    anchor: 'Message'
    passage: 'Message'
    index: int
    text: str
    observation: dict | None

    def as_dict(self):
        return dict(id=self.mark.id, anchor_id=self.anchor.id, passage_id=self.passage.id,
                    kind=self.mark.kind, text=self.text[:MAX_REMEMBER_TEXT], selected=self.mark.selected)


def valid_remembered(path):
    """Resolve branch-relative source fingerprints, never an archived row's text alone."""
    if not any(row.get('remember') for m in path for row in (m.observations or [])):
        return
    sources = {}
    for index, (anchor, origin) in enumerate(branch_origins(path)):
        sources[origin] = (index, anchor)
        for row in anchor.observations or []:
            if not row.get('remember') or row.get('origin') != origin:
                continue
            try:
                mark = RememberOrigin.model_validate(row['remember'])
            except ValidationError:
                continue
            if mark.source not in sources:
                continue
            source_index, passage = sources[mark.source]
            detail = row.get('detail', '')
            observed = None
            if mark.kind == 'observation':
                observed = next((fact for fact in (passage.observations or []) if not fact.get('remember')
                                 and fact.get('origin') == mark.source and fact.get('detail') == detail), None)
                if observed is None:
                    continue
            elif not mark.selected:
                detail = passage.content
            elif detail not in passage.content:
                continue
            if detail.strip():
                yield Remembered(mark, anchor, passage, source_index, detail, observed)


def scene_observation_start(path) -> int:
    """Bound temporary details by freshness and explicit scene cuts, not guessed location."""
    start = max(0, len(path) - 8)
    return next((i for i in range(len(path) - 1, start - 1, -1)
                 if path[i].role == 'ai' or path[i].action_type == 'story'
                 if _SCENE_BREAK.search(path[i].content)), start)


def observation_reference(path, query: str, *, prioritized=(), scene_start: int | None = None) -> str:
    terms = set(re.findall(r"\b\w{3,}\b", query.casefold())) - {
        "the", "and", "what", "does", "you", "how", "that", "look", "like", "with", "this", "which", "color", "colour",
    }

    # Keep newest scene observations; retrieve distant ones only by relevance.
    priority = set(prioritized)
    if scene_start is None:
        scene_start = scene_observation_start(path)
    picked = [(i, row) for i, row in valid_observations(path) if i >= scene_start or (
        row.get('scope') != 'scene' and ((i, row['detail']) in priority or terms.intersection(re.findall(r"\b\w{3,}\b",
            (row.get('subject') or row['question'] + ' ' + row['detail']).casefold()))))]
    picked = ([(i, row) for i, row in picked if (i, row['detail']) in priority]
              + [(i, row) for i, row in picked if (i, row['detail']) not in priority][-6:])[:6]
    if not picked:
        return ""
    return ("## Observed through Ask (branch-local, not player-confirmed canon)\n"
            "Use for the same object or scene. Player corrections and explicit story changes override these details.\n"
            + "\n".join("- " + ("Player-remembered observation: " if (i, row['detail']) in priority else "")
                        + row['detail'] + (" (at that moment, not a permanent trait)" if row.get('scope') == 'scene' else '')
                        for i, row in picked))
