"""Offline narration planning and the single-flight Kokoro CPU worker."""

import asyncio
import hashlib
from dataclasses import dataclass
import io
import json
import re
import subprocess
import time
import wave
from array import array
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from sys import byteorder
from threading import Event

PRESET = "Elder Storyteller"
MAX_CHARS = 320
# bm_lewis in the model's embedded speaker_names table (verified in the pinned
# fp32 kokoro-multi-lang-v1_0 metadata): a deep, expressive older British male.
# am_onyx (17) measured deeper but nearly monotone (~2 semitone pitch SD).
SPEAKER_ID = 27
SPEED = 0.9
THREADS = 4  # fp32 measured ~0.4x real time at 4 threads on an 8-core desktop CPU
ESPEAK_VOICE = "en-gb"  # British Kokoro voices expect misaki "b" phonemes
RUNTIME = "2.0.3"
PLAN_REV = "kokoro-multi-lang-v1_0-fp32:6"
MAX_SPEAKERS = 16
MAX_SPEAKER_NAME = 60
Assignments = tuple[tuple[str, str], ...]
_WAV_CACHE_BYTES = 8 * 1024 * 1024
_WAV_CACHE_ENTRIES = 64
_MAX_PHONEMES = 500  # v1.0 style embeddings are indexed by phoneme length
_PHONEME_PUNCT = re.compile(r'''(?<!\d)[,.]|[,.](?!\d)|[;:!?—–…"“”()]''')
# eSpeak NG en-gb IPA -> Kokoro/misaki British symbols (see the model's
# lexicon-gb-en.txt: home=hˈQm, hair=hˈɛː, day=dˈA, sure=ʃˈʊə). Length marks stay.
_IPA = {
    "əʊ": "Q", "eə": "ɛː", "aɪ": "I", "aʊ": "W", "dʒ": "ʤ", "eɪ": "A", "e": "ɛ",
    "oʊ": "Q", "tʃ": "ʧ", "ɔɪ": "Y", "ɚ": "ə", "r": "ɹ", "ɾ": "t", "ʔ": "t",
    "ɐ": "ə", "ʲ": "j", "\u0303": "", "\u0361": "", "\u200d": "",
}
_IPA_PATTERN = re.compile("|".join(map(re.escape, _IPA)))
# eSpeak NG en-us IPA -> Kokoro/misaki American symbols (lexicon-us-en.txt).
_IPA_US = {
    "aɪ": "I", "aʊ": "W", "dʒ": "ʤ", "eɪ": "A", "e": "A", "oʊ": "O", "tʃ": "ʧ", "ɔɪ": "Y", "ɚ": "əɹ", "r": "ɹ",
    "ɾ": "T", "ʔ": "t", "ɐ": "ə", "ʲ": "j", "ː": "", "\u0303": "", "\u0361": "", "\u200d": "",
}


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    description: str
    sid: int
    speed: float
    lang: str
    table: dict


PRESETS = {
    # bm_lewis: deep, expressive older British male (RC3 Elder Storyteller, unchanged).
    "elder": Preset("elder", "Elder Storyteller", "Deep, warm, weathered older male narrator", 27, 0.9, "en-gb", _IPA),
    # af_nicole (female): low (157 Hz median), soft, breathy delivery; chosen by the user.
    "velvet": Preset("velvet", "Velvet", "Warm, seductive, mature female narrator",
                     6, 0.95, "en-us", _IPA_US),
}
DEFAULT_PRESET = "elder"


def preset(key: str | None) -> Preset:
    return PRESETS.get(key or DEFAULT_PRESET, PRESETS[DEFAULT_PRESET])


_MARKDOWN = (
    (re.compile(r"\[([^\]\n]{1,200})\]\([^)\s]{1,500}\)"), r"\1"),  # [text](link) -> text
    (re.compile(r"<[^<>\n]{1,200}>"), " "),  # stray HTML tags
    (re.compile(r"(?m)^\s{0,3}(?:#{1,6}|>+|[-*+•]|\d{1,3}[.)])\s+"), ""),  # headings, quotes, list bullets
    (re.compile(r"(\*{1,3}|_{1,3}|~~|`{1,3})(?=\S)(.+?)(?<=\S)\1"), r"\2"),  # emphasis/code spans
    (re.compile(r"[*_~`#|]+"), " "),  # leftover formatting characters
)


