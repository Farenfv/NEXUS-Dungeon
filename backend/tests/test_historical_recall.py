"""Branch-local historical evidence against real SQLite/FTS and CPU recall."""
import asyncio

import pytest

from app import memory, settings
from app.models import Adventure
from tests.test_recall_hardening import add_messages, database_case, needs_semantic_model


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch):
    async def get_setting(key, default=None):
        return default
    monkeypatch.setattr(settings, "get_setting", get_setting)


async def _context(session, path, question, *, characters=()):
    adv = await session.get(Adventure, "adventure")
    adv.context_tokens, adv.max_tokens = 8192, 160
    return await memory.build_context(session, adv, path, list(characters), [], question=question)


def _recalled(context):
    return next(s.content for s in context.report.sections if s.name == "Recalled")


def test_quote_finds_distant_original_near_question_and_excludes_lookalikes():
    quote = 'Keep the rain,\nleave the thunder.'

    async def case(session):
        rows = await add_messages(session,
            ("original", "adventure", "Mira tells you a riddle. " + "Dust dust dust. " * 310
             + 'Mira whispers, “' + quote + '” She seals the letter with gray wax.'),
            *((f"filler-{n}", "adventure", "The road runs past a low hedge. " * 90) for n in range(32)),
            ("competing", "adventure", "Mira lists the thunder, the rain, and what to leave in her travel diary."),
            ("sibling", "adventure", 'Mira whispers, “' + quote + '” The letter bears SCARLET WAX.'))
        ctx = await _context(session, rows[:-1], 'Who said “Keep the rain, leave the thunder” earlier?')
        assert quote in ctx.messages[-1]["content"]
        assert "gray wax" in _recalled(ctx) and "SCARLET WAX" not in _recalled(ctx)
        evidence = ctx.report.recall_evidence
        assert evidence[0]["source_message_id"] == "original"
        assert "quote" in evidence[0]["reason"].lower()

    asyncio.run(database_case(case))


@pytest.mark.parametrize("direction, expected", [("before", "before"), ("after", "after")])
def test_relative_chronology_keeps_neighbor_with_unique_event(direction, expected):
    async def case(session):
        rows = await add_messages(session,
            ("before", "adventure", "The courtyard is empty. " * 35 + "All the white moths rose in one cloud."),
            ("event", "adventure", "Nell broke the amber astrolabe against a pillar."),
            ("after", "adventure", "The bell beneath the lake rang three times."),
            *((f"filler-{n}", "adventure", "They turned the pages of the shipping register. " * 75) for n in range(35)),
            ("mention", "adventure", "An amber astrolabe stood in a museum, behind protective glass. PRESENT SCENE."),
            ("sibling", "adventure", "The SIBLING FIREWORKS lit up the bay."))
        ctx = await _context(session, rows[:-1], f"What happened right {direction} Nell broke the amber astrolabe?")
        assert ('All the white moths rose in one cloud.' if expected == 'before'
                else rows[2].content) in ctx.messages[-1]["content"]
        assert any('PRESENT SCENE.' in msg['content'] for msg in ctx.messages[:-1])
        assert "SIBLING FIREWORKS" not in _recalled(ctx)
        first, second = ctx.report.recall_evidence[:2]
        assert (first["source_message_id"], second["source_message_id"]) == ("event", expected)
        assert "branch order" in second["reason"]

    asyncio.run(database_case(case))


def test_word_for_word_past_question_recalls_dialogue_even_if_full_history_fits():
    async def case(session):
        exact = 'Tess said, “The willow door\ncloses when the moon rises.”'
        rows = await add_messages(session,
            ("original", "adventure", exact),
            ("mention", "adventure", "Tess says it is nice outside. A drawing shows the willow door."),
            ("current", "adventure", "The group sits quietly in the kitchen."))
        ctx = await _context(session, rows, "What did Tess say about the willow door, word for word?")
        assert exact in ctx.messages[-1]["content"]
        assert ctx.report.recall_evidence[0]["source_message_id"] == "original"

    asyncio.run(database_case(case))


