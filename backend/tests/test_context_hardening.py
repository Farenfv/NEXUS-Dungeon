"""Context bounds exercised through memory's real assembly API; no inference."""
import asyncio
import copy
from datetime import datetime, timezone
import pytest

from app import memory
from app.db import SessionLocal
from app.models import Adventure, Character, Message, StateSnapshot, WorldEntry
from tests.test_story import new_adv


def test_oversized_plot_is_fitted_without_changing_stored_original(client):
    original = "The harbour has a lighthouse. " * 1200
    aid = new_adv(client, plot_essentials=original)
    client.patch(f"/api/adventures/{aid}", json={"context_tokens": 2048, "max_tokens": 160,
                                                    "track_state": False, "auto_summarize": False})

    async def inspect():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            action = Message(id="uncommitted-action", adventure_id=aid, role="user", action_type="story",
                             content="I climb the lighthouse to find the keeper.", seq=1)
            ctx = await memory.build_context(session, adv, [action], [], [])
            assert ctx.report.used <= ctx.report.budget, ctx.report.model_dump()
            assert ctx.report.used + ctx.report.reserve <= adv.context_tokens
            assert action.content in ctx.messages[-1]["content"]
            assert "The harbour has a lighthouse." in ctx.messages[0]["content"]
            assert adv.plot_essentials == original
            return ctx

    client.portal.call(inspect)
    assert client.get(f"/api/adventures/{aid}").json()["plot_essentials"] == original


def test_oversized_fields_unicode_and_minimum_history_are_projected_and_disclosed(client):
    aid = new_adv(client)

    async def inspect():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens, adv.max_tokens = 2048, 160
            adv.plot_essentials = "The keeper has the only key. " * 500
            adv.authors_note = "Use spare prose. " * 1000
            chars = [Character(id="keeper", name="Keeper", is_player=False,
                               description="灯台には鍵があります🌊" * 1000, personality="wary",
                               speech_style="quiet", scenario="fog", example_dialogue="Greetings. " * 100)]
            world = [WorldEntry(id="harbour", name="Harbour", kind="location", always_on=True,
                                content="A flooded quay. " * 1000)]
            path = [Message(id=f"huge-{i}", adventure_id=aid, role="ai", action_type="opening",
                            content="古い灯台🌊" * 1000 + " The keeper waits on the stairs.", seq=i)
                    for i in range(4)]
            action = Message(id="latest", adventure_id=aid, role="user", action_type="story",
                             content="I show the keeper the silver key.", seq=4)
            path.append(action)
            original = ([m.content for m in path], chars[0].description, adv.plot_essentials, adv.authors_note)
            state = {"location": "Lighthouse stairs", "facts": ["古い鍵🌊" * 1000], "inventory": ["silver key"]}
            session.add(StateSnapshot(adventure_id=aid, message_id=path[-2].id,
                                      state=copy.deepcopy(state), source="user"))
            await session.flush()
            ctx = await memory.build_context(session, adv, path, chars, world)
            assert ctx.report.used <= ctx.report.budget, ctx.report.model_dump()
            assert ctx.report.used + ctx.report.reserve <= 2048
            prompt = "\n".join(m["content"] for m in ctx.messages)
            assert action.content in prompt
            assert "Location: Lighthouse stairs" in prompt
            assert original == ([m.content for m in path], chars[0].description, adv.plot_essentials, adv.authors_note)
            assert ctx.report.adjustments
            sections = {s.name: s for s in ctx.report.sections}
            assert sections["Characters"].status in {"shortened", "omitted"}
            assert sections["World"].status in {"shortened", "omitted"}
            assert any(a.get("source_id") == "keeper" and a.get("field") == "description"
                       for a in ctx.report.adjustments)
            assert any(a.get("source_id", "").startswith("huge-") for a in ctx.report.adjustments)

    client.portal.call(inspect)


