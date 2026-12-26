"""SillyTavern-compatible character cards.

Reads:
  * PNG cards with the JSON in a tEXt/iTXt/zTXt chunk — keyword `ccv3`
    (Character Card V3, preferred when present) or `chara` (V2/V1) — base64.
  * JSON cards: V3 {"spec": "chara_card_v3", "data": {...}},
    V2 {"spec": "chara_card_v2", "data": {...}}, or V1 (flat fields).

Writes:
  * JSON: Character Card V2 (the most widely supported).
  * PNG: the character's portrait (or a generated placeholder) carrying both a
    `chara` (V2) and a `ccv3` (V3) chunk, the way SillyTavern itself saves.

Mapping to NEXUS characters:
  name, description, personality, scenario, first_mes → first_message,
  mes_example → example_dialogue, creator_notes, tags. Everything else
  (alternate greetings, system prompt, post-history instructions, creator,
  version, extensions, and the raw lorebook) goes in `card_extra` so an
  exported card carries it back out unchanged.
  The embedded lorebook (character_book) also becomes NEXUS world entries.

The card's own system_prompt / post_history_instructions (and depth prompt)
are kept and sent to the narrator as notes for portraying that character
(prompting.card_guidance); they are editable in the character editor.
"""

import base64
import json
import re
import struct
import zlib
from dataclasses import dataclass, field

from . import import_compatibility as compat

MAX_CARD_BYTES = 20 * 1024 * 1024  # PNG cards with big art
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_CHARX_BYTES = 200 * 1024 * 1024  # CHARX zips bundle expression art; only card.json + icon are read
PNG_SIG = b"\x89PNG\r\n\x1a\n"

# Card fields mapped to dedicated columns; the rest of `data` is preserved.
_MAPPED = {"name", "description", "personality", "scenario", "first_mes", "mes_example", "creator_notes", "tags",
           "character_book"}


class CardError(ValueError):
    pass


@dataclass
class ParsedCard:
    character: dict  # kwargs for models.Character (CHARACTER_FIELDS subset)
    world_entries: list[dict] = field(default_factory=list)  # kwargs for models.WorldEntry
    image_png: bytes | None = None  # the card art, when the card was a PNG
    spec: str = "v1"

    @property
    def compatibility(self) -> dict:
        """Structured import report, for callers which expose import diagnostics."""
        return self.character.get("card_extra", {}).get("import_compatibility", {})


# ---------------------------------------------------------------- PNG chunks


