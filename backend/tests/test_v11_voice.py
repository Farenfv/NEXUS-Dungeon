"""v1.1 voice: presets, formatting never read aloud, dialogue delivery, Ask/preview audio."""
import io
import wave

from app import voice


def test_markdown_and_formatting_are_not_spoken():
    assert voice.speakable("**Bold** and *soft* _words_ with `code` and [a link](http://x.y).") == \
        "Bold and soft words with code and a link."
    assert voice.speakable("## Heading\n- first point\n> quoted\n1. numbered") == "Heading first point quoted numbered"
    assert voice.speakable("She ~~never~~ sighs * loudly #tag") == "She never sighs loudly tag"


def test_dialogue_is_voiced_separately_and_a_little_livelier():
    runs = voice.delivery_runs('The door opens. “You came back?” she asks. “Good.”', 0.9)
    assert runs == [("The door opens. ", 0.9), ("“You came back?”", 0.954), (" she asks. ", 0.9), ("“Good.”", 0.927)]
    assert voice.delivery_runs("No dialogue here.", 0.92) == [("No dialogue here.", 0.92)]


def test_status_and_code_blocks_do_not_hide_surrounding_prose_or_leak():
    text = ('The door closed.\r\n<character_sheet>\r\nHP: 14.\r\n</character_sheet>\r\n'
            'A candle flickered.\n```json\nFake speech.\n````\nThe room fell quiet.\n'
            '<notifications>Unfinished machine detail.')
    assert voice.split_chunks(text) == ('The door closed.', 'A candle flickered.', 'The room fell quiet.')


def test_only_exact_local_speaker_tags_are_used():
    cast = (('Mara', 'velvet'), ('Player', 'velvet'))
    cases = [
        ('Mara said, “Go.”', 'velvet'), ('“Are you sure?” Mara asked.', 'velvet'),
        ('“Are you sure?” asked Mara.', 'velvet'), ('Player: “I can go.”', 'velvet'),
        ('“Go,” she said.', 'elder'), ('“Go,” Mara’s brother said.', 'elder'),
        ('“Go,” Mara replied after Orin.', 'elder'), ('“Go,” Player said.', 'elder'),
        ('Mara said, “Go,” she asked.', 'elder'), ('mara: “Go.”', 'elder'),
        ('Mara said, “Go where he said “wait”.”', 'elder'),
    ]
    for text, key in cases:
        assert next(run.preset for run in voice.speaker_runs(text, 'elder', cast) if run.text.startswith('“')) == key


def test_presets_and_plan_versions():
    assert set(voice.PRESETS) == {"elder", "velvet"}
    assert voice.preset(None).name == "Elder Storyteller" and voice.preset("nope").key == "elder"
    elder = voice.plan_version("a", "p", "Text.", False)
    assert voice.plan_version("a", "p", "Text.", False, "elder") == elder
    assert voice.plan_version("a", "p", "Text.", False, "velvet") != elder


def test_edges_are_trimmed_and_faded():
    rate = 1000
    samples = [0.0] * 500 + [0.5] * 200 + [0.0] * 500
    out = voice.smooth_edges(samples, rate, pause=0.1)
    assert out[:100] == [0.0] * 100  # fixed lead-in
    body = out[100:]
    assert len(body) == 200 + 2 * 30  # 30 ms of the original silence kept on each side
    assert max(abs(s) for s in body[:5]) == 0.0


def _wav(text, cancel, preset="elder"):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        w.writeframes(b"\x01\x00" * 2400)
    _wav.spoken.append((text, preset))
    return out.getvalue()


def test_text_and_preview_audio_use_the_selected_preset(client, monkeypatch):
    _wav.spoken = []
    monkeypatch.setattr(voice, "readiness", lambda _: (True, "Ready"))
    monkeypatch.setattr(voice, "_load_synthesizer", lambda _: _wav)
    presets = client.get("/api/voice/presets").json()
    assert [p["key"] for p in presets] == ["elder", "velvet"] and presets[0]["selected"]
    assert client.put("/api/settings", json={"voice_preset": "velvet"}).status_code == 200
    plan = client.post("/api/voice/text", json={"text": "**Her shirt is red.** That is established."}).json()
    assert plan["chunks"] == 2
    r = client.post(f"/api/voice/text/0?version={plan['version']}", json={"text": "**Her shirt is red.** That is established."})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert _wav.spoken[-1] == ("Her shirt is red.", "velvet")
    stale = client.post("/api/voice/text/0?version=old", json={"text": "**Her shirt is red.** That is established."})
    assert stale.status_code == 409
    assert client.get("/api/voice/preview/elder").json()["chunks"] >= 1
    assert client.get("/api/voice/preview/elder/0").status_code == 200 and _wav.spoken[-1][1] == "elder"
    assert client.get("/api/voice/preview/nope/0").status_code == 404
    assert client.get("/api/voice/status").json()["preset"] == "Velvet"
    client.put("/api/settings", json={"voice_preset": "elder"})


