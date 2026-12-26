import asyncio
import io
import wave
from threading import Event
from uuid import uuid4

import pytest

from app.db import SessionLocal
from app.models import Adventure, Message, Turn


@pytest.fixture
def voice_story(client):
    aid, opening, user, active, alternate, foreign = (str(uuid4()) for _ in range(6))

    async def save():
        async with SessionLocal() as session:
            session.add_all([Adventure(id=aid, head_id=active), Adventure(id=foreign)])
            await session.flush()
            session.add_all([
                Message(id=opening, adventure_id=aid, role="ai", action_type="opening",
                        content="The castle stood silent.\n\n“Come in,” the guard said."),
                Message(id=user, adventure_id=aid, role="user", parent_id=opening, content="I enter."),
                Message(id=active, adventure_id=aid, role="ai", parent_id=user,
                        content="The fire went out. She turned around."),
                Message(id=alternate, adventure_id=aid, role="ai", parent_id=user, content="A hidden branch."),
            ])
            await session.flush()
            session.add(Turn(adventure_id=aid, owner="test", operation="continue", payload_hash="test",
                             status="stopped", message_id=active, partial_text="The fire went out. She turned around.",
                             result={"stopped": True, "finish_reason": "cancelled"}))
            await session.commit()

    client.portal.call(save)
    return aid, opening, user, active, alternate, foreign


def test_status_reports_missing_assets_without_loading(client, monkeypatch):
    from app import voice

    monkeypatch.setattr(voice, "_load_synthesizer", lambda _: pytest.fail("Status must not load the model"))
    response = client.get("/api/voice/status")
    assert response.status_code == 200
    assert response.json() == {"ready": False, "preset": "Elder Storyteller", "preset_key": "elder",
                               "detail": "Offline voice assets are not installed."}


def test_saved_voice_plan_and_wav(client, voice_story, monkeypatch):
    from app import voice

    spoken = []

    def synthesize(text, cancelled, preset="elder"):
        spoken.append(text)
        return voice.wav_bytes([0.25, -0.25], 24000)

    monkeypatch.setattr(voice, "readiness", lambda _: (True, "Ready"))
    monkeypatch.setattr(voice, "_load_synthesizer", lambda _: synthesize)
    aid, opening, user, active, alternate, foreign = voice_story
    path = f"/api/adventures/{aid}/voice/{opening}"
    assert client.get("/api/voice/status").json()["ready"] is True
    plan = client.get(path).json()
    assert plan["chunks"] == 2
    assert not spoken
    response = client.get(f"{path}/0", params={"version": plan["version"], "text": "Do not speak this."})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["cache-control"] == "no-store"
    with wave.open(io.BytesIO(response.content)) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes()) == (1, 2, 24000, 2)
    assert spoken == ["The castle stood silent."]
    replay = client.get(f"{path}/0", params={"version": plan["version"]})
    assert replay.status_code == 200 and replay.content == response.content
    assert spoken == ["The castle stood silent."]  # rendered once, not just equal fake bytes
    assert client.get(f"{path}/2", params={"version": plan["version"]}).status_code == 404
    assert client.get(f"{path}/0").status_code == 422
    assert client.post(path, json={"text": "Arbitrary input."}).status_code == 405
    for unavailable in (user, alternate, "missing"):
        invalid = f"/api/adventures/{aid}/voice/{unavailable}"
        assert client.get(invalid).status_code == 404
        assert client.get(f"{invalid}/0", params={"version": plan["version"]}).status_code == 404
    assert client.get(f"/api/adventures/{foreign}/voice/{opening}").status_code == 404

    stopped = f"/api/adventures/{aid}/voice/{active}"
    saved = client.get(stopped).json()
    assert saved["chunks"] == 2
    for index in range(saved["chunks"]):
        assert client.get(f"{stopped}/{index}", params={"version": saved["version"]}).status_code == 200
    assert spoken[-2:] == ["The fire went out.", "She turned around."]

    assert client.patch(f"/api/adventures/{aid}/messages/{active}",
                        json={"content": "The candle burned. She closed the book."}).status_code == 200
    edited = client.get(stopped).json()
    assert edited["version"] != saved["version"]
    assert client.get(f"{stopped}/0", params={"version": saved["version"]}).status_code == 409
    assert client.get(f"{stopped}/1", params={"version": edited["version"]}).status_code == 200
    assert spoken[-1] == "She closed the book."

    async def switch():
        async with SessionLocal() as session:
            adv = await session.get(Adventure, aid)
            adv.head_id = alternate
            await session.commit()

    client.portal.call(switch)
    assert client.get(f"{stopped}/0", params={"version": edited["version"]}).status_code == 404
    assert client.get(path).json() == plan  # shared ancestor didn't change


