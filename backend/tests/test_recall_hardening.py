"""Offline recall contracts against real SQLite tables and production FTS triggers."""
import asyncio
import importlib
import importlib.util

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import Base, _setup_fts
from app.models import Adventure, Character, Message, WorldEntry
from app.semantic_recall import model_files_present
from copy import deepcopy

_semantic_packages = all(importlib.util.find_spec(name) for name in ("numpy", "onnxruntime", "tokenizers"))
# What recall reports when the model folder is empty: missing packages are noticed first.
NO_MODEL_STATUS = "model_missing" if _semantic_packages else "dependency_missing"
needs_semantic_model = pytest.mark.skipif(
    not (_semantic_packages and model_files_present()),
    reason="optional semantic memory model is not installed; see backend/requirements-semantic.txt",
)


def recall_api():
    # An assertion makes the initial RED identify the missing feature, not a
    # collection-time import error, while later cycles exercise the real module.
    assert importlib.util.find_spec("app.recall") is not None, "branch-safe recall module is missing"
    return importlib.import_module("app.recall")


async def database_case(callback):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(_setup_fts)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with factory() as session:
            session.add_all([Adventure(id="adventure"), Adventure(id="other")])
            await session.flush()
            await callback(session)
    finally:
        await engine.dispose()


async def add_messages(session, *messages):
    rows = [Message(id=mid, adventure_id=adv, role="ai", content=content) for mid, adv, content in messages]
    session.add_all(rows)
    await session.flush()
    return rows


def test_exact_proper_name_beats_recency_and_excludes_other_branches():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("old", "adventure", "Vaelrith entrusted the obsidian key to you."),
            ("recent", "adventure", "You search for a key near a fountain."),
            *((f"branch-{n}", "adventure", "Vaelrith obsidian key") for n in range(90)),
            ("foreign", "other", "Vaelrith obsidian key"),
        )
        # Even a contaminated eligible map cannot cross the adventure boundary.
        hits = await api.recall(session, "adventure", ["Ask Vaelrith about the key"],
                                {"old": 1, "recent": 200, "foreign": 201}, 1)
        assert [m.id for m in hits] == ["old"]
        assert hits[0].content == "Vaelrith entrusted the obsidian key to you."
    asyncio.run(database_case(case))


def test_indirect_first_meeting_prefers_relation_over_repeated_names():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("first-meeting", "adventure", "Mira introduced herself to Rowan beneath the ruined observatory. They were strangers then."),
            ("mira-only", "adventure", "Mira introduced herself to a merchant yesterday."),
            ("recent-names", "adventure", "Mira and Rowan inspect a map. Mira and Rowan discuss the route."),
            ("unrelated", "adventure", "Two strangers introduced themselves at the fountain."),
        )
        characters = [Character(adventure_id="adventure", name="Mira"),
                      Character(adventure_id="adventure", name="Rowan")]
        evidence = await api.recall_with_evidence(session, "adventure",
            ["Return to where Mira and Rowan first met"],
            {"first-meeting": 0, "mira-only": 15, "recent-names": 100, "unrelated": 101},
            1, characters=characters)
        assert [e.source_message_id for e in evidence] == ["first-meeting"]
        assert "first_meeting" in evidence[0].reason and "co_occurrence" in evidence[0].reason
        assert "introduced" in evidence[0].reason
    asyncio.run(database_case(case))


def test_exact_proper_name_is_not_displaced_by_concept_expansion_without_cards():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("name", "adventure", "Vaelrith kept a room above the lighthouse."),
            ("expansion", "adventure", "The strangers introduced themselves at their first encounter."),
        )
        hits = await api.recall(session, "adventure", ["Ask Vaelrith where we first met"],
                                {"name": 0, "expansion": 9}, 1)
        assert [m.id for m in hits] == ["name"]
    asyncio.run(database_case(case))


def test_lowercase_exact_anchor_is_not_displaced_by_concept_words():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("name", "adventure", "Vaelrith waited in the lighthouse."),
            ("expansion", "adventure", "The strangers introduced themselves at their first encounter."),
        )
        hits = await api.recall(session, "adventure", ["where vaelrith and i first met"],
                                {"name": 0, "expansion": 9}, 1)
        assert [m.id for m in hits] == ["name"]
    asyncio.run(database_case(case))


def test_player_query_priority_beats_long_secondary_narration():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("player-detail", "adventure", "The obsidian key was hidden in a niche."),
            ("narrator-detail", "adventure", "Vaelrith and Rowan entered the observatory with Mira."),
        )
        hits = await api.recall(session, "adventure", ["search for the obsidian key",
             "Vaelrith Rowan Mira observatory"], {"player-detail": 0, "narrator-detail": 50}, 1)
        assert [m.id for m in hits] == ["player-detail"]
    asyncio.run(database_case(case))