def test_background_state_summary_and_merge_prompts_reserve_their_own_output(client, fake):
    from app.context_budget import estimate_messages
    aid = new_adv(client)
    calls = []
    original_complete = fake.complete

    async def checked_complete(messages, model, **kwargs):
        total = estimate_messages(messages) + kwargs["max_tokens"] + memory.REPLY_SAFETY
        assert total <= kwargs["num_ctx"], (total, kwargs, messages[-1]["content"][:100])
        calls.append(messages[-1]["content"])
        if "Summarise this passage" in messages[-1]["content"]:
            return "Kept harbour events. " * 40
        return await original_complete(messages, model, **kwargs)

    fake.complete = checked_complete

    async def inspect():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            # 3072: the bookkeeping prompt (scene, positions, promises, characters …) alone is ~1.1K tokens.
            adv.context_tokens, adv.max_tokens = 3072, 160
            path = [Message(id=f"background-{i}", adventure_id=aid, role="ai", action_type="opening",
                            content="The keeper crosses the harbour. " * 18, seq=i) for i in range(18)]
            path[-1].content = "The keeper unlocks the door."
            prefix = [{"role": "system", "content": "Stable lore. " * 1500},
                      {"role": "assistant", "content": path[-1].content},
                      {"role": "user", "content": "Continue."}]
            assert await memory._update_state(session, fake, "fake-model", adv, path, prefix)
            made, merged = await memory._summarize(session, fake, "fake-model", adv, path, 14, prefix)
            assert made > 0

    client.portal.call(inspect)
    assert any("long-term memory of an interactive story" in c for c in calls)
    assert any("Summarise this passage" in c for c in calls)
    assert any("Combine these consecutive" in c for c in calls)


def test_finish_overhead_is_counted_against_the_actual_formatted_prompt(client):
    from app.context_budget import FINISH_INSTRUCTION, TokenCounter, estimate_messages
    aid = new_adv(client, plot_essentials="Stable harbour canon. " * 150)

    def injected(messages):
        has_finish = any(m["content"] == FINISH_INSTRUCTION for m in messages)
        has_system = any(m["role"] == "system" for m in messages)
        return estimate_messages(messages) + (250 if has_finish and has_system else 0)

    counter = TokenCounter(injected, name="test_chat_template", mode="injected")

    async def inspect():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens, adv.max_tokens = 2048, 160
            action = Message(id="counted-action", adventure_id=aid, role="user", action_type="say", content="Open the door.")
            ctx = await memory.build_context(session, adv, [action], [], [], token_counter=counter)
            report = ctx.report
            assert report.used == counter(ctx.messages)
            assert report.framing_reserve >= memory.REPLY_SAFETY + counter.finish_overhead(ctx.messages)
            assert report.reserve == report.output_reserve + report.finish_reserve + report.framing_reserve
            assert report.finish_reserve == 48 and report.output_reserve == 160
            assert report.used + report.reserve <= 2048
            assert report.count_method == "injected:test_chat_template"
            assert any("not native" in w for w in report.warnings)

    client.portal.call(inspect)


def test_state_extraction_never_treats_a_truncated_narration_as_the_whole_turn(client, fake):
    aid = new_adv(client)

    async def inspect():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens, adv.max_tokens = 2048, 160
            head = Message(id="huge-state-head", adventure_id=aid, role="ai", action_type="opening",
                           content="The keeper recalls the harbour. " * 1200)
            projected_story = [{"role": "system", "content": "Instructions."},
                               {"role": "assistant", "content": "[… shortened for context budget …] The door opens."},
                               {"role": "user", "content": "Continue."}]
            assert not await memory._update_state(session, fake, "fake-model", adv, [head], projected_story)
            assert not fake.background

    client.portal.call(inspect)


@pytest.mark.parametrize("oversized", ["action", "instructions"])
def test_impossible_player_action_or_instructions_raise_instead_of_cutting(client, oversized):
    from app.context_budget import ContextBudgetError
    aid = new_adv(client)

    async def inspect():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens, adv.max_tokens = 2048, 160
            adv.system_prompt = "Immutable direction. " * 3000 if oversized == "instructions" else ""
            original = "Player canon must remain intact. " * 3000 if oversized == "action" else "I open the door."
            action = Message(id="impossible", adventure_id=aid, role="user", action_type="story", content=original)
            with pytest.raises(ContextBudgetError, match="Instructions and newest player action"):
                await memory.build_context(session, adv, [action], [], [])
            assert action.content == original

    client.portal.call(inspect)


