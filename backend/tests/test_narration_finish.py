"""Real HTTP→prompt→stream→storage tests with scripted, GPU-free model events."""
import asyncio
import copy
import json

import pytest

from app.adapters.base import ChatEvent
from tests.test_story import contents, new_adv, sse


@pytest.mark.parametrize("action", ["do", "say", "story", "continue"])
@pytest.mark.parametrize("budget", [16, 160, 250, 500])
def test_length_cutoff_gets_one_bounded_sentence_finish(client, fake, monkeypatch, action, budget):
    calls = []
    partial = "Beyond the gate, a lantern hangs above the"
    suffix = " empty road."

    async def events(messages, model, **options):
        calls.append((copy.deepcopy(messages), options))
        if len(calls) == 1:
            yield ChatEvent(text=partial)
            yield ChatEvent(done=True, finish_reason="length", output_tokens=budget)
        else:
            yield ChatEvent(text=suffix, done=True, finish_reason="stop", output_tokens=4)

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client, max_tokens=budget)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": action, "content": "Inspect the gate."}))
    assert len(calls) == 2, "A confirmed token cutoff must get one bounded finish attempt"
    assert [opts["max_tokens"] for _, opts in calls] == [budget, 48]
    # True continuation (prefill): the identical prompt plus the partial as a
    # trailing assistant message; no new user request that would start a reply.
    assert calls[1][0] == calls[0][0] + [{"role": "assistant", "content": partial}]
    assert "".join(e["text"] for e in result if e["type"] == "token") == partial + suffix
    assert contents(client, aid)[-1] == partial + suffix
    done = result[-1]
    assert done["max_tokens"] == budget
    assert done["output_tokens"] == budget + 4
    assert done["finish_reason"] == "stop"
    assert done["quality"] == {"status": "complete", "tail_issue": None}
    assert done["length_policy"] == {"target_tokens": budget, "finish_allowance_tokens": 48, "hard_limit_tokens": budget + 48}
    assert done["sentence_finish"]["attempted"] is True
    assert done["sentence_finish"]["status"] == "finished"
    assert done["generation_attempts"] == [
        {"phase": "narration", "max_tokens": budget, "finish_reason": "length", "output_tokens": budget},
        {"phase": "sentence_finish", "max_tokens": 48, "finish_reason": "stop", "output_tokens": 4},
    ]


def test_finish_stream_closes_at_first_observed_sentence_boundary(client, fake, monkeypatch):
    calls = []
    closed = []

    async def events(messages, model, **options):
        calls.append(options)
        try:
            if len(calls) == 1:
                yield ChatEvent(text="A lantern hangs above the")
                yield ChatEvent(done=True, finish_reason="length", output_tokens=160)
            else:
                yield ChatEvent(text=" road.")
                raise RuntimeError("Sentence finish consumed past the first boundary")
        finally:
            closed.append(len(calls))

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "continue"}))
    assert not [e for e in result if e["type"] == "error"]
    assert result[-1]["finish_reason"] == "sentence_boundary"
    assert result[-1]["quality"]["status"] == "complete"
    assert result[-1]["output_tokens"] is None, "Never invent provider counts for a backend-closed stream"
    assert result[-1]["generation_attempts"][0]["output_tokens"] == 160
    assert closed == [1, 2]
    assert contents(client, aid) == ["A lantern hangs above the road."]


def test_saved_partial_is_exactly_the_text_already_streamed(client, fake, monkeypatch):
    text = "\n  The lantern trembles beside the "

    async def events(*args, **options):
        yield ChatEvent(text=text)
        yield ChatEvent(done=True, finish_reason="stream_interrupted")

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "continue"}))
    assert "".join(e["text"] for e in result if e["type"] == "token") == text
    assert contents(client, aid) == [text], "Stop/error persistence must not silently edit visible output"


@pytest.mark.parametrize("ending", ["length", "max_tokens", "error", "eof", "unknown"])
def test_finish_never_retries_or_discards_an_unfinished_suffix(client, fake, monkeypatch, ending):
    calls = []
    partial, suffix = "The road bends toward the", " tower. Beyond it the"

    async def events(messages, model, **options):
        calls.append(options)
        if len(calls) == 1:
            yield ChatEvent(text=partial)
            yield ChatEvent(done=True, finish_reason="length", output_tokens=160)
        else:
            yield ChatEvent(text=suffix)
            if ending == "error":
                raise RuntimeError("Connection lost during sentence finish")
            if ending != "eof":
                yield ChatEvent(done=True, finish_reason=None if ending == "unknown" else ending,
                                output_tokens=48 if ending in {"length", "max_tokens"} else None)

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "continue"}))
    assert len(calls) == 2
    assert [c["max_tokens"] for c in calls] == [160, 48]
    assert contents(client, aid) == [partial + suffix], "Never trim a generated fragment to an earlier full stop"
    assert "".join(e["text"] for e in result if e["type"] == "token") == partial + suffix
    done = result[-1]
    assert done["quality"]["tail_issue"] == "unfinished_sentence"
    assert done["quality"]["status"] != "complete"
    assert done["sentence_finish"]["attempted"] is True
    if ending in {"error", "eof"}:
        assert done["sentence_finish"]["status"] == "interrupted"
    else:
        assert done["sentence_finish"]["status"] == "unfinished"


