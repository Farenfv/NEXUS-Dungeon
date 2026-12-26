"""Offline narration regressions; no model or image generation."""
import asyncio
import json

import httpx
import pytest

from app.adapters.ollama_adapter import OllamaAdapter


def test_ollama_preserves_terminal_reason_and_token_count(monkeypatch):
    adapter = OllamaAdapter()
    payloads = []

    async def post(client, payload):
        payloads.append(payload)
        return httpx.Response(200, content='\n'.join(json.dumps(c) for c in [
            {"message": {"content": "The door opens. You say"}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "length", "eval_count": 150},
        ]))

    monkeypatch.setattr(adapter, "_post", post)

    async def run():
        assert hasattr(adapter, "chat_events"), "Narration needs per-request terminal metadata"
        return [e async for e in adapter.chat_events([], "test", max_tokens=150)]

    events = asyncio.run(run())
    assert ''.join(e.text for e in events) == "The door opens. You say"
    assert events[-1].done is True
    assert events[-1].finish_reason == "length"
    assert events[-1].output_tokens == 150
    assert len(payloads) == 1
    assert payloads[0]["options"]["num_predict"] == 150
    assert "stop" not in payloads[0]["options"]


@pytest.mark.parametrize("budget,target", [(150, 80), (160, 85), (250, 135), (350, 190), (500, 275)])
@pytest.mark.parametrize("action", ["do", "say", "story", "continue"])
def test_budget_guidance_preserves_turn_and_player_agency(budget, target, action):
    from app.models import Adventure, Message
    from app.prompting import build_messages, format_user_turn

    adv = Adventure(mode="adventure", system_prompt="", plot_essentials="", authors_note="", max_tokens=budget)
    content = "Open the ancient gate."
    recent = [Message(role="user", action_type=action, content=content)] if action != "continue" else []
    messages = build_messages(adv, recent, [], [])
    guidance = messages[0]["content"]
    assert f"{budget} tokens" in guidance
    assert f"{target} words" in guidance
    assert "complete sentence" in guidance
    assert "Never invent the player's" in guidance
    assert "You say" in guidance
    if recent:
        assert format_user_turn(action, content, for_narrator=True) in messages[-1]["content"]
        if action == "do":
            assert messages[-1]["content"].startswith("> Attempt: You open the ancient gate.")
    else:
        assert messages[-1]["content"].startswith("Begin the story.")
    # The per-turn reminder repeats the same soft target on the final user turn.
    assert messages[-1]["content"].endswith(f"(Narrator: about {target} words this turn, ending on a complete sentence.)")


