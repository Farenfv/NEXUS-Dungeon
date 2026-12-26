import uuid
import os
import json
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .defaults import DEFAULT_NARRATION_TOKENS, context_window
from . import experiences


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


# Installed launcher supplies a per-session snapshot. Preserve the original
# story setting on disk for standalone readers and portable backups.
_MODEL_CONTEXTS = json.loads(os.environ.get("NEXUS_MODEL_CONTEXTS", "{}"))


class Adventure(Base):
    __tablename__ = "adventures"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String, default="Untitled Adventure")
    mode: Mapped[str] = mapped_column(String, default="adventure")  # adventure|story|roleplay|world
    experience: Mapped[experiences.Experience | None] = mapped_column(String, nullable=True)
    recommended_experience: Mapped[experiences.Experience | None] = mapped_column(String, nullable=True)
    experience_base_mode: Mapped[experiences.Mode | None] = mapped_column(String, nullable=True)
    model_name: Mapped[str] = mapped_column(String, default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    # Phase 2
    description: Mapped[str] = mapped_column(Text, default="")
    plot_essentials: Mapped[str] = mapped_column(Text, default="")  # always in context
    authors_note: Mapped[str] = mapped_column(Text, default="")  # injected near the end of context
    temperature: Mapped[float] = mapped_column(Float, default=0.9)
    max_tokens: Mapped[int] = mapped_column(Integer, default=DEFAULT_NARRATION_TOKENS,
                                         server_default=str(DEFAULT_NARRATION_TOKENS))
    # Phase 3 — memory
    stored_context: Mapped[int] = mapped_column("context_tokens", Integer, default=context_window)

    @property
    def context_managed(self):
        return bool(_MODEL_CONTEXTS)

    @property
    def context_tokens(self):
        if self.context_managed:
            name = getattr(self, "_resolved_narrator", None) or self.model_name or ""
            return _MODEL_CONTEXTS.get(name.casefold(), context_window())
        return self.stored_context

    @context_tokens.setter
    def context_tokens(self, value):
        self.stored_context = value

    track_state: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_summarize: Mapped[bool] = mapped_column(Boolean, default=True)
    # Phase 4 — media & content
    content_rating: Mapped[str] = mapped_column(String, default="mature")  # standard | mature | explicit
    image_style: Mapped[str] = mapped_column(Text, default="")  # overrides the app default style
    auto_illustrate_every: Mapped[int] = mapped_column(Integer, default=0)  # 0 = off
    # Leaf of the currently active branch. The visible story is the path root → head.
    head_id: Mapped[str | None] = mapped_column(String, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="adventure", cascade="all, delete-orphan", order_by="Message.created_at"
    )
    characters: Mapped[list["Character"]] = relationship(
        back_populates="adventure", cascade="all, delete-orphan", order_by="Character.created_at"
    )
    world_entries: Mapped[list["WorldEntry"]] = relationship(
        back_populates="adventure", cascade="all, delete-orphan", order_by="WorldEntry.created_at"
    )

    @property
    def effective_experience(self) -> experiences.Experience:
        return experiences.effective(self.mode, self.experience, self.recommended_experience)


class Message(Base):
    """A node in the story tree. Siblings (same parent) are alternate
    branches — created by retry, or by taking a different action after undo."""

    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"))
    parent_id: Mapped[str | None] = mapped_column(String, nullable=True, default=None, index=True)
    role: Mapped[str] = mapped_column(String)  # user | ai
    action_type: Mapped[str] = mapped_column(String, default="continue")  # do|say|story|continue|opening
    content: Mapped[str] = mapped_column(Text, default="")
    seq: Mapped[int] = mapped_column(Integer, default=0)  # depth in the tree (kept for ordering)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    canon: Mapped[list[dict]] = mapped_column(JSON, default=list, server_default="[]")
    observations: Mapped[list[dict]] = mapped_column(JSON, default=list, server_default="[]")
    adventure: Mapped["Adventure"] = relationship(back_populates="messages")


class Turn(Base):
    """Durable local acceptance ledger, not an exactly-once provider guarantee.

    Nullable active_slot is a SQLite-safe exclusive lease: terminal rows release
    it; UNIQUE allows unlimited NULLs but only one adventure's active lease.
    Message IDs deliberately are not FKs: editing/deleting canon must never
    recreate it from this audit/reconnect record.
    """
    __tablename__ = "turns"
    __table_args__ = (
        UniqueConstraint("adventure_id", "request_id", name="uq_turn_request"),
        UniqueConstraint("active_slot", name="uq_turn_active_lease"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"), index=True)
    request_id: Mapped[str | None] = mapped_column(String, nullable=True)
    payload_hash: Mapped[str] = mapped_column(String)
    operation: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="active")
    active_slot: Mapped[str | None] = mapped_column(String, nullable=True)
    owner: Mapped[str] = mapped_column(String)
    expected_head: Mapped[str | None] = mapped_column(String, nullable=True)
    parent_id: Mapped[str | None] = mapped_column(String, nullable=True)
    parent_seq: Mapped[int] = mapped_column(Integer, default=-1)
    anchors: Mapped[list] = mapped_column(JSON, default=list)
    user_message_id: Mapped[str | None] = mapped_column(String, nullable=True)
    message_id: Mapped[str | None] = mapped_column(String, nullable=True)
    partial_text: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Character(Base):
    __tablename__ = "characters"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    personality: Mapped[str] = mapped_column(Text, default="")
    speech_style: Mapped[str] = mapped_column(Text, default="")
    is_player: Mapped[bool] = mapped_column(Boolean, default=False)
    portrait_id: Mapped[str | None] = mapped_column(String, nullable=True, default=None)
    # Character-card fields (schema v2). Text may contain {{char}} / {{user}}
    # placeholders, which are filled in when the prompt is built.
    scenario: Mapped[str] = mapped_column(Text, default="")
    first_message: Mapped[str] = mapped_column(Text, default="")
    example_dialogue: Mapped[str] = mapped_column(Text, default="")
    creator_notes: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[str] = mapped_column(String, default="")  # comma-separated
    # Card data NEXUS doesn't use directly (alternate greetings, creator,
    # extensions, the original lorebook...) kept so exports round-trip.
    card_extra: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    # Tracked character profile. Narrator-introduced NPCs are created
    # automatically (auto_created); the tracker also fills empty fields of
    # imported/hand-made characters and keeps relationships/memories current.
    appearance: Mapped[str] = mapped_column(Text, default="")  # visible look: face, hair, build, clothing
    story_role: Mapped[str] = mapped_column(Text, default="")
    relationships: Mapped[str] = mapped_column(Text, default="")  # how they relate to the protagonist / others now
    memories: Mapped[str] = mapped_column(Text, default="")  # one remembered moment per line, oldest first
    auto_created: Mapped[bool] = mapped_column(Boolean, default=False)
    # Story passages where the tracker saw this narrator-introduced character.
    # It only enters prompts/illustrations on branches containing one of them.
    seen_in: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    adventure: Mapped["Adventure"] = relationship(back_populates="characters")


# Character fields copied between adventures, scenarios and forks.
CHARACTER_FIELDS = (
    "name", "description", "personality", "speech_style", "is_player",
    "scenario", "first_message", "example_dialogue", "creator_notes", "tags", "card_extra",
    "appearance", "story_role", "relationships", "memories", "auto_created",
)


class WorldEntry(Base):
    """Locations, factions, items, lore. `always_on` entries are always in
    context; others are pulled in when one of their keywords appears in
    recent story text (basic keyword trigger — Phase 3 adds budgeting,
    summaries and FTS retrieval)."""

    __tablename__ = "world_entries"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String, default="")
    kind: Mapped[str] = mapped_column(String, default="lore")  # location|faction|item|lore|other
    content: Mapped[str] = mapped_column(Text, default="")
    keywords: Mapped[str] = mapped_column(String, default="")  # comma-separated
    always_on: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    adventure: Mapped["Adventure"] = relationship(back_populates="world_entries")


class Scenario(Base):
    """A reusable starting point. Characters and world entries are stored as
    JSON and copied into each adventure started from it."""

    __tablename__ = "scenarios"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String, default="Untitled Scenario")
    description: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String, default="adventure")
    tags: Mapped[str] = mapped_column(String, default="")  # comma-separated
    experience: Mapped[experiences.Experience | None] = mapped_column(String, nullable=True)
    experience_base_mode: Mapped[experiences.Mode | None] = mapped_column(String, nullable=True)
    opening: Mapped[str] = mapped_column(Text, default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    plot_essentials: Mapped[str] = mapped_column(Text, default="")
    authors_note: Mapped[str] = mapped_column(Text, default="")
    characters: Mapped[list] = mapped_column(JSON, default=list)
    world_entries: Mapped[list] = mapped_column(JSON, default=list)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    # Where an imported scenario came from: {"provider", "key", "kind", "url", "creator", "license"}.
    source: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    @property
    def recommended_experience(self) -> experiences.Experience | None:
        # Legacy importers also construct Scenario directly. Derive this advisory
        # field from the saved setup; no migration or import-time writer is needed.
        return experiences.recommend_setup(self)

    @property
    def effective_experience(self) -> experiences.Experience:
        suggestion = self.recommended_experience
        mode = experiences.initial_mode(self.mode, self.experience, suggestion)
        return experiences.effective(mode, self.experience, suggestion)


class DiscoverMark(Base):
    """Per-item Discover state: favorite, recently viewed, imported. `item`
    is the normalised listing, so favorites/history show without going online."""

    __tablename__ = "discover_marks"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # "<provider>:<kind>:<key>"
    provider: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    key: Mapped[str] = mapped_column(String)
    item: Mapped[dict] = mapped_column(JSON, default=dict)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    viewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    imported_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    scenario_id: Mapped[str | None] = mapped_column(String, nullable=True, default=None)


class Summary(Base):
    """Summary of a contiguous run of messages on one branch. Because every
    message has exactly one ancestry, a summary is valid on any path that
    contains its `end_id`. Level 0 summarises raw messages; level n>0 merges
    consecutive lower-level summaries."""

    __tablename__ = "summaries"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"), index=True)
    start_id: Mapped[str] = mapped_column(String)
    end_id: Mapped[str] = mapped_column(String, index=True)
    covered_ids: Mapped[list] = mapped_column(JSON, default=list)
    level: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[str] = mapped_column(Text, default="")
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class StateSnapshot(Base):
    """Structured world state as of a given message. The state in effect at
    any point is the nearest snapshot among that message's ancestors."""

    __tablename__ = "state_snapshots"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[str] = mapped_column(String, index=True)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String, default="auto")  # auto | user
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class ImageAsset(Base):
    """A generated picture: a scene (optionally attached to a story message),
    a character portrait, or a free-form prompt. Rows double as the job queue."""

    __tablename__ = "images"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String, default="scene")  # scene | portrait | custom
    message_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    character_id: Mapped[str | None] = mapped_column(String, nullable=True)
    user_prompt: Mapped[str] = mapped_column(Text, default="")  # what the user typed (custom), if anything
    prompt: Mapped[str] = mapped_column(Text, default="")  # final prompt sent to the image model
    width: Mapped[int] = mapped_column(Integer, default=1216)
    height: Mapped[int] = mapped_column(Integer, default=832)
    seed: Mapped[int] = mapped_column(Integer, default=0)
    steps: Mapped[int] = mapped_column(Integer, default=25)
    status: Mapped[str] = mapped_column(String, default="queued")  # queued | prompting | waiting_gpu | rendering | done | error
    error: Mapped[str] = mapped_column(Text, default="")
    filename: Mapped[str] = mapped_column(String, default="")
    nsfw: Mapped[bool] = mapped_column(Boolean, default=False)
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    # Character portraits fed to the image model as identity references.
    reference_ids: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