@pytest.mark.parametrize("ending", ["stop", "stream_interrupted", "error", None])
def test_no_finish_without_positive_length_evidence(client, fake, monkeypatch, ending):
    calls = []

    async def events(*args, **options):
        calls.append(options)
        yield ChatEvent(text="The lantern hangs above the")
        if ending == "error":
            raise RuntimeError("Offline transport failure")
        yield ChatEvent(done=True, finish_reason=ending, output_tokens=160)

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "continue"}))
    assert len(calls) == 1
    assert result[-1]["sentence_finish"]["attempted"] is False
    assert contents(client, aid) == ["The lantern hangs above the"]


@pytest.mark.parametrize("disconnect", [False, True])
def test_stop_during_stalled_finish_immediately_keeps_all_partial_text(client, fake, monkeypatch, disconnect):
    from app import generation
    calls, closed = [], []
    aid = new_adv(client)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})

    async def events(*args, **options):
        calls.append(options)
        try:
            if len(calls) == 1:
                yield ChatEvent(text="The road bends toward the")
                yield ChatEvent(done=True, finish_reason="length", output_tokens=160)
            else:
                yield ChatEvent(text=" old")
                await asyncio.Event().wait()
        finally:
            closed.append(len(calls))

    monkeypatch.setattr(fake, "chat_events", events)

    async def run():
        response = generation.stream_generation(aid, None, -1, [], "fake-model", .9, 160, 2048)
        stream = response.body_iterator
        received = []
        async with asyncio.timeout(1):
            while True:
                event = json.loads((await anext(stream)).split("data: ")[1])
                received.append(event)
                if event.get("text") == " old":
                    break
            if disconnect:
                await stream.aclose()
            else:
                assert generation.cancel(aid)
                async for raw in stream:
                    received.append(json.loads(raw.split("data: ")[1]))
            await asyncio.gather(*list(generation._tasks))
        return received

    received = client.portal.call(run)
    assert len(calls) == 2
    assert closed == [1, 2]
    assert contents(client, aid) == ["The road bends toward the old"]
    assert not generation.is_busy(aid)
    if not disconnect:
        assert received[-1]["stopped"] is True
        assert received[-1]["finish_reason"] == "cancelled"
        assert received[-1]["sentence_finish"]["status"] == "interrupted"
        assert received[-1]["generation_attempts"][-1]["finish_reason"] == "cancelled"



@pytest.mark.parametrize("partial,first,expected", [
    ("and somewhere above you", " hear a bell.", "and somewhere above you hear a bell."),   # prefill emits its space
    ("long shad", "ows on the wall.", "long shadows on the wall."),                         # cut-off word remainder
    ("Mara looks at Brother", "Ilan.", "Mara looks at Brother Ilan."),                       # fresh reply, new word
    ("She leans close and says", "\"Go.\"", "She leans close and says \"Go.\""),
    ("the bell, half-", "Drowned in silt.", "the bell, half-Drowned in silt."),               # no space after a hyphen
])
def test_finish_continuation_joins_words_without_gluing(client, fake, monkeypatch, partial, first, expected):
    calls = []

    async def events(messages, model, **options):
        calls.append(messages)
        if len(calls) == 1:
            yield ChatEvent(text=partial)
            yield ChatEvent(done=True, finish_reason="length", output_tokens=160)
        else:
            yield ChatEvent(text=first, done=True, finish_reason="stop", output_tokens=3)

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client, max_tokens=160)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "continue"}))
    assert "".join(e["text"] for e in result if e["type"] == "token") == expected
    assert contents(client, aid)[-1] == expected


def test_final_user_turn_carries_the_length_reminder(client, fake, monkeypatch):
    seen = []

    async def events(messages, model, **options):
        seen.append(messages)
        yield ChatEvent(text="The gate creaks open.", done=True, finish_reason="stop", output_tokens=5)

    monkeypatch.setattr(fake, "chat_events", events)
    aid = new_adv(client, max_tokens=160)
    client.patch(f"/api/adventures/{aid}", json={"track_state": False, "auto_summarize": False})
    sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "open the gate"}))
    last = seen[0][-1]
    assert last["role"] == "user" and last["content"].rstrip().endswith(
        "(Narrator: about 85 words this turn, ending on a complete sentence.)")
    assert "85 words" not in seen[0][0]["content"].split("Response budget")[0]