def test_missing_model_blocks_audio_but_not_saved_plan(client, voice_story):
    aid, opening, *_ = voice_story
    path = f"/api/adventures/{aid}/voice/{opening}"
    plan = client.get(path).json()
    assert plan["chunks"] == 2
    response = client.get(f"{path}/0", params={"version": plan["version"]})
    assert response.status_code == 503
    assert "not installed" in response.json()["detail"]


def test_chunks_keep_attribution_paragraphs_and_complete_sentences():
    from app.voice import split_chunks

    assert split_chunks('“Wait!” Martha whispered. Dr. Reed waited. The clock read 3.14.\n\n'
                        '“Yes. We must go.” The hall was cold. A figure with') == (
        '“Wait!” Martha whispered.', 'Dr. Reed waited. The clock read 3.14.', '“Yes. We must go.” The hall was cold.',
    )
    assert split_chunks('Look… toward the east. She said, “Move. We can still') == ('Look… toward the east.',)
    assert split_chunks('One completed thought. Then the rain began…') == ('One completed thought.',)


def test_short_opening_does_not_prefetch_a_whole_long_prose_sentence():
    from app.voice import split_chunks

    first = "Mara raises the lantern and steps onto the old pier."
    second = ("Beyond the low tide, long ribbons of pale light slip across the quiet water "
              "as the keeper closes the gate and turns toward the small houses on the hill.")
    assert (len(first), len(second)) == (52, 152)
    chunks = split_chunks(f"{first}\n\n{second} An unfinished tail", interrupted=True)
    assert chunks[0] == first  # don't move first audible speech later
    assert 2 < len(chunks) <= 5
    assert max(map(len, chunks[1:])) <= 60
    assert " ".join(chunks[1:]) == second


def test_prose_split_does_not_emit_a_punctuation_only_wav():
    from app.voice import speakable, split_chunks

    second = "Across the quiet water, the keeper closes the gate" + " " * 70 + "."
    chunks = split_chunks(f"A bell rang.\n\n{second}")
    assert all(any(char.isalnum() for char in chunk) for chunk in chunks)
    assert " ".join(map(speakable, chunks[1:])) == speakable(second)


@pytest.mark.parametrize("attribution", [
    'Mara said, “{speech}”',
    '“{speech}” Mara said.',
    'Mara: “{speech}”',
])
def test_continuation_budget_keeps_complete_dialogue_and_local_speaker_cue(attribution):
    from app.voice import speaker_runs, split_chunks

    speech = ("We followed the old road to the lighthouse. The keeper closed the gate before the tide rose.")
    line = attribution.format(speech=speech)
    chunks = split_chunks(f"The bell rang.\n\n{line} An unfinished tail", interrupted=True)
    assert chunks == ("The bell rang.", line)
    runs = speaker_runs(chunks[1], "elder", (("Mara", "velvet"),))
    assert [(run.text, run.preset) for run in runs if run.text.startswith('“')] == [(f'“{speech}”', "velvet")]


@pytest.mark.parametrize("pause, separator", [(";", " "), ("—", "")])
def test_long_quoted_sentence_splits_at_pause_after_it_is_complete(pause, separator):
    from app.voice import MAX_CHARS, split_chunks

    first = ('“Listen. We followed the river beside the old northern wall until the fog lifted '
             'and we could see all the way across the valley to the lanterns the watchmen had '
             'hung from the highest branches' + pause)
    last = ('those lights made the whole hillside look as if it were covered in tiny stars '
            'that had fallen down from the sky and come to rest there for the winter,” the guard said.')
    answer = f"{first}{separator}{last}"
    assert len(answer) > MAX_CHARS
    assert split_chunks(f"A bell rang. {answer}\n\nThe rain fell.") == ("A bell rang.", first, last, "The rain fell.")
    assert split_chunks(answer, interrupted=True) == (first, last)
    assert split_chunks(f"A bell rang. {first}{separator}those lights made", interrupted=True) == ("A bell rang.",)


def test_long_sentence_without_pauses_splits_at_words_without_loss():
    from app.voice import MAX_CHARS, split_chunks

    sentence = ('The messenger carried a packet of letters from the scattered hill towns to the last '
                'house on the coast where an old friend of her family kept a room above the kitchen '
                'for travelers who arrived after dark from the far side of the long ridge that sheltered '
                'the village from the winds that came down from the mountains every winter.')
    chunks = split_chunks(f"{sentence} She took a lantern and")
    assert len(sentence) > MAX_CHARS
    assert len(chunks) > 1
    assert all(0 < len(chunk) <= MAX_CHARS for chunk in chunks)
    assert " ".join(chunks) == sentence


def test_interrupted_keeps_complete_sentences_and_omits_unfinished_tail():
    from app.voice import split_chunks

    assert split_chunks('The road bent sharply.', interrupted=True) == ('The road bent sharply.',)
    assert split_chunks('The road bent sharply', interrupted=True) == ()
    assert split_chunks('The road bent sharply. The wind howled', interrupted=True) == ('The road bent sharply.',)
    assert split_chunks('The road bent sharply. “Hurry!” Martha whispered', interrupted=True) == ('The road bent sharply.',)