def test_npc_first_words_exclude_player_speech_and_other_speakers():
    from app.models import Character

    async def case(session):
        rows = await add_messages(session,
            ("player", "adventure", "Tess, look behind you!"),
            ("other-speaker", "adventure", '“The ladder snapped,” Orin says to Tess.'),
            ("first", "adventure", '“Mind the blue wire,” Tess replied.'),
            ("latest", "adventure", 'Tess says, “Bring the brass hinge.”'))
        rows[0].role, rows[0].action_type = "user", "say"
        tess = Character(adventure_id="adventure", name="Tess")
        session.add(tess)
        await session.flush()
        ctx = await _context(session, rows, "What were Tess's first words to me?", characters=[tess])
        chosen = ctx.report.recall_evidence[0]
        assert chosen["source_message_id"] == "first"
        assert "speaker" in chosen["reason"]
        assert "Mind the blue wire" in ctx.messages[-1]["content"]
        assert "direct address" not in _recalled(ctx)

    asyncio.run(database_case(case))


def test_fourth_question_counts_questions_not_opening_turns_or_the_current_request():
    async def case(session):
        rows = await add_messages(session,
            ("intro", "adventure", "The conductor steps onto the platform."),
            *((f"do-{n}", "adventure", "Check the station clock.") for n in range(7)),
            *((f"say-{n}", "adventure", q) for n, q in enumerate([
                "Do you have the ticket?", "Why was it torn?", "Has the train left?",
                "Is the ivory carriage still attached?", "Was the engine repaired?",
                "What was the 4th question I asked you?"])))
        for n, row in enumerate(rows[1:], 1):
            row.role, row.action_type = "user", "do" if n <= 7 else "say"
        adv = await session.get(Adventure, "adventure")
        adv.context_tokens, adv.max_tokens = 8192, 160
        ctx = await memory.build_context(session, adv, rows, [], [])
        assert "4th question they ever asked" in _recalled(ctx)
        assert "Is the ivory carriage still attached?" in ctx.messages[-1]["content"]
        assert ctx.report.recall_evidence[0]["source_message_id"] == "say-3"
        assert "say-5" not in [e["source_message_id"] for e in ctx.report.recall_evidence]

    asyncio.run(database_case(case))


def test_pronoun_followup_uses_prior_player_topic_across_short_branch():
    async def case(session):
        rows = await add_messages(session,
            ("sextant", "adventure", "Nell stowed the sextant in a cork-lined chest."),
            ("tempting", "adventure", "Nell put the folded map in the stove that day."),
            ("topic", "adventure", "Let's talk about the sextant again."),
            ("context", "adventure", "Nell glances toward the window. Rain begins to fall."),
            ("sibling", "adventure", "Nell kept the sextant in a SIBLING CABINET."))
        rows[2].role, rows[2].action_type = "user", "say"
        ctx = await _context(session, rows[:-1], "Where did she put it back then?")
        assert "cork-lined chest" in ctx.messages[-1]["content"]
        assert "SIBLING CABINET" not in _recalled(ctx)
        assert ctx.report.recall_evidence[0]["source_message_id"] == "sextant"
        assert all(e["source_message_id"] != "topic" for e in ctx.report.recall_evidence)

    asyncio.run(database_case(case))


@needs_semantic_model
def test_hybrid_top_hit_prefers_event_paraphrase_to_name_only(tmp_path):
    from app import recall, semantic_recall

    async def case(session):
        await add_messages(session,
            ("escape", "adventure", "The prisoner slipped through a concealed tunnel beneath her cell."),
            ("name-only", "adventure", "Mira bartered for cinnamon buns at the bakery."),
            *((f"filler-{n}", "adventure", "Mira admired the bronze mosaics. " + "Birds sang. " * (n + 1)) for n in range(8)),
            ("sibling", "adventure", "Mira escaped captivity by swimming down the river."))
        eligible = {mid: n for n, mid in enumerate(["escape", "name-only", *(f"filler-{i}" for i in range(8))])}
        query = ["How did Mira escape captivity?"]
        assert (await recall.recall_with_evidence(session, "adventure", query, eligible, 1))[0].source_message_id != "escape"
        engine = semantic_recall.SemanticEngine(cache_dir=tmp_path)
        diagnostics = {}
        hits = await semantic_recall.hybrid_recall_with_evidence(session, "adventure", query, eligible, 1,
                                                               engine=engine, diagnostics=diagnostics)
        assert diagnostics["providers"] == ["CPUExecutionProvider"]
        assert hits[0].source_message_id == "escape", hits[0].as_dict()

    asyncio.run(database_case(case))
