from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from .defaults import DEFAULT_NARRATION_TOKENS
from .experiences import Experience, Mode


class _ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class AdventureCreate(BaseModel):
    title: str = "Untitled Adventure"
    mode: Mode = "adventure"
    experience: Experience | None = None
    model_name: str = ""
    system_prompt: str = ""
    description: str = ""
    plot_essentials: str = ""
    authors_note: str = ""
    opening: str = ""  # optional first passage of the story
    max_tokens: int = Field(default=DEFAULT_NARRATION_TOKENS, ge=16, le=4096)


class AdventureUpdate(BaseModel):
    title: str | None = None
    mode: Mode | None = None
    experience: Experience | None = None
    model_name: str | None = None
    system_prompt: str | None = None
    description: str | None = None
    plot_essentials: str | None = None
    authors_note: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=16, le=4096)
    context_tokens: int | None = Field(default=None, ge=2048, le=262144)  # Orion GGUF: context_length 262144
    track_state: bool | None = None
    auto_summarize: bool | None = None
    content_rating: Literal["standard", "mature", "explicit"] | None = None
    image_style: str | None = None
    auto_illustrate_every: int | None = Field(default=None, ge=0, le=50)


class AdventureOut(_ORM):
    id: str
    title: str
    mode: str
    experience: Experience | None = None
    recommended_experience: Experience | None = None
    effective_experience: Experience
    model_name: str
    system_prompt: str
    description: str
    plot_essentials: str
    authors_note: str
    temperature: float
    max_tokens: int
    context_tokens: int
    context_managed: bool = False
    track_state: bool
    auto_summarize: bool
    content_rating: str
    image_style: str
    auto_illustrate_every: int
    head_id: str | None
    created_at: datetime
    updated_at: datetime


class MessageOut(_ORM):
    id: str
    adventure_id: str
    parent_id: str | None
    role: str
    action_type: str
    content: str
    seq: int
    created_at: datetime


class StoryNode(MessageOut):
    """A message on the active path, plus where it sits among its siblings."""

    sibling_ids: list[str]
    sibling_index: int


class StoryOut(BaseModel):
    head_id: str | None
    path: list[StoryNode]
    can_redo: bool


class ActionIn(BaseModel):
    action_type: Literal["do", "say", "story", "continue"] = "continue"
    content: str = ""
    model_name: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._:-]+$")
    # Omission keeps legacy behavior; explicit null anchors an empty story.
    expected_head: str | None = Field(default=None, min_length=1, max_length=128)


class TurnOut(_ORM):
    id: str
    turn_id: str
    request_id: str | None
    adventure_id: str
    operation: str
    status: str
    user_message_id: str | None
    message_id: str | None
    partial_text: str
    result: dict | None
    created_at: datetime
    updated_at: datetime


class MessageEdit(BaseModel):
    content: str


class SelectNode(BaseModel):
    message_id: str


class CharacterIn(BaseModel):
    name: str = ""
    description: str = ""
    personality: str = ""
    speech_style: str = ""
    is_player: bool = False
    scenario: str = ""
    first_message: str = ""
    example_dialogue: str = ""
    creator_notes: str = ""
    tags: str = ""
    card_extra: dict | None = None
    appearance: str = ""
    story_role: str = ""
    relationships: str = ""
    memories: str = ""
    auto_created: bool = False


class CharacterOut(_ORM, CharacterIn):
    id: str
    adventure_id: str
    portrait_id: str | None = None


class WorldEntryIn(BaseModel):
    name: str = ""
    kind: Literal["location", "faction", "item", "lore", "other"] = "lore"
    content: str = ""
    keywords: str = ""
    always_on: bool = False


class WorldEntryOut(_ORM, WorldEntryIn):
    id: str
    adventure_id: str


class ScenarioIn(BaseModel):
    title: str = "Untitled Scenario"
    description: str = ""
    mode: Mode = "adventure"
    experience: Experience | None = None
    tags: str = ""
    opening: str = ""
    system_prompt: str = ""
    plot_essentials: str = ""
    authors_note: str = ""
    characters: list[CharacterIn] = []
    world_entries: list[WorldEntryIn] = []


class ScenarioOut(_ORM, ScenarioIn):
    id: str
    recommended_experience: Experience | None = None
    effective_experience: Experience
    builtin: bool
    created_at: datetime
    has_cover: bool = False
    source: dict | None = None