def speakable(text: str) -> str:
    """Formatting the reader shows visually is never read aloud."""
    for pattern, replacement in _MARKDOWN:
        text = pattern.sub(replacement, text)
    return " ".join(text.split())


_DIALOGUE = re.compile(r'(“[^”]+”|"[^"\n]+")')
_VERB = r"said|asked|replied|answered|whispered|murmured|shouted|cried|added|called|warned|exclaimed"
# Prefer precision over coverage. Names are exact, and a cue must be local to
# this quote. The generic name capture also notices conflicting *unassigned*
# speakers; matching only names from the assignment list would miss them.
_NAME = r"[^\W_]+(?:[ ’'\-][^\W_]+)*"
_BOUNDARY = r"(?:^|[.!?]\s+|\n\s*)"
_LABEL = re.compile(rf"{_BOUNDARY}(?P<name>{_NAME}):\s*$")
_BEFORE_QUOTE = re.compile(rf"{_BOUNDARY}(?P<name>{_NAME}) (?:{_VERB}),\s*$")
_AFTER_QUOTE = re.compile(rf"^\s+(?:(?P<name>{_NAME}) (?:{_VERB})|(?:{_VERB}) (?P<inverted>{_NAME}))(?=[.!?](?:\s|$))")
_ROLE_LABELS = {"Player", "System"}
# Keep this list aligned with the saved status section vocabulary. Voice also
# drops an unfinished block, since it should never read machine-only tails.
_TECHNICAL = re.compile(
    r"(?is)<(stats|status|character_sheet|resources|inventory|equipment|skills|abilities|"
    r"quests?|objectives|progression|combat|achievements|notifications|effects|mechanics)\b[^<>\n]*>"
    r".*?(?:</\1\s*>|\Z)"
)
_FENCE = re.compile(r"(?m)^[ \t]{0,3}(?P<mark>`{3,}|~{3,})(?P<info>[^\n]*)$")


def valid_speaker_name(name: str) -> bool:
    return 0 < len(name) <= MAX_SPEAKER_NAME and re.fullmatch(_NAME, name) is not None


def speech_source(text: str) -> str:
    """Skip machine-only blocks before sentence splitting, not just their tags."""
    text = text.replace("\r\n", "\n")
    pieces = []
    start, fence = 0, ""
    for match in _FENCE.finditer(text):
        mark = match["mark"]
        if not fence:
            pieces.append(text[start:match.start()])
            fence = mark
        elif mark.startswith(fence) and not match["info"].strip():
            start, fence = match.end(), ""
    if not fence:
        pieces.append(text[start:])
    return _TECHNICAL.sub("\n\n", "\n\n".join(pieces))


def delivery_runs(text: str, base: float) -> list[tuple[str, float]]:
    """Narration and quoted dialogue as separate runs, so lines are voiced a
    little livelier than the surrounding narration (questions and
    exclamations a touch more)."""
    runs = []
    for part in _DIALOGUE.split(text):
        if not part.strip():
            continue
        if _DIALOGUE.fullmatch(part):
            lively = 1.06 if re.search(r"[!?]", part) else 1.03
            runs.append((part, round(base * lively, 3)))
        elif runs and not any(c.isalnum() for c in part):
            runs[-1] = (runs[-1][0] + part, runs[-1][1])
        else:
            runs.append((part, base))
    return runs or [(text, base)]


@dataclass(frozen=True)
class SpeechRun:
    text: str
    preset: str
    speed: float