def test_unicode_names_and_nfc_query_terms():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("persian", "adventure", "لیلا در بازار شیراز منتظر بود."),
            ("accent", "adventure", "Café Étoile overlooks the river."),
            ("single", "adventure", "李 waited beneath the archway."),
        )
        eligible = {"persian": 1, "accent": 2, "single": 3}
        for query, expected, term in [("لیلا", "persian", "لیلا"),
                                      ("Cafe\u0301", "accent", "café"),
                                      ("李", "single", "李")]:
            hits = await api.recall_with_evidence(session, "adventure", [query], eligible, 1)
            assert [e.source_message_id for e in hits] == [expected]
            assert term in hits[0].terms
    asyncio.run(database_case(case))


def test_concept_expansion_finds_evidence_without_shared_literal_terms():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("introduction", "adventure", "A stranger introduced herself beneath the observatory dome."),
            ("noise", "adventure", "You bought bread in town."),
        )
        hits = await api.recall_with_evidence(session, "adventure", ["return where we first met"],
                                              {"introduction": 0, "noise": 100}, 1)
        assert [e.source_message_id for e in hits] == ["introduction"]
        assert hits[0].terms == ()
        assert "concept:first_meeting: introduced" in hits[0].reason
    asyncio.run(database_case(case))


def test_promise_relation_expansion_preserves_named_character_relevance():
    async def case(session):
        api = recall_api()
        await add_messages(session,
            ("oath", "adventure", "Mira swore to protect the child until dawn."),
            ("unrelated-oath", "adventure", "Rowan swore to protect a caravan."),
            ("recent-mira", "adventure", "Mira checks the weather."),
        )
        hits = await api.recall_with_evidence(session, "adventure", ["Mira promise"],
                    {"oath": 0, "unrelated-oath": 90, "recent-mira": 100}, 1,
                    characters=[Character(adventure_id="adventure", name="Mira")])
        assert [e.source_message_id for e in hits] == ["oath"]
        assert "concept:promise: swore" in hits[0].reason
    asyncio.run(database_case(case))


def test_empty_queries_and_nonpositive_limits_do_not_query_database():
    async def case(session):
        api = recall_api()
        await add_messages(session, ("source", "adventure", "A Vaelrith memory."))
        statements = []
        listener = lambda *args: statements.append(args[2])
        engine = session.bind.sync_engine
        event.listen(engine, "before_cursor_execute", listener)
        try:
            for queries, eligible, limit in [([], {"source": 0}, 2), (["", "   ", "?!*"], {"source": 0}, 2),
                    (["and the where we"], {"source": 0}, 2), (["Vaelrith"], {}, 2),
                    (["Vaelrith"], {"source": 0}, 0), (["Vaelrith"], {"source": 0}, -1)]:
                assert await api.recall(session, "adventure", queries, eligible, limit) == []
            assert statements == []
        finally:
            event.remove(engine, "before_cursor_execute", listener)
    asyncio.run(database_case(case))


def test_deleted_nodes_and_stale_fts_ghosts_cannot_be_returned():
    async def case(session):
        api = recall_api()
        rows = await add_messages(session,
            ("keep", "adventure", "Vaelrith guarded the obsidian gate."),
            ("deleted", "adventure", "Vaelrith held the obsidian key."),
        )
        await session.delete(rows[1])
        await session.flush()
        # Simulate a stale/corrupt FTS row after deletion. The authoritative
        # messages join must still exclude it before candidate LIMIT.
        await session.execute(text("INSERT INTO messages_fts(content, message_id, adventure_id) "
                                   "VALUES ('Vaelrith obsidian key', 'deleted', 'adventure')"))
        hits = await api.recall_with_evidence(session, "adventure", ["Vaelrith obsidian"],
                    {"keep": 0, "deleted": 1, "never-existed": 2}, 5)
        assert [h.source_message_id for h in hits] == ["keep"]
    asyncio.run(database_case(case))


def test_unavailable_fts_fails_closed_without_breaking_generation(caplog):
    async def case(session):
        api = recall_api()
        await add_messages(session, ("source", "adventure", "Vaelrith waited in town."))
        await session.execute(text("DROP TABLE messages_fts"))
        hits = await api.recall(session, "adventure", ["Vaelrith"], {"source": 0}, 1)
        assert hits == []
        assert "recall unavailable" in caplog.text
    asyncio.run(database_case(case))


def test_fts_metacharacters_are_literal_safe_terms():
    async def case(session):
        api = recall_api()
        await add_messages(session, ("source", "adventure", "Vaelrith hid an obsidian key."),
                            ("foreign", "other", "Vaelrith obsidian key"))
        for query in ['Vaelrith" OR * NOT (', 'content:Vaelrith NEAR(key, 3)',
                      '"Vaelrith" -obsidian + {key}', "Vaelrith'); DROP TABLE messages; --"]:
            hits = await api.recall(session, "adventure", [query], {"source": 0, "foreign": 1}, 10)
            assert [m.id for m in hits] == ["source"]
        assert await session.get(Message, "source") is not None
    asyncio.run(database_case(case))