class StartScenario(BaseModel):
    title: str | None = None
    experience: Experience | None = None
    # Answers for ${...} placeholders (AI Dungeon-style scenarios), keyed by the text inside the braces.
    values: dict[str, str] = {}


class StoryState(BaseModel):
    location: str = ""
    time: str = ""  # story time at the snapshot, absolute or relative as established
    scene: str = ""  # what is happening right now
    present: list[str] = []  # characters physically in the scene
    positions: dict[str, str] = {}  # present character → where they are, posture, what they hold
    mood: str = ""  # atmosphere / tension
    pacing: str = ""  # conversation | exploration | rising tension | action | aftermath | quiet
    inventory: list[str] = []
    party: list[str] = []
    quests: list[str] = []
    threads: list[str] = []  # unresolved plotlines, mysteries, open questions
    promises: list[str] = []  # promises, deals, debts, oaths, threats — until resolved
    relationships: dict[str, str] = {}  # name → how they relate to the protagonist now
    npcs: dict[str, str] = {}
    events: list[str] = []  # important events, oldest first
    facts: list[str] = []
    beliefs: list[str] = []  # unconfirmed rumours, guesses and beliefs, each naming its holder
    conditions: list[str] = []  # temporary conditions that will end
    goals: dict[str, str] = {}  # character → current goal / motivation
    whereabouts: dict[str, str] = {}  # absent character → where they are
    schedules: dict[str, str] = {}  # person/place/service → established hours or upcoming timing
    places: dict[str, str] = {}  # location → description and changes
    factions: dict[str, str] = {}  # faction / settlement → stance and situation
    character_memories: dict[str, list[str]] = {}  # name → what they remember on THIS branch
    backfilled: bool = False  # earlier story text has been read into this memory once


class SummaryOut(_ORM):
    id: str
    start_id: str
    end_id: str
    level: int
    content: str
    edited: bool
    covered_count: int = 0
    in_context: bool = False


class SummaryEdit(BaseModel):
    content: str


class ContextSection(BaseModel):
    name: str
    tokens: int
    content: str
    detail: str = ""
    original_tokens: int | None = None
    source_ids: list[str] = Field(default_factory=list)
    status: str = "included"


class ContextReport(BaseModel):
    budget: int  # tokens available for the prompt (context minus reply reserve)
    context_tokens: int
    reserve: int
    used: int
    sections: list[ContextSection]
    recent_messages: int
    total_messages: int
    dropped_messages: int  # older messages neither in context nor covered by a summary
    count_method: str = "character_estimate"
    warnings: list[str] = Field(default_factory=list)
    adjustments: list[dict] = Field(default_factory=list)
    output_reserve: int = 0
    finish_reserve: int = 0
    framing_reserve: int = 0
    fits: bool = True
    recall_evidence: list[dict] = Field(default_factory=list)
    recall_mode: str = "lexical_alias_concept"


class MemoryOut(BaseModel):
    report: ContextReport
    state: StoryState | None
    state_message_id: str | None
    state_source: str | None
    summaries: list[SummaryOut]
    prompt: list[dict]
    pending: bool  # background memory update in progress


class CanonFact(BaseModel):
    model_config = {"str_strip_whitespace": True}

    text: str = Field(min_length=1, max_length=480)


class CanonCreate(CanonFact):
    head_id: str = Field(min_length=1, max_length=100)
    passage_id: str = Field(min_length=1, max_length=100)
    selected_text: str = Field(default="", max_length=480)


class CanonEntry(CanonFact):
    id: str = Field(min_length=1, max_length=100)
    excerpt: str = Field(default="", max_length=480)


class CanonOut(CanonEntry):
    anchor_id: str


class CanonList(BaseModel):
    head_id: str | None
    corrections: list[CanonOut]


class SearchHit(BaseModel):
    message_id: str
    role: str
    snippet: str
    on_path: bool


class ImageRequest(BaseModel):
    kind: Literal["scene", "portrait", "custom"] = "scene"
    message_id: str | None = None  # scene: which passage (default: current head)
    character_id: str | None = None  # portrait
    prompt: str = ""  # custom prompt, or extra direction for scene/portrait
    size: Literal["landscape", "portrait", "square"] | None = None


class ImageOut(_ORM):
    id: str
    adventure_id: str
    kind: str
    message_id: str | None
    character_id: str | None
    user_prompt: str
    prompt: str
    width: int
    height: int
    seed: int
    status: str
    error: str
    nsfw: bool
    seconds: float
    reference_ids: list[str] | None = None
    created_at: datetime