def speaker_runs(text: str, fallback: str, assignments: Assignments = ()) -> list[SpeechRun]:
    chosen = preset(fallback)
    if not assignments:
        return [SpeechRun(part, chosen.key, speed) for part, speed in delivery_runs(speakable(text), chosen.speed)]

    # Strip markup, retaining line boundaries for script-style labels. Do not
    # use a previous quote's tag or guess from a nearby character mention.
    for pattern, replacement in _MARKDOWN:
        text = pattern.sub(replacement, text)
    speaker_map = dict(assignments)
    quotes = list(_DIALOGUE.finditer(text))
    runs: list[SpeechRun] = []

    def narration(span: str):
        span = " ".join(span.split())
        if any(c.isalnum() for c in span):
            runs.append(SpeechRun(span, chosen.key, chosen.speed))
        elif span and runs:
            last = runs[-1]
            runs[-1] = SpeechRun(last.text + span, last.preset, last.speed)

    end = 0
    for i, quote in enumerate(quotes):
        left = text[end:quote.start()]
        right = text[quote.end():quotes[i + 1].start() if i + 1 < len(quotes) else len(text)]
        label = _LABEL.search(left)
        prefix = label or _BEFORE_QUOTE.search(left)
        suffix = _AFTER_QUOTE.match(right)
        before = prefix["name"] if prefix else None
        after = (suffix["name"] or suffix["inverted"]) if suffix else None
        name = before or after
        matched = (name is not None and name in speaker_map and (not before or not after or before == after)
                   and (name not in _ROLE_LABELS or label is not None)
                   and not any(c in quote[0][1:-1] for c in '“”"'))
        spoken = preset(speaker_map[name]) if matched and name is not None else chosen
        if label and matched:
            left = left[:label.start("name")]
        narration(left)
        lively = 1.06 if re.search(r"[!?]", quote[0]) else 1.03
        runs.append(SpeechRun(quote[0], spoken.key, round(spoken.speed * lively, 3)))
        end = quote.end()
    narration(text[end:])
    return runs

_END = re.compile(r'''[.!?]+[”’"')\]}*_]*(?=\s|$)''')
_ABBREVIATION = re.compile(r"(?:\b(?:mr|mrs|ms|dr|st|prof|sr|jr|capt|gen|sgt|vs|etc)\.|\b(?:[a-z]\.)+)$", re.I)
_ATTRIBUTION = re.compile(
    rf"(?:(?:(?:[A-Z][\w’'-]*|the\s+\w+)\s+){{1,3}}(?i:{_VERB})|(?:{_VERB})\s+[A-Z][\w’'-]*)\b"
)
_QUOTES = re.compile(r'''[“”‘’"']''')
_ELISION = re.compile(r"(?:tis|twas|twere|twill|em|cause|til|round|neath|bout)\b", re.I)
_CHUNK_BREAK = re.compile(r'''\s+|(?<=[—–…])(?=[\w“‘"'])''')
_CLOSERS = '''”’"')]}*_'''
_DIALOGUE_MARK = re.compile(r'''[“”‘"]|(?<!\w)['’]|['’](?!\w)''')
_CLAUSE_START = re.compile(r"(?:and|but|or|as|while|when|though|because)\b", re.I)
_ALNUM = re.compile(r"[^\W_]")
_SPACE = re.compile(r"\s+")


def _split_long_sentence(sentence: str):
    start = 0
    while len(sentence) - start > MAX_CHARS:
        limit = start + MAX_CHARS
        word = pause = None
        for boundary in _CHUNK_BREAK.finditer(sentence, start, limit + 1):
            end = boundary.start()
            if end == start:
                continue
            word = end
            if end - start < MAX_CHARS // 2:
                continue  # don't take a tiny slice just because it has a pause
            left = sentence[start:end].rstrip(_CLOSERS)
            if left and left[-1] in ",;:—–…!?":
                pause = end
            elif left.endswith(".") and not _ABBREVIATION.search(left):
                pause = end
        end = pause or word or limit  # hard cut only if a token itself exceeds the cap
        yield sentence[start:end]
        start = end
        while sentence[start].isspace():
            start += 1
    yield sentence[start:]