@pytest.mark.parametrize("text,reason,count,status,tail", [
    ("The door opens. You say", "length", 150, "truncated", "dangling_player_cue"),
    ("The door opens. You say", "stop", 30, "incomplete", "dangling_player_cue"),
    ("Behind the door, something waits…", "stop", 30, "complete", None),
    ('The guard whispers, "Wait—"', "stop", 30, "complete", None),
    ("The door opens.", "length", 150, "truncated", None),
    ("The door opens.", "stream_interrupted", None, "interrupted", None),
    ("The door opens.", None, None, "unknown", None),
    ("The key falls into", "stop", 30, "incomplete", "unfinished_sentence"),
])
def test_done_quality_preserves_text_without_extra_generation(client, fake, monkeypatch, text, reason, count, status, tail):
    from app.adapters.base import ChatEvent
    from tests.test_story import new_adv, sse, contents
    calls = []

    async def events(*args, **kwargs):
        calls.append(kwargs)
        yield ChatEvent(text=text)
        yield ChatEvent(done=True, finish_reason=reason, output_tokens=count)

    monkeypatch.setattr(fake, "chat_events", events)
    adv = new_adv(client)
    client.patch(f"/api/adventures/{adv}", json={"max_tokens": 150, "track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "continue"}))[-1]
    assert "quality" in result, "Done must expose why narration ended"
    assert result["quality"]["status"] == status
    assert result["quality"]["tail_issue"] == tail
    assert result["finish_reason"] == reason
    assert result["output_tokens"] == count
    assert result["max_tokens"] == 150
    assert result["stopped"] is False
    assert contents(client, adv)[-1] == text
    assert len(calls) == 1


def test_stop_cancels_stalled_stream_and_saves_partial(client, fake, monkeypatch):
    from app import generation
    from tests.test_story import new_adv, contents
    adv = new_adv(client)
    client.patch(f"/api/adventures/{adv}", json={"track_state": False, "auto_summarize": False})
    closed = []

    async def stalled(*args, **kwargs):
        try:
            yield "The lantern flickers. You say"
            await asyncio.Event().wait()  # no next token ever arrives
        finally:
            closed.append(True)

    monkeypatch.setattr(fake, "chat_stream", stalled)

    async def run():
        response = generation.stream_generation(adv, None, 0, [], "test", 0.9, 150, 2048)
        events = response.body_iterator
        first = await anext(events)
        assert "lantern" in first
        assert generation.cancel(adv)
        rest = []
        try:
            async with asyncio.timeout(1):
                async for event in events:
                    rest.append(json.loads(event.split("data: ")[1]))
        finally:
            # Keep a failing regression from leaving an orphan in the test loop.
            for task in list(generation._tasks):
                if not task.done():
                    task.cancel()
            await asyncio.gather(*generation._tasks, return_exceptions=True)
            generation._active.pop(adv, None)
        return rest[-1]

    done = client.portal.call(run)
    assert closed == [True]
    assert done["quality"]["status"] == "interrupted"
    assert done["finish_reason"] == "cancelled"
    assert done["stopped"] is True
    assert contents(client, adv)[-1] == "The lantern flickers. You say"


@pytest.mark.parametrize("disconnect", [False, True])
def test_cancel_while_waiting_for_gpu_never_dispatches(client, fake, disconnect):
    from app import generation
    from app.gpu import gpu
    from tests.test_story import new_adv, contents
    adv = new_adv(client)

    async def run():
        async with gpu.exclusive("offline test"):
            response = generation.stream_generation(adv, None, 0, [], "test", 0.9, 150, 2048)
            events = response.body_iterator
            first = await anext(events)
            assert 'Waiting for' in first
            if disconnect:
                await events.aclose()
            else:
                generation.cancel(adv)
                async with asyncio.timeout(1):
                    async for event in events:
                        pass
            async with asyncio.timeout(1):
                await asyncio.gather(*list(generation._tasks))
        assert not generation.is_busy(adv)

    client.portal.call(run)
    assert fake.calls == []
    assert contents(client, adv) == []


def test_disconnected_stream_closes_backend_and_saves_partial(client, fake, monkeypatch):
    from app import generation
    from tests.test_story import new_adv, contents
    adv = new_adv(client)
    client.patch(f"/api/adventures/{adv}", json={"track_state": False, "auto_summarize": False})
    closed = []

    async def stalled(*args, **kwargs):
        try:
            yield "A shadow moves."
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(fake, "chat_stream", stalled)

    async def run():
        response = generation.stream_generation(adv, None, 0, [], "test", 0.9, 150, 2048)
        events = response.body_iterator
        await anext(events)
        await events.aclose()
        async with asyncio.timeout(1):
            await asyncio.gather(*list(generation._tasks))
        assert not generation.is_busy(adv)

    client.portal.call(run)
    assert closed == [True]
    assert contents(client, adv) == ["A shadow moves."]


@pytest.mark.parametrize("chunks,reason", [
    ([{"message": {"content": "Wait…"}}], "stream_interrupted"),
    ([{"message": {"content": "Wait…"}, "done": True, "done_reason": "stop"}], "stop"),
])
def test_ollama_eof_and_text_only_compatibility(monkeypatch, chunks, reason):
    adapter = OllamaAdapter()
    responses = []

    async def post(client, payload):
        response = httpx.Response(200, content='\n'.join(json.dumps(c) for c in chunks))
        responses.append(response)
        return response

    monkeypatch.setattr(adapter, "_post", post)

    async def run():
        events = [e async for e in adapter.chat_events([], "test")]
        assert events[-1].finish_reason == reason
        assert ''.join(e.text for e in events) == "Wait…"
        assert ''.join([t async for t in adapter.chat_stream([], "test")]) == "Wait…"

    asyncio.run(run())
    assert all(r.is_closed for r in responses)


def test_backend_error_preserves_partial_and_reports_interruption(client, fake, monkeypatch):
    from tests.test_story import new_adv, sse, contents

    async def broken(*args, **kwargs):
        yield "The bridge shakes."
        raise RuntimeError("Connection lost")

    monkeypatch.setattr(fake, "chat_stream", broken)
    adv = new_adv(client)
    client.patch(f"/api/adventures/{adv}", json={"track_state": False, "auto_summarize": False})
    events = sse(client.post(f"/api/adventures/{adv}/actions", json={"action_type": "continue"}))
    assert events[-2] == {"type": "error", "message": "Connection lost"}
    assert events[-1]["quality"]["status"] == "interrupted"
    assert events[-1]["finish_reason"] == "error"
    assert contents(client, adv) == ["The bridge shakes."]


def test_benchmark_dry_run_is_offline_and_covers_budgets_and_actions():
    import subprocess
    import sys
    result = subprocess.run([sys.executable, "-m", "tests.narration_benchmark", "--dry-run", "--compare-baseline"],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    plan = json.loads(result.stdout)
    assert plan["generation_executed"] is False
    assert len(plan["cases"]) == 32
    assert {c["max_tokens"] for c in plan["cases"]} == {150, 250, 350, 500}
    assert {c["action"] for c in plan["cases"]} == {"do", "say", "story", "continue"}
    assert {c["variant"] for c in plan["cases"]} == {"baseline", "length_aware"}