def test_elisions_and_decimal_boundaries_are_not_quote_or_sentence_breaks():
    from app.voice import split_chunks

    assert split_chunks("’Twas cold that night. The ponies' bells rang. 'Tis time.") == (
        "’Twas cold that night.", "The ponies' bells rang. 'Tis time.",
    )


def test_already_disconnected_request_skips_even_the_story_read(client, monkeypatch):
    from app.main import app
    from app.routers import voice as route

    async def forbidden(*args):
        pytest.fail("A disconnected request must not look up story text")

    monkeypatch.setattr(route, "_saved_plan", forbidden)

    async def run():
        send_messages = []

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            send_messages.append(message)

        await app({"type": "http", "method": "GET", "path": "/api/adventures/a/voice/p/0",
                   "query_string": b"version=abc", "headers": [], "app": app}, receive, send)
        assert send_messages[0]["status"] == 499

    client.portal.call(run)


def test_cancelled_jobs_drain_before_next_run_and_shutdown(tmp_path, monkeypatch):
    from app import voice

    started, saw_cancel, unwind = Event(), Event(), Event()
    calls = []

    def native(text, cancel, preset="elder"):
        calls.append(text)
        if text in {"first", "last"}:
            started.set()
            assert cancel.wait(2)
            saw_cancel.set()
            assert unwind.wait(2)
        return b"wav"

    monkeypatch.setattr(voice, "readiness", lambda _: (True, "Ready"))
    monkeypatch.setattr(voice, "_load_synthesizer", lambda _: native)

    async def run():
        service = voice.VoiceService(tmp_path)
        loop = asyncio.get_running_loop()
        first_end, queued_end, next_end = (loop.create_future() for _ in range(3))
        first = asyncio.create_task(service.synthesize("first", first_end))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            queued = asyncio.create_task(service.synthesize("cancel while queued", queued_end))
            next_job = asyncio.create_task(service.synthesize("next", next_end))
            await asyncio.sleep(0)
            queued_end.set_result(None)
            first_end.set_result(None)
            for task in (queued, first):
                with pytest.raises(voice.VoiceCancelled):
                    await asyncio.wait_for(task, 2)
            assert await asyncio.to_thread(saw_cancel.wait, 2)
            assert not next_job.done()
            assert calls == ["first"]
            unwind.set()
            assert await asyncio.wait_for(next_job, 2) == b"wav"

            for flag in (started, saw_cancel, unwind):
                flag.clear()
            last = asyncio.create_task(service.synthesize("last", loop.create_future()))
            assert await asyncio.to_thread(started.wait, 2)
            closing = asyncio.create_task(service.close())
            assert await asyncio.to_thread(saw_cancel.wait, 2)
            assert not closing.done()
            unwind.set()
            await asyncio.wait_for(closing, 2)
            with pytest.raises(voice.VoiceCancelled):
                await last
            assert calls == ["first", "next", "last"]
        finally:
            unwind.set()
            await service.close()

    asyncio.run(run())


def test_external_ipa_retains_english_prosody_and_unknown_names(tmp_path, monkeypatch):
    from app import voice
    from subprocess import CompletedProcess

    submitted = []
    table = {"Vhaeryn waited": "vˈeəɹɪn wˈeɪtɪd", "he said": "hiː sˈed ɐɡˈəʊ"}

    def cli(args, *, input, **kwargs):
        text = input.decode().strip()
        submitted.append((args, text))
        return CompletedProcess(args, 0, "\r\n\r\n".join(table[s] for s in text.split("\n\n")).encode())

    monkeypatch.setattr(voice.subprocess, "run", cli)
    executable = tmp_path / "espeak-ng.exe"
    ipa = voice._phonemes(executable, '“Vhaeryn waited,” he said.', Event())
    assert ipa == '“vˈɛːɹɪn wˈAtɪd,” hiː sˈɛd əɡˈQ.'
    assert [text for _, text in submitted] == ["Vhaeryn waited\n\nhe said"]  # one eSpeak process per chunk
    assert all(args[0] == str(executable) and voice.ESPEAK_VOICE == "en-gb" and "en-gb" in args for args, _ in submitted)


def test_phonemizer_falls_back_to_one_clause_at_a_time(tmp_path, monkeypatch):
    from app import voice
    from subprocess import CompletedProcess

    calls = []

    def cli(args, *, input, **kwargs):
        text = input.decode().strip()
        calls.append(text)
        if "\n\n" in text:
            return CompletedProcess(args, 0, "merged output only".encode())
        return CompletedProcess(args, 0, {"one": "wˈʌn", "two": "tˈuː"}[text].encode())

    monkeypatch.setattr(voice.subprocess, "run", cli)
    assert voice._phonemes(tmp_path / "e.exe", "one, two.", Event()) == "wˈʌn, tˈuː."
    assert calls == ["one\n\ntwo", "one", "two"]