def _budget(previous: str) -> int:
    """Packing cap for the chunk after ``previous``.

    The player has one WAV of lookahead. Two-thread Kokoro needed ~6.9 s to
    render 152 prose characters after a 52-character WAV with 3.4 s of audio.
    Give continuations modest room to grow, not twice the character count.
    This is a planning heuristic, not a deadline (phonemes and playback speed vary).
    """
    return min(MAX_CHARS, max(56, len(previous) * 11 // 10))


def _split_prose(sentence: str, limit: int):
    """Balance a completed prose sentence across WAVs without severing words."""
    start = 0
    last = next(i for i in range(len(sentence) - 1, -1, -1) if sentence[i].isalnum())
    while (remaining := len(sentence) - start) > limit:
        groups = (remaining + limit - 1) // limit
        target = start + remaining // groups
        # Both sides must contain speech, not just orphaned punctuation.
        first_word = _ALNUM.search(sentence, start)
        assert first_word is not None  # the preceding split was before the last spoken character
        first = first_word.end()

        # A clause boundary near the target is preferable to a mid-phrase pause.
        def score(boundary: re.Match[str]) -> int:
            end = boundary.start()
            left = sentence[start:end].rstrip(_CLOSERS)
            clause = left.endswith((",", ";", ":", "—", "–")) or _CLAUSE_START.match(sentence, boundary.end())
            return abs(end - target) - (8 if clause and end - start >= (target - start) * 3 // 4 else 0)

        boundary = min(_SPACE.finditer(sentence, first, min(start + limit + 1, last)), key=score, default=None)
        if boundary is None:
            # A single long word/name is exempt from the soft budget.
            boundary = _SPACE.search(sentence, first, last)
        if boundary is None:
            break
        yield from _split_long_sentence(sentence[start:boundary.start()])
        start = boundary.end()
    yield from _split_long_sentence(sentence[start:])


def split_chunks(text: str, *, interrupted: bool = False) -> tuple[str, ...]:
    """Plan audio only after a complete sentence, without crossing paragraphs.

    Even on interrupted turns, only the text after the last complete sentence
    is omitted. Check dialogue and attribution before splitting a long span.
    Keep the first sentence (or its first piece) on its own for earlier audio.
    """
    paragraphs = re.split(r"\n[^\S\n]*\n+", speech_source(text).strip())
    chunks: list[str] = []
    for paragraph in paragraphs:
        start = scanned = 0
        pending = ""
        quote: str | None = None
        paragraph = paragraph.strip()
        for match in _END.finditer(paragraph):
            end = match.end()
            for mark in _QUOTES.finditer(paragraph, scanned, end):
                c = mark[0]
                before = paragraph[mark.start() - 1] if mark.start() else " "
                after = paragraph[mark.end():mark.end() + 1]
                if c in "'’" and before.isalnum() and after.isalnum():
                    continue  # contractions, not dialogue delimiters
                if c in "'’" and not before.isalnum() and _ELISION.match(paragraph, mark.end()):
                    continue
                if c == quote:
                    quote = None
                elif quote is None and c in "“‘\"'" and not before.isalnum():
                    quote = {"“": "”", "‘": "’"}.get(c, c)
            scanned = end
            punct = match[0]
            if quote or (punct.startswith("..") and not any(c in punct for c in "!?")):
                continue
            if punct.startswith(".") and _ABBREVIATION.search(paragraph, start, match.start() + 1):
                continue
            if any(c in punct for c in '”’"\''):
                following = end
                while following < len(paragraph) and paragraph[following].isspace():
                    following += 1
                if following < len(paragraph) and (paragraph[following].islower()
                                                    or _ATTRIBUTION.match(paragraph, following)):
                    continue
            span = paragraph[start:end]
            sentence = span.strip()
            separator = span[:len(span) - len(span.lstrip())]
            start = end
            if not any(c.isalnum() for c in sentence):
                continue
            if pending and len(pending) + len(separator) + len(sentence) <= _budget(chunks[-1]):
                pending += separator + sentence
                continue
            if pending:
                chunks.append(pending)
                pending = ""
            budget = _budget(chunks[-1]) if chunks else MAX_CHARS
            if chunks and len(sentence) > budget and not _DIALOGUE_MARK.search(sentence):
                plain = " ".join(sentence.split())
                if speakable(sentence) == plain:  # do not sever markdown links, labels, or emphasis
                    chunks.extend(_split_prose(plain, budget))
                    continue
            if len(sentence) > MAX_CHARS:
                chunks.extend(_split_long_sentence(sentence))
            elif not chunks:
                chunks.append(sentence)
            else:
                # Keep quoted lines, attributions and formatted spans together
                # unless already over the hard synthesis limit.
                pending = sentence
        if pending:
            chunks.append(pending)
    return tuple(chunks)


def plan_version(aid: str, passage_id: str, text: str, interrupted: bool, voice: str = DEFAULT_PRESET,
                 assignments: Assignments = ()) -> str:
    chosen = preset(voice)
    payload = (PLAN_REV, RUNTIME, chosen.sid, chosen.speed, aid, passage_id, text, interrupted)
    if chosen.key != DEFAULT_PRESET:
        payload += (chosen.key,)
    if assignments:
        payload += (assignments,)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def smooth_edges(samples, rate: int, pause: float = 0.06, threshold: float = 0.004) -> list[float]:
    """Trim uneven leading/trailing silence, then add a fixed short lead-in with
    5 ms fades, so consecutive runs and chunks join without clicks or gaps."""
    values = list(samples)
    start = next((i for i, s in enumerate(values) if abs(s) > threshold), len(values))
    end = next((i for i in range(len(values) - 1, -1, -1) if abs(values[i]) > threshold), -1) + 1
    keep = int(rate * 0.03)
    values = values[max(0, start - keep):min(len(values), end + keep)]
    fade = min(int(rate * 0.005), len(values) // 2)
    for i in range(fade):
        gain = i / fade
        values[i] *= gain
        values[-1 - i] *= gain
    return [0.0] * int(rate * pause) + values


def wav_bytes(samples, sample_rate: int) -> bytes:
    pcm = array("h", (round(max(-1.0, min(1.0, s)) * 32767) for s in samples))
    if byteorder != "little":
        pcm.byteswap()
    if not pcm or sample_rate <= 0:
        raise VoiceUnavailable("Offline voice produced no audio.")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())
    return output.getvalue()


class VoiceUnavailable(Exception):
    pass


class VoiceCancelled(Exception):
    pass


def readiness(store_dir: Path) -> tuple[bool, str]:
    # The optional installer is never invoked from the running application.
    try:
        from . import voice_assets
    except ImportError:
        return False, "Offline voice assets are not installed."
    if not voice_assets.ready(store_dir):
        return False, "Offline voice assets are not installed."
    return _runtime_readiness(store_dir)


def phonemizer_root(store_dir: Path) -> Path:
    return store_dir / "voice" / "espeak-ng"


def _runtime_readiness(store_dir: Path) -> tuple[bool, str]:
    from importlib.metadata import PackageNotFoundError, version

    try:
        runtime_installed = (version("sherpa-onnx") == RUNTIME and version("sherpa-onnx-core") == RUNTIME)
    except PackageNotFoundError:
        runtime_installed = False
    if not runtime_installed:
        return False, f"Install the optional sherpa-onnx {RUNTIME} CPU runtime."
    root = phonemizer_root(store_dir)
    if not all((root / path).is_file() for path in (
        "espeak-ng.exe", "libespeak-ng.dll", "espeak-ng-data/en_dict", "espeak-ng-data/phontab",
    )):
        return False, "Install the offline eSpeak NG phonemizer."
    return True, "Offline voice is ready."


def _phonemes(executable: Path, text: str, cancel: Event, lang: str | None = None, table: dict | None = None) -> str:
    """Turn English clauses into Kokoro IPA; do not feed user text as CLI flags.

    eSpeak stdout omits clause punctuation, so keep prosody symbols from the
    source and transliterate only between them. All clauses of a chunk go to
    one eSpeak process (blank-line separated, one output paragraph each);
    if the output can't be matched up, each clause is phonemized on its own.
    """
    table = _IPA if table is None else table
    pattern = _IPA_PATTERN if table is _IPA else re.compile("|".join(map(re.escape, table)))
    deadline = time.monotonic() + 15
    args = [str(executable), f"--path={executable.parent}", "-q", "--ipa", "-b", "1", "-v", lang or ESPEAK_VOICE]

    def run(payload: str) -> str:
        if cancel.is_set():
            raise VoiceCancelled
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VoiceUnavailable("Offline phonemizer timed out.")
        try:
            result = subprocess.run(args, input=(payload + "\n").encode("utf-8"),
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                    timeout=min(remaining, 8))
        except (OSError, subprocess.SubprocessError):
            raise VoiceUnavailable("Offline phonemizer failed.") from None
        return result.stdout.decode("utf-8")

    def convert(raw: str, span: str) -> str:
        letters = " ".join(raw.split())
        letters = re.sub(r"\([a-z-]+\)", "", letters)  # eSpeak language-switch markers
        letters = re.sub(r"(\S)\u0329", r"ᵊ\1", pattern.sub(lambda m: table[m[0]], letters)).strip()
        if not letters:
            raise VoiceUnavailable("Offline phonemizer produced no speech.")
        return (" " if span[0].isspace() else "") + letters + (" " if span[-1].isspace() else "")

    def plain(span: str) -> str:
        # eSpeak interprets [[...]] as phoneme commands by default.
        return " ".join(span.replace("[", " ").replace("]", " ").split())

    pieces: list[str | tuple[str]] = []  # str = punctuation/space as is; (span,) = needs IPA
    cursor = 0
    for punct in _PHONEME_PUNCT.finditer(text):
        if punct[0] == "." and _ABBREVIATION.search(text[:punct.end()]) and text[punct.end():].strip():
            continue
        pieces.extend(((text[cursor:punct.start()],), "—" if punct[0] == "–" else punct[0]))
        cursor = punct.end()
    pieces.append((text[cursor:],))
    spans = [p[0] for p in pieces if isinstance(p, tuple) and any(c.isalnum() for c in p[0])]
    converted: dict[int, str] = {}
    if spans:
        outputs = [o for o in re.split(r"\r?\n[ \t]*\r?\n", run("\n\n".join(plain(s) for s in spans)).strip())]
        if len(outputs) == len(spans) and all(o.strip() for o in outputs):
            converted = {i: convert(o, s) for i, (o, s) in enumerate(zip(outputs, spans))}
        else:
            converted = {i: convert(run(plain(s)), s) for i, s in enumerate(spans)}
    out, index = [], 0
    for piece in pieces:
        if isinstance(piece, str):
            out.append(piece)
        elif any(c.isalnum() for c in piece[0]):
            out.append(converted[index])
            index += 1
        elif piece[0].isspace():
            out.append(" ")
    return "".join(out).strip()


def _load_synthesizer(store_dir: Path):
    import sherpa_onnx as sherpa

    from .voice_assets import model_root

    root = model_root(store_dir)
    executable = phonemizer_root(store_dir).resolve() / "espeak-ng.exe"
    config = sherpa.OfflineTtsConfig(model=sherpa.OfflineTtsModelConfig(
        kokoro=sherpa.OfflineTtsKokoroModelConfig(model=str(root / "model.onnx"),
                                                  voices=str(root / "voices.bin"),
                                                  tokens=str(root / "tokens.txt")),
        provider="cpu", num_threads=THREADS, debug=False), max_num_sentences=1)
    if not config.validate():
        raise VoiceUnavailable("The installed Kokoro voice configuration is invalid.")
    tts = sherpa.OfflineTts(config)
    if tts.num_speakers <= SPEAKER_ID:
        raise VoiceUnavailable("The installed Kokoro model does not contain the storyteller voice.")

    def synthesize(text: str, cancel: Event, voice: str = DEFAULT_PRESET, assignments: Assignments = ()) -> bytes:
        samples: list[float] = []
        rate = 0
        for run in speaker_runs(text, voice, assignments):
            if not any(c.isalnum() for c in run.text):
                continue
            chosen = preset(run.preset)
            if tts.num_speakers <= chosen.sid:
                raise VoiceUnavailable("The installed Kokoro model does not contain this voice.")
            phonemes = _phonemes(executable, run.text, cancel, chosen.lang, chosen.table)
            if cancel.is_set():
                raise VoiceCancelled
            if not 0 < len(phonemes) <= _MAX_PHONEMES:
                raise VoiceUnavailable("The voice chunk exceeded the Kokoro phoneme limit.")
            generation = sherpa.GenerationConfig()
            generation.sid = chosen.sid
            generation.speed = run.speed
            generation.phoneme_codepoints = [[ord(c) for c in phonemes]]
            # One bounded phoneme group maps to one non-preemptible ONNX call.
            # The worker owns it through completion; no NumPy callback needed.
            audio = tts.generate("", generation)
            if cancel.is_set():
                raise VoiceCancelled
            rate = audio.sample_rate
            samples.extend(smooth_edges(audio.samples, rate, pause=0.12 if samples else 0.04))
        if not samples:
            raise VoiceUnavailable("Offline voice produced no audio.")
        samples.extend([0.0] * int(rate * 0.08))  # even tail before the next chunk starts
        return wav_bytes(samples, rate)

    return synthesize


class VoiceService:
    """App-lifespan owner; exactly one submitted native job and a bounded wait list."""

    def __init__(self, store_dir: Path):
        self.store_dir = store_dir
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nexus-voice")
        self._job: asyncio.Future | None = None
        self._cancel: Event | None = None
        self._synth = None
        self._pending = 0
        self._closing = False
        # Saved passage WAVs only. No Ask text, files, browser caching or DB writes.
        self._cache: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._cache_bytes = 0

    def _remember(self, key: tuple[str, int], wav: bytes) -> None:
        if len(wav) > _WAV_CACHE_BYTES or key in self._cache:
            return
        self._cache[key] = wav
        self._cache_bytes += len(wav)
        while self._cache_bytes > _WAV_CACHE_BYTES or len(self._cache) > _WAV_CACHE_ENTRIES:
            _, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= len(evicted)

    def _render(self, text: str, cancel: Event, voice: str = DEFAULT_PRESET, assignments: Assignments = ()) -> bytes:
        if cancel.is_set():
            raise VoiceCancelled
        if self._synth is None:
            self._synth = _load_synthesizer(self.store_dir)
        if cancel.is_set():
            raise VoiceCancelled
        return self._synth(text, cancel, voice, assignments) if assignments else self._synth(text, cancel, voice)

    def _settled(self, job: asyncio.Future) -> None:
        # Consume failures even if a disconnected caller no longer awaits them.
        if not job.cancelled():
            job.exception()
        if self._job is job:
            self._job = self._cancel = None

    async def synthesize(self, text: str, disconnect: asyncio.Future, voice: str = DEFAULT_PRESET, *,
                         assignments: Assignments = (), cache_key: tuple[str, int] | None = None) -> bytes:
        if disconnect.done():
            raise VoiceCancelled
        if not 0 < len(text) <= MAX_CHARS:
            raise VoiceUnavailable("Invalid offline voice chunk length.")
        if self._closing or self._pending >= 5:
            raise VoiceUnavailable("Offline voice is busy. Try again shortly.")
        self._pending += 1
        cancel = None
        try:
            while True:
                if disconnect.done() or self._closing:
                    raise VoiceCancelled
                cached = self._cache.get(cache_key) if cache_key is not None else None
                if cached is not None or self._job is None or self._job.done():
                    break
                await asyncio.wait((self._job, disconnect), return_when=asyncio.FIRST_COMPLETED)
            ready, detail = readiness(self.store_dir)
            if not ready:
                raise VoiceUnavailable(detail)
            if cached is not None and cache_key is not None:
                self._cache.move_to_end(cache_key)
                return cached
            self._cancel = cancel = Event()
            loop = asyncio.get_running_loop()
            self._job = job = loop.run_in_executor(self._pool, self._render, text, cancel, voice, assignments)
            job.add_done_callback(self._settled)
            # Don't cancel the executor future. If Generate cannot stop inside an
            # ONNX call, retain ownership until native return.
            await asyncio.wait((job, disconnect), return_when=asyncio.FIRST_COMPLETED)
            if disconnect.done() or cancel.is_set():
                raise VoiceCancelled
            result = job.result()
            if cache_key is not None:
                self._remember(cache_key, result)
            return result
        finally:
            if cancel is not None:
                cancel.set()
            self._pending -= 1

    async def close(self) -> None:
        self._closing = True
        if self._cancel is not None:
            self._cancel.set()
        job = self._job
        cancelled = False
        while job is not None and not job.done():
            try:
                await asyncio.wait((job,))
            except asyncio.CancelledError:
                cancelled = True  # even forced lifespan cancellation must drain
        self._pool.shutdown(wait=True, cancel_futures=True)
        self._synth = None
        self._cache.clear()
        self._cache_bytes = 0
        if cancelled:
            raise asyncio.CancelledError