def test_candidate_and_result_caps_with_large_eligible_map_and_stable_recency():
    async def case(session):
        api = recall_api()
        await add_messages(session, *((f"m-{i:04d}", "adventure", "The obsidian key is here.")
                                     for i in range(200)))
        # >999 IDs exercises bound JSON membership, not a giant SQL IN clause.
        eligible = {f"m-{i:04d}": i for i in range(1500)}
        loaded = []
        listener = lambda _session, obj: loaded.append(obj.id) if isinstance(obj, Message) else None
        event.listen(session.sync_session, "loaded_as_persistent", listener)
        try:
            hits = await api.recall(session, "adventure", ["obsidian key"] * 3, eligible, 10000)
            assert len(hits) == api.MAX_RESULTS
            assert len(loaded) <= api.MAX_CANDIDATES
            assert [m.id for m in hits] == [f"m-{i:04d}" for i in range(199, 199 - api.MAX_RESULTS, -1)]
            again = await api.recall(session, "adventure", ["obsidian key"] * 3,
                                     dict(reversed(list(eligible.items()))), 10000)
            assert [m.id for m in again] == [m.id for m in hits]
        finally:
            event.remove(session.sync_session, "loaded_as_persistent", listener)
    asyncio.run(database_case(case))


def test_aliases_are_bidirectional_whole_phrases_and_adventure_scoped():
    async def case(session):
        api = recall_api()
        character = Character(adventure_id="adventure", name="Aster Vale",
                              card_extra={"extensions": {"nexus": {"aliases": ["Ash"]}}})
        foreign = Character(adventure_id="other", name="Secret Foreign Name",
                            card_extra={"extensions": {"nexus": {"aliases": ["Aster Vale"]}}})
        world = WorldEntry(adventure_id="adventure", name="Moonbridge Tavern", keywords="Silver Cup")
        await add_messages(session,
            ("alias", "adventure", "Ash waited at the Silver Cup."),
            ("substring", "adventure", "Ashton waited at a bridge."),
            ("foreign-name", "adventure", "Secret Foreign Name was elsewhere."),
        )
        hits = await api.recall_with_evidence(session, "adventure", ["Aster Vale Moonbridge Tavern"],
            {"alias": 0, "substring": 10, "foreign-name": 20}, 2,
            characters=[character, foreign], world=[world])
        assert [e.source_message_id for e in hits] == ["alias"]
        assert set(hits[0].aliases) == {"Ash", "Silver Cup"}
    asyncio.run(database_case(case))


def test_explicit_aliases_preserved_with_historical_source_evidence():
    async def case(session):
        api = recall_api()
        extra = {"extensions": {"nexus": {"aliases": ["Ash", "The Grey Fox", 7]},
                                "other_plugin": {"keep": True}}, "creator": "keep"}
        before = deepcopy(extra)
        character = Character(adventure_id="adventure", name="Aster Vale", card_extra=extra,
                              description="Not an alias: Captain Nobody")
        world = WorldEntry(adventure_id="adventure", name="Moonbridge Tavern",
                           keywords="the old inn, Silver Cup", content="Original lore")
        session.add_all([character, world])
        await add_messages(session,
            ("source", "adventure", "Aster Vale waited inside Moonbridge Tavern."),
            ("distractor", "adventure", "A grey fox crossed the road."),
        )
        state = {"location": "New City", "facts": ["The tavern is now closed."]}
        original_state = deepcopy(state)
        evidence = await api.recall_with_evidence(session, "adventure", ["Find Ash at the old inn"],
                    {"source": 3, "distractor": 99}, 2, characters=[character], world=[world], state=state)
        assert evidence[0].message.id == evidence[0].source_message_id == "source"
        assert evidence[0].path_position == 3
        assert isinstance(evidence[0].reason, str) and "alias" in evidence[0].reason
        assert isinstance(evidence[0].terms, tuple) and isinstance(evidence[0].aliases, tuple)
        assert "Ash" in evidence[0].aliases and "the old inn" in evidence[0].aliases
        assert evidence[0].retrieval_mode == "lexical_alias_concept"
        assert evidence[0].authority == "historical_evidence"
        assert "not current canon" in evidence[0].caveat
        assert "Explicit player canon and the latest passage take precedence" in evidence[0].caveat
        assert evidence[0].as_dict()["source_message_id"] == "source"
        assert "message" not in evidence[0].as_dict()
        await session.refresh(character)
        assert character.card_extra == before
        assert state == original_state
        assert world.keywords == "the old inn, Silver Cup" and world.content == "Original lore"
        unsupported = await api.recall(session, "adventure", ["Find Captain Nobody"], {"source": 3}, 1,
                                       characters=[character])
        assert unsupported == [], "descriptions must not invent aliases"
    asyncio.run(database_case(case))