def test_opt_in_speaker_plan_uses_saved_content_and_falls_back_when_uncertain(client, monkeypatch):
    from app.db import SessionLocal
    from app.models import Adventure, Message
    from uuid import uuid4

    aid, pid, sibling = (uuid4().hex for _ in range(3))
    text = ('Mara said, “Open the gate, Vhaeryn.”\n\n“Really?” asked Mara.\n\n'
            '“I will,” she whispered.\n\nMara said, “Stay here,” Orin replied.\n\n'
            'Player: “I’ll wait.”\n\n<stats>\nHP: 10.\n</stats>\n\n'
            'System: “Checkpoint reached.”\n\nMara said, “Unfinished words')

    async def save():
        async with SessionLocal() as session:
            session.add(Adventure(id=aid, head_id=pid))
            await session.flush()
            session.add_all([Message(id=pid, adventure_id=aid, role="ai", content=text),
                             Message(id=sibling, adventure_id=aid, role="ai", content="A different branch.")])
            await session.commit()

    client.portal.call(save)
    spoken = []

    def synth(chunk, cancel, key, assignments=()):
        spoken.extend(voice.speaker_runs(chunk, key, assignments))
        return voice.wav_bytes([0.4, -0.4], 24000)

    monkeypatch.setattr(voice, "readiness", lambda _: (True, "Ready"))
    monkeypatch.setattr(voice, "_load_synthesizer", lambda _: synth)
    path = f"/api/adventures/{aid}/voice/{pid}"
    cast = f"{path}/cast"
    body = {"speakers": {"Mara": "velvet", "Player": "velvet", "System": "velvet"}}
    manifest = client.post(cast, json=body)
    assert manifest.status_code == 200
    manifest = manifest.json()
    assert not spoken
    assert client.get(path).json()["version"] != manifest["version"]
    assert client.post(cast, json={"speakers": {"Mara": "no-such-voice"}}).status_code == 422
    assert client.post(cast, json={**body, "text": "Do not speak this."}).status_code == 422
    assert client.post(cast, json={"speakers": dict(reversed(list(body['speakers'].items())))}).json() == manifest
    assert client.post(cast, json={"speakers": {"Mara": "elder"}}).json()["version"] != manifest["version"]
    assert client.post(cast + "/0", params={"version": manifest["version"]},
                       json={"speakers": {"Mara": "elder"}}).status_code == 409
    assert client.post(cast.replace(pid, sibling), json=body).status_code == 404
    for index in range(manifest["chunks"]):
        assert client.post(f"{cast}/{index}", params={"version": manifest["version"]}, json=body).status_code == 200
    lines = {run.text.strip(): run.preset for run in spoken}
    assert lines['“Open the gate, Vhaeryn.”'] == lines['“Really?”'] == 'velvet'
    assert lines['“I’ll wait.”'] == lines['“Checkpoint reached.”'] == 'velvet'
    assert lines['“I will,”'] == lines['“Stay here,”'] == 'elder'
    assert all('HP' not in line and 'Unfinished' not in line and line not in {'Player:', 'System:'} for line in lines)
    before = len(spoken)
    assert client.post(cast + '/0', params={"version": manifest["version"]}, json=body).status_code == 200
    assert len(spoken) == before
    assert client.put('/api/settings', json={'voice_preset': 'velvet'}).status_code == 200
    assert client.post(cast + '/0', params={"version": manifest["version"]}, json=body).status_code == 409
    assert client.put('/api/settings', json={'voice_preset': 'elder'}).status_code == 200


def test_presets_use_a_male_elder_and_a_female_velvet():
    # Kokoro v1.0 multi-lang speaker ids: 27 = bm_lewis (male), 6 = af_nicole (female).
    assert (voice.PRESETS["elder"].sid, voice.PRESETS["elder"].name) == (27, "Elder Storyteller")
    assert (voice.PRESETS["velvet"].sid, voice.PRESETS["velvet"].name) == (6, "Velvet")