def _iter_chunks(png: bytes):
    if not png.startswith(PNG_SIG):
        raise CardError("Not a PNG file")
    pos = len(PNG_SIG)
    while pos + 8 <= len(png):
        (length,) = struct.unpack(">I", png[pos:pos + 4])
        ctype = png[pos + 4:pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        if data_end + 4 > len(png):
            raise CardError("Truncated PNG")
        yield ctype, png[data_start:data_end], pos, data_end + 4
        pos = data_end + 4
        if ctype == b"IEND":
            break


def _text_chunks(png: bytes) -> dict[str, str]:
    """keyword → text for tEXt / zTXt / iTXt chunks."""
    out: dict[str, str] = {}
    for ctype, data, _, _ in _iter_chunks(png):
        try:
            if ctype == b"tEXt":
                key, _, val = data.partition(b"\x00")
                out[key.decode("latin-1")] = val.decode("latin-1")
            elif ctype == b"zTXt":
                key, _, rest = data.partition(b"\x00")
                out[key.decode("latin-1")] = zlib.decompress(rest[1:]).decode("latin-1")
            elif ctype == b"iTXt":
                key, _, rest = data.partition(b"\x00")
                comp_flag, rest = rest[0], rest[2:]
                _lang, _, rest = rest.partition(b"\x00")
                _tkey, _, val = rest.partition(b"\x00")
                if comp_flag:
                    val = zlib.decompress(val)
                out[key.decode("latin-1")] = val.decode("utf-8")
        except (zlib.error, UnicodeDecodeError, IndexError):
            continue
    return out


def _chunk(ctype: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)


def embed_text_chunks(png: bytes, entries: dict[str, str]) -> bytes:
    """Return `png` with existing card chunks removed and `entries` written
    as tEXt chunks right after IHDR."""
    drop = {k.lower() for k in entries} | {"chara", "ccv3"}
    out = bytearray(PNG_SIG)
    for ctype, data, start, end in _iter_chunks(png):
        if ctype in (b"tEXt", b"zTXt", b"iTXt"):
            key = data.partition(b"\x00")[0].decode("latin-1", "replace").lower()
            if key in drop:
                continue
        out += png[start:end]
        if ctype == b"IHDR":
            for k, v in entries.items():
                out += _chunk(b"tEXt", k.encode("latin-1") + b"\x00" + v.encode("latin-1"))
    return bytes(out)


def placeholder_png(name: str, width: int = 400, height: int = 600) -> bytes:
    """A plain gradient PNG (no imaging library needed) for characters without
    a portrait. The hue is derived from the name so cards look distinct."""
    h = zlib.crc32(name.encode("utf-8")) & 0xFFFFFF
    base = ((h >> 16) & 0xFF, (h >> 8) & 0xFF, h & 0xFF)
    rows = bytearray()
    for y in range(height):
        t = y / max(1, height - 1)
        r, g, b = (int(c * (0.25 + 0.35 * (1 - t)) + 18 * t) for c in base)
        rows += b"\x00" + bytes((r, g, b)) * width
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + _chunk(b"IEND", b"")


# ---------------------------------------------------------------- parsing


def _decode_b64_json(text: str) -> dict:
    try:
        raw = base64.b64decode(text.strip(), validate=False)
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise CardError(f"Card data in the PNG isn't valid: {exc}") from exc


def _s(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    return str(v)


def _raw_book_entries(book: dict | None):
    if not isinstance(book, dict):
        return ()
    entries = book.get("entries")
    return entries.values() if isinstance(entries, dict) else (entries if isinstance(entries, list) else ())


def _uses_regex(entry: dict) -> bool:
    ext = entry.get("extensions")
    return any(obj.get(key) is True for obj in (entry, ext) if isinstance(obj, dict)
               for key in ("use_regex", "useRegex", "regex"))


def _book_entries(book: dict | None) -> list[dict]:
    out = []
    for e in _raw_book_entries(book):
        if not isinstance(e, dict) or _uses_regex(e):
            continue
        if e.get("enabled") is False or e.get("disable") is True:
            continue
        content = _s(e.get("content")).strip()
        if not content:
            continue
        keys = e.get("keys") or e.get("key") or []
        if isinstance(keys, str):
            keys = [keys]
        keys = [k.strip() for k in keys if isinstance(k, str) and k.strip()] if isinstance(keys, list) else []
        name = _s(e.get("name") or e.get("comment")).strip() or (keys[0] if keys else "Lore")
        out.append({
            "name": name[:200],
            "kind": "lore",
            "content": content,
            "keywords": ", ".join(keys)[:2000],
            "always_on": bool(e.get("constant")),
        })
    return out


def image_mime(blob: bytes | None) -> str | None:
    """MIME type of PNG/JPEG/WebP/GIF bytes, else None (card art may be any of these)."""
    if not blob:
        return None
    if blob.startswith(PNG_SIG):
        return "image/png"
    if blob[:3] == bytes((0xFF, 0xD8, 0xFF)):
        return "image/jpeg"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    if blob[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def lorebook_entries(book: dict | None) -> list[dict]:
    """World entries from a lorebook in any common shape: a V2/V3
    `character_book`, Chub's `embedded_lorebook`, or a SillyTavern World Info
    export (`{"entries": {"0": {...}}}`)."""
    return _book_entries(book)


def _looks_like_zip(content: bytes) -> bool:
    """A CHARX is a zip — sometimes appended to a JPEG cover ("JPEG-CHARX")."""
    if content[:2] == b"PK":
        return True
    if content[:3] == bytes((0xFF, 0xD8, 0xFF)):
        import io
        import zipfile

        return zipfile.is_zipfile(io.BytesIO(content))
    return False


def _parse_charx(content: bytes) -> "ParsedCard":
    """CHARX (RisuAI): a zip with card.json (V3) and assets referenced as
    `embeded://path` (sic) or `embedded://path`. An optional small module.risum
    is retained as opaque bytes; nothing is extracted to disk."""
    import io
    import zipfile

    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise CardError("Not a valid CHARX/zip file") from exc
    with zf:
        try:
            info = zf.getinfo("card.json")
        except KeyError as exc:
            raise CardError("This zip has no card.json — not a CHARX character") from exc
        if info.file_size > MAX_JSON_BYTES:
            raise CardError("card.json inside the CHARX is too large")
        try:
            obj = json.loads(zf.read(info).decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CardError(f"card.json inside the CHARX isn't valid JSON ({exc.__class__.__name__})") from exc
        module = compat.InertSections()
        try:
            info = zf.getinfo("module.risum")
        except KeyError:
            pass
        else:
            # Bounded before reading, accounting for base64 expansion.
            if 0 < info.file_size <= (compat.MAX_SECTION_BYTES - 64) * 3 // 4:
                try:
                    module.inert_sections["module.risum"] = {"base64": base64.b64encode(zf.read(info)).decode("ascii")}
                except (RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error):
                    module.omitted_sections.append("module.risum")
            elif info.file_size:
                module.omitted_sections.append("module.risum")
        data, version = _card_data(obj)
        assets = data.get("assets")
        assets = assets if isinstance(assets, list) else []
        icons = [a for a in assets if isinstance(a, dict) and a.get("type") == "icon"]
        icons.sort(key=lambda a: a.get("name") != "main")
        art = None
        for a in icons:
            uri = str(a.get("uri") or "")
            m = re.fullmatch(r"(?:embeded|embedded)://(.+)", uri)
            if not m:
                continue
            try:
                ii = zf.getinfo(m.group(1))
            except KeyError:
                continue
            if ii.file_size > MAX_CARD_BYTES:
                continue
            blob = zf.read(ii)
            if image_mime(blob):
                art = blob  # may be WebP/JPEG; export falls back to a placeholder PNG
                break
        card = _build_card(data, version, art=art, module=module)
        # Big asset lists (thousands of expression images) are not useful in NEXUS
        # and would bloat the database; keep a count instead.
        extra = card.character.get("card_extra") or {}
        if isinstance(extra.get("assets"), list):
            extra["assets_dropped"] = len(extra.pop("assets"))
        card.spec = card.spec + "+charx"
        return card


def _card_data(obj: dict) -> tuple[dict, str]:
    if not isinstance(obj, dict):
        raise CardError("Card JSON must be an object")
    spec = _s(obj.get("spec"))
    if spec in ("chara_card_v3", "chara_card_v2") and isinstance(obj.get("data"), dict):
        data = obj["data"]
        version = "v3" if spec == "chara_card_v3" else "v2"
    elif "name" in obj and ("description" in obj or "first_mes" in obj or "personality" in obj):
        data = obj  # V1: flat
        version = "v1"
    else:
        raise CardError("Not a character card (no chara_card_v2/v3 spec or V1 fields)")
    return data, version


def card_from_json(obj: dict) -> ParsedCard:
    return _build_card(*_card_data(obj))


def _build_card(data: dict, version: str, *, art: bytes | None = None,
                module: compat.InertSections | None = None) -> ParsedCard:
    name = _s(data.get("name")).strip()
    if not name:
        raise CardError("The card has no character name")
    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    extra = {k: v for k, v in data.items() if k not in _MAPPED and k not in compat.FIELDS and k != "import_compatibility"}
    ext = data.get("extensions")
    risu = ext.get("risuai") if isinstance(ext, dict) else None
    found = compat.from_sections(compat.FIELDS, {"": data, "extensions.": ext, "extensions.risuai.": risu})
    previous = data.get("import_compatibility")
    # Native card export may carry prior inert data. Ignore its claimed findings.
    archived = previous.get("inert_sections") if isinstance(previous, dict) else None
    sections = compat.bounded_sections(compat.CARD_PATHS, found, module or compat.InertSections(),
                                      compat.InertSections(inert_sections=archived if isinstance(archived, dict) else {}))
    # Keep unrelated extension metadata unchanged. Recognised unsupported
    # sections live only in the bounded report, not in active extension slots.
    if isinstance(ext, dict):
        extra["extensions"] = {k: v for k, v in ext.items() if k not in compat.FIELDS}
        if isinstance(risu, dict):
            extra["extensions"]["risuai"] = {k: v for k, v in risu.items() if k not in compat.FIELDS}
    else:
        extra.pop("extensions", None)
    if data.get("character_book"):
        extra["character_book"] = data["character_book"]
    extra["source_spec"] = version
    personality = _s(data.get("personality"))
    speech = ""
    nexus_ext = (data.get("extensions") or {}).get("nexus") if isinstance(data.get("extensions"), dict) else None
    if isinstance(nexus_ext, dict) and _s(nexus_ext.get("speech_style")).strip():
        # Card exported by NEXUS: restore the field and drop the copy we folded into personality.
        speech = _s(nexus_ext["speech_style"])
        suffix = f"Speech style: {speech}"
        if personality.endswith(suffix):
            personality = personality[: -len(suffix)].rstrip("\n")
    character = {
        "name": name[:200],
        "description": _s(data.get("description")),
        "personality": personality,
        "speech_style": speech,
        "is_player": False,
        "scenario": _s(data.get("scenario")),
        "first_message": _s(data.get("first_mes")),
        "example_dialogue": _s(data.get("mes_example")),
        "creator_notes": _s(data.get("creator_notes")),
        "tags": ", ".join(_s(t).strip() for t in tags if _s(t).strip())[:1000],
        "card_extra": extra,
    }
    book = data.get("character_book")
    world = _book_entries(book)
    issues = [compat.finding("character", "supported", "Character fields are available to import.")]
    if character["first_message"].strip() or extra.get("alternate_greetings"):
        issues.append(compat.finding("greetings", "supported", "Greetings are available as opening text."))
    if world:
        issues.append(compat.finding("lorebook", "translated", f"{len(world)} enabled lore entries map to NEXUS World entries. "
                                     "Only primary literal keywords and always-on entries are mapped; source activation rules are not."))
    regex_lore = sum(isinstance(e, dict) and _uses_regex(e) for e in _raw_book_entries(book))
    if regex_lore:
        issues.append(compat.finding("regex_lore", "unsupported", f"{regex_lore} regex lore entries kept in the original lorebook only; "
                                     "they are not activated as World entries."))
    assets = data.get("assets")
    if isinstance(assets, list) and assets:
        partial = not art or module is None or len(assets) != 1
        issues.append(compat.finding("assets", "partial" if partial else "supported",
                                     "Only the main embedded icon is supported; other asset references are not loaded."
                                     if partial else "Main embedded icon available as a cover."))
    elif art:
        issues.append(compat.finding("assets", "supported", "Card image available as a cover."))
    extra["import_compatibility"] = compat.report(sections, issues + compat.section_findings(sections, compat.CARD_PATHS))
    return ParsedCard(character=character, world_entries=world, image_png=art, spec=version)


def parse_card(content: bytes, filename: str = "") -> ParsedCard:
    if _looks_like_zip(content):
        if len(content) > MAX_CHARX_BYTES:
            raise CardError("CHARX file is too large (200 MB max)")
        return _parse_charx(content)
    if len(content) > MAX_CARD_BYTES:
        raise CardError("File is too large for a character card (20 MB max)")
    if content.startswith(PNG_SIG):
        chunks = {k.lower(): v for k, v in _text_chunks(content).items()}
        raw = chunks.get("ccv3") or chunks.get("chara")
        if not raw:
            raise CardError("This PNG has no character card data in it")
        return _build_card(*_card_data(_decode_b64_json(raw)), art=content)
    if len(content) > MAX_JSON_BYTES:
        raise CardError("Card JSON is too large (4 MB max)")
    try:
        obj = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CardError(f"Not a PNG or JSON character card ({exc.__class__.__name__})") from exc
    return card_from_json(obj)


# ---------------------------------------------------------------- writing


def card_v2(ch) -> tuple[dict, dict]:
    """(Character Card V2 dict, leftover extra keys) for a models.Character."""
    extra = dict(ch.card_extra or {})
    extra.pop("source_spec", None)
    book = extra.pop("character_book", None)
    data = {
        "name": ch.name,
        "description": ch.description,
        "personality": ch.personality,
        "scenario": ch.scenario,
        "first_mes": ch.first_message,
        "mes_example": ch.example_dialogue,
        "creator_notes": ch.creator_notes,
        "system_prompt": extra.pop("system_prompt", ""),
        "post_history_instructions": extra.pop("post_history_instructions", ""),
        "alternate_greetings": extra.pop("alternate_greetings", []),
        "tags": [t.strip() for t in (ch.tags or "").split(",") if t.strip()],
        "creator": extra.pop("creator", ""),
        "character_version": extra.pop("character_version", ""),
        "extensions": extra.pop("extensions", {}) or {},
    }
    if ch.speech_style.strip():
        # NEXUS-only field: keep it visible to other apps too.
        data["extensions"] = {**data["extensions"], "nexus": {"speech_style": ch.speech_style}}
        if "Speech style:" not in data["personality"]:
            data["personality"] = (data["personality"] + "\n" if data["personality"] else "") + f"Speech style: {ch.speech_style}"
    if book:
        data["character_book"] = book
    # V3-only keys we preserved (group_only_greetings, assets, nickname...) stay in V3 output only.
    return {"spec": "chara_card_v2", "spec_version": "2.0", "data": data}, extra


def card_v3(v2: dict, v3_extra: dict) -> dict:
    data = dict(v2["data"])
    data.setdefault("group_only_greetings", [])
    data.update({k: v for k, v in v3_extra.items() if k not in data})
    return {"spec": "chara_card_v3", "spec_version": "3.0", "data": data}


def export_json(ch) -> bytes:
    v2, _ = card_v2(ch)
    return json.dumps(v2, ensure_ascii=False, indent=2).encode("utf-8")


def export_png(ch, base_png: bytes | None) -> bytes:
    v2, extra = card_v2(ch)
    v3 = card_v3(v2, extra)
    png = base_png if base_png and base_png.startswith(PNG_SIG) else placeholder_png(ch.name)
    b64 = lambda obj: base64.b64encode(json.dumps(obj, ensure_ascii=False).encode("utf-8")).decode("ascii")  # noqa: E731
    return embed_text_chunks(png, {"chara": b64(v2), "ccv3": b64(v3)})


# ---------------------------------------------------------------- macros

_MACRO_RE = re.compile(r"\{\{\s*(char|user)\s*\}\}|<(BOT|USER)>", re.IGNORECASE)


def fill_macros(text: str, char: str, user: str) -> str:
    """Replace SillyTavern placeholders: {{char}}, {{user}}, <BOT>, <USER>.
    When `user` is the pronoun "you" it is capitalised at sentence starts."""
    if not text or ("{{" not in text and "<" not in text):
        return text

    def sub(m: re.Match) -> str:
        which = (m.group(1) or m.group(2)).lower()
        if which in ("char", "bot"):
            return char
        if user == "you":
            before = text[: m.start()].rstrip(" \t*_")
            if not before or before[-1] in ".!?\n\"“":
                return "You"
        return user

    return _MACRO_RE.sub(sub, text)


def safe_filename(name: str, ext: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9 _.-]+", "", name).strip().replace(" ", "_")[:60] or "character"
    return f"{stem}.{ext}"