def test_memory_wires_explicit_alias_recall_and_reports_historical_evidence(client, monkeypatch):
    # This pins the lexical alias path. Optional CPU semantic recall (covered by
    # test_semantic_recall.py) would otherwise turn on whenever a verified model
    # happens to be installed on the test machine.
    monkeypatch.setenv("NEXUS_SEMANTIC_ENABLED", "0")
    aid = new_adv(client)

    async def inspect():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.context_tokens, adv.max_tokens = 2048, 160
            history = [Message(id=f"alias-{aid}-{i}", adventure_id=aid, role="ai", action_type="opening",
                               content="Distant rain drums on cobblestones. " * 20, seq=i) for i in range(10)]
            history[0].content = "The Lantern Widow introduced herself beneath a violet awning."
            history.append(Message(id=f"alias-{aid}-question", adventure_id=aid, role="user", action_type="story",
                                   content="I ask Keeper about where we first met.", seq=10))
            session.add_all(history)
            await session.flush()
            cards = [Character(id="alias-card", adventure_id=aid, name="Keeper", description="A lighthouse custodian.",
                               personality="quiet", speech_style="brief", is_player=False, scenario="", example_dialogue="",
                               card_extra={"extensions": {"nexus": {"aliases": ["Lantern Widow"]}}})]
            ctx = await memory.build_context(session, adv, history, cards, [])
            assert any(e["source_message_id"] == history[0].id for e in ctx.report.recall_evidence)
            prompt = "\n".join(m["content"] for m in ctx.messages)
            assert "Lantern Widow introduced herself" in prompt
            assert "Historical evidence, not current canon" in prompt
            assert ctx.report.recall_mode == "lexical_alias_concept"
            assert ctx.report.used <= ctx.report.budget

    client.portal.call(inspect)


def test_custom_counters_default_to_injected_and_estimator_cannot_claim_native():
    from app.context_budget import TokenCounter
    assert TokenCounter(lambda messages: 17).method == "injected:custom"
    assert TokenCounter().method == "estimated:utf8_chat_v1"
    with pytest.raises(ValueError, match="native"):
        TokenCounter(mode="native")


def test_generation_does_not_dispatch_an_over_budget_sentence_finish(client, fake, monkeypatch):
    """Pending execution: owner paused all tests during engine integration."""
    from app.adapters.base import ChatEvent
    from tests.test_story import contents, sse
    partial = "灯台🌊" * 1000
    calls = []

    async def events(messages, model, **options):
        calls.append(options)
        if len(calls) > 1:
            raise AssertionError("An over-budget finish must not reach the provider")
        yield ChatEvent(text=partial)
        yield ChatEvent(done=True, finish_reason="length", output_tokens=160)

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client, opening="The keeper waits.")
    client.patch(f"/api/adventures/{aid}", json={"context_tokens": 2048, "max_tokens": 160,
                                               "track_state": False, "auto_summarize": False})
    events_seen = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "continue"}))
    assert len(calls) == 1
    assert contents(client, aid)[-1] == partial
    assert any(e["type"] == "error" and "context" in e["message"].lower() for e in events_seen)
    assert events_seen[-1]["sentence_finish"]["attempted"] is False


def test_exact_finish_prompt_guard_refuses_an_oversized_returned_narration():
    from app import context_budget
    assert hasattr(context_budget, "ensure_prompt_fits"), "Generation needs a last dispatch boundary for actual returned prose"
    prompt = [{"role": "system", "content": "Narration instructions."},
              {"role": "assistant", "content": "灯台🌊" * 1000},
              {"role": "user", "content": context_budget.FINISH_INSTRUCTION}]
    with pytest.raises(context_budget.ContextBudgetError):
        context_budget.ensure_prompt_fits(prompt, 2048, 48)
    prompt[1]["content"] = "The keeper reaches for"
    assert context_budget.ensure_prompt_fits(prompt, 2048, 48) == context_budget.estimate_messages(prompt)
