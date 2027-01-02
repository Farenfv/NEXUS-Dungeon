"""AI Dungeon Scenario Import Wizard (backend).

Turns files the user is entitled to use into a reusable NEXUS scenario:

* AI Dungeon's own exports: Story Cards JSON (documented format), the
  "Download Adventure" .zip (text backup — layout not documented, parsed
  heuristically), and the user's own adventure/scenario JSON exports (e.g.
  AIDungeon_Exporter folders or scenario-exporter userscripts).
* Creator-distributed packages (`nexus-aid-package`, see
  docs/AIDUNGEON_PACKAGE.md) whose manifest says external use is allowed.
* Text pasted by the user in the wizard.

Nothing here talks to AI Dungeon or Latitude. Scripts found in imports are
*detected and described, never executed* (no JS engine is used anywhere).

Flow: POST /aidungeon/parse (one file at a time, merged into the current
draft) -> the UI shows/edit everything -> POST /aidungeon/save (needs an
authorization choice) -> optional Import & Play.
"""

from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import aidungeon, cards, import_compatibility as compat
from .import_compatibility import Issue
from .db import get_session
from .discover import _now
from .models import Adventure, DiscoverMark, Scenario
from .prompting import DEFAULT_SYSTEM_PROMPTS
from .schemas import AdventureOut, ScenarioOut, StartScenario
from .transfer import COVER_DIR, _read_upload, cover_path, import_bundle, with_cover

router = APIRouter(prefix="/aidungeon")

MAX_FILE = 100 * 1024 * 1024
MAX_MEMBERS = 2000
MAX_TEXT = 5 * 1024 * 1024
PACKAGE_FORMAT = "nexus-aid-package"
SCRIPT_FIELDS = ("gameCodeSharedLibrary", "gameCodeOnInput", "gameCodeOnModelContext", "gameCodeOnOutput")
SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs", ".lua")
_PLACEHOLDER = re.compile(r"\$\{([^{}]{1,120})\}")
_AID_URL = re.compile(r"^https://(play\.)?aidungeon\.(com|io)/(scenario|adventure)/([A-Za-z0-9_-]{3,40})(/[^\s?#]*)?([?#].*)?$")


# ---------------------------------------------------------------- draft model


class StoryCard(BaseModel):
    title: str = ""
    type: str = ""
    keys: str = ""
    value: str = ""
    description: str = ""  # AI Dungeon "notes" — shown to the player, never sent to the AI
    use_for_character_creation: bool = False
    include: bool = True


class Option(BaseModel):
    title: str = ""
    prompt: str = ""


class ScriptInfo(BaseModel):
    name: str
    size: int
    features: list[str] = []


class Draft(BaseModel):
    title: str = ""
    description: str = ""
    opening: str = ""
    plot_essentials: str = ""
    authors_note: str = ""
    instructions: str = ""
    tags: str = ""
    content_rating: str = ""  # AI Dungeon rating as found (Everyone/Teen/Mature/Unrated)
    third_person: bool = False
    story_cards: list[StoryCard] = []
    options: list[Option] = []
    scripts: list[ScriptInfo] = []
    issues: list[Issue] = []
    compatibility: compat.InertSections = Field(default_factory=compat.InertSections)
    history: list[dict] = []  # adventure turns: {"role", "action_type", "content"}
    creator: str = ""
    source_url: str = ""
    license: str = ""
    permission_note: str = ""
    external_use: bool | None = None  # from a creator package manifest
    cover_b64: str | None = None
    files: list[str] = []
    ignored_fields: list[str] = []

    @property
    def placeholders(self) -> list[str]:
        return find_placeholders(self)


def find_placeholders(d: Draft) -> list[str]:
    texts = [d.opening, d.plot_essentials, d.authors_note, d.instructions]
    texts += [o.prompt for o in d.options]
    texts += [c.value + " " + c.title + " " + c.keys for c in d.story_cards if c.include]
    seen: list[str] = []
    for t in texts:
        for m in _PLACEHOLDER.finditer(t or ""):
            inner = m.group(1).strip()
            if inner and inner not in seen:
                seen.append(inner)
    return seen


def fill_placeholders(text: str, values: dict[str, str]) -> str:
    """Replace ${...} with the player's answers. Unanswered name questions
    become {{user}} (filled with the player character's name, or "you");
    other unanswered questions are left visible in brackets."""
    def sub(m: re.Match) -> str:
        inner = m.group(1).strip()
        v = (values.get(inner) or "").strip()
        if v:
            return v
        if re.search(r"\bname\b", inner, re.I):
            return "{{user}}"
        return f"[{inner}]"

    return _PLACEHOLDER.sub(sub, text or "")


# ---------------------------------------------------------------- script / mechanics detection

_FEATURES = [
    (r"Math\.random|\bd20\b|\broll\b|dice", "random rolls / dice"),
    (r"addStoryCard|updateStoryCard|removeStoryCard|storyCards", "creates or edits story cards"),
    (r"state\.memory|memory\.context|memory\.authorsNote|frontMemory", "rewrites memory / author's note"),
    (r"\bhistory\b|info\.actionCount", "reads the story history"),
    (r"state\.message|\bmessage\b\s*=", "shows on-screen messages"),
    (r"\bstate\.[A-Za-z_]+\s*=", "tracks custom stats/state"),
    (r"\btext\s*=|return\s*\{\s*text", "rewrites input or output text"),
    (r"\bstop\s*:\s*true|stop\s*=\s*true", "can stop the AI from responding"),
    (r"fetch\(|XMLHttpRequest|import\(", "tries network access"),
]


def describe_script(code: str) -> list[str]:
    # Static token hints only; never use imported text as a regex pattern.
    return [label for pat, label in _FEATURES if re.search(pat, code[:32768])]


def _script_infos(obj: dict, prefix: str = "") -> list[ScriptInfo]:
    out = []
    for f in SCRIPT_FIELDS:
        code = obj.get(f)
        if isinstance(code, str) and code.strip():
            out.append(ScriptInfo(name=prefix + f, size=len(code), features=describe_script(code)))
    raw = obj.get("scripts")
    if isinstance(raw, list):
        for i, entry in enumerate(raw[:50]):
            if isinstance(entry, str) and entry.strip():
                out.append(ScriptInfo(name=f"{prefix}script {i + 1}", size=len(entry), features=describe_script(entry)))
            elif isinstance(entry, dict):
                texts = [v for k, v in entry.items() if k not in ("title", "name") and isinstance(v, str)]
                title = _s(entry.get("title") or entry.get("name"))[:200] or f"script {i + 1}"
                out.append(ScriptInfo(name=prefix + title, size=sum(map(len, texts)),
                                      features=describe_script("\n".join(v[:4096] for v in texts[:8]))))
    elif isinstance(raw, dict):
        for hook in ("sharedLibrary", "onInput", "onModelContext", "onOutput", *SCRIPT_FIELDS):
            code = raw.get(hook)
            if isinstance(code, str) and code.strip():
                out.append(ScriptInfo(name=f"{prefix}scripts.{hook}", size=len(code), features=describe_script(code)))
    elif isinstance(raw, str) and raw.strip():
        out.append(ScriptInfo(name=f"{prefix}scripts", size=len(raw), features=describe_script(raw)))
    return out


def _issues(d: Draft) -> list[Issue]:
    out: list[Issue] = []
    text_fields = [label for label, value in (("Opening", d.opening), ("Plot Essentials", d.plot_essentials),
                   ("Author’s Note", d.authors_note), ("cover image", d.cover_b64)) if value and value.strip()]
    if text_fields:
        out.append(compat.finding("text_and_cover", "supported", "Available to import: " + ", ".join(text_fields) + "."))
    if d.instructions.strip():
        out.append(compat.finding("instructions", "translated", "AI instructions map to NEXUS narrator instructions."))
    if any(c.include and c.value.strip() for c in d.story_cards):
        out.append(compat.finding("story_cards", "translated",
                                  "Selected story cards map to Characters or World entries with literal keywords."))
    if d.history:
        out.append(compat.finding("story_history", "translated", "Story turns can be imported as a single NEXUS branch."))
    out.extend(compat.section_findings(d.compatibility, compat.AID_PATHS))
    if d.scripts:
        hints = sorted({f for s in d.scripts for f in s.features if f in {label for _, label in _FEATURES}})
        out.append(compat.finding("scripts", "unsupported", (
            f"{len(d.scripts)} script(s) found. NEXUS never runs scenario scripts. "
            + (f"Text hints: {', '.join(hints)} (not a behavior analysis). " if hints else "")
            + "Nothing is converted to NEXUS Mechanics automatically.")))
    if d.options:
        out.append(compat.finding("options", "partial", (
            f"Multiple-choice scenario with {len(d.options)} options. The saved scenario uses only the selected opening.")))
    if any(c.use_for_character_creation for c in d.story_cards):
        out.append(compat.finding("character_creator", "partial", (
            "Some story cards were meant for AI Dungeon's Character Creator. NEXUS can import them as ordinary cards; "
            "use the player customization form for your character's details.")))
    ph = find_placeholders(d)
    if ph:
        out.append(Issue(code="placeholders", message=f"{len(ph)} placeholder(s) will be asked when you play: "
                                                       + ", ".join("${" + p + "}" for p in ph[:6])))
    if d.third_person:
        out.append(Issue(code="third_person", message=(
            "Written for third-person play. NEXUS narrates in second person unless your instructions say "
            "otherwise — set your character's name when you play.")))
    if d.content_rating.lower() in ("mature", "unrated"):
        out.append(Issue(code="rating", message=(
            f"Rated {d.content_rating} on AI Dungeon. Source ratings are kept as metadata; NEXUS does not "
            "apply rating-based content limits.")))
    if d.ignored_fields:
        out.append(Issue(code="ignored", message="Not used by NEXUS: " + ", ".join(sorted(set(d.ignored_fields))[:12])))
    return out


# ---------------------------------------------------------------- parsing

_KNOWN_SCENARIO = {"title", "description", "prompt", "memory", "plotEssentials", "authorsNote", "storyCards", "tags", "nsfw",
                   "contentRating", "thirdPerson", "image", "options", "instructions", "state", "details", "actions",
                   "createdAt", "editedAt", "publishedAt", "id", "shortId", "publicId", "user", "type", "nexus",
                   "actionCount", "actionWindow", "__typename", "allowComments", "unlisted", "published", "uploadId",
                   "parentScenarioId", "deletedAt", *SCRIPT_FIELDS, *compat.AID_FIELDS, "scripts", "contentType", "scenarioId"}


def _s(v) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _cards_from(raw) -> list[StoryCard]:
    out = []
    for c in raw or []:
        if not isinstance(c, dict) or c.get("deletedAt"):
            continue
        value = _s(c.get("value") or c.get("entry")).strip()
        keys = c.get("keys")
        keys = ", ".join(_s(k).strip() for k in keys) if isinstance(keys, list) else _s(keys).strip()
        if not value and not keys:
            continue
        out.append(StoryCard(title=_s(c.get("title")).strip()[:200], type=_s(c.get("type")).strip()[:40], keys=keys[:2000],
                             value=value, description=_s(c.get("description")).strip(),
                             use_for_character_creation=bool(c.get("useForCharacterCreation"))))
    return out


def _from_scenario_obj(obj: dict, name: str) -> Draft:
    nexus = obj.get("nexus") if isinstance(obj.get("nexus"), dict) else {}
    user = obj.get("user") if isinstance(obj.get("user"), dict) else {}
    tags = obj.get("tags")
    text = aidungeon._text_fields(obj)
    d = Draft(
        title=_s(obj.get("title")).strip()[:300], description=_s(obj.get("description")).strip(),
        opening=text["opening"], plot_essentials=text["plot_essentials"],
        authors_note=text["authors_note"], instructions=text["instructions"],
        tags=", ".join(_s(t) for t in tags) if isinstance(tags, list) else _s(tags),
        content_rating=_s(obj.get("contentRating")) or ("Mature" if obj.get("nsfw") else ""),
        third_person=bool(obj.get("thirdPerson")), story_cards=_cards_from(obj.get("storyCards")),
        options=[Option(title=_s(o.get("title")).strip(), prompt=_s(o.get("prompt")).strip())
                 for o in obj.get("options") or [] if isinstance(o, dict) and not o.get("deletedAt")],
        scripts=_script_infos(obj) + [script for key in ("state", "details") if isinstance(obj.get(key), dict)
                                     for script in _script_infos(obj[key], key + ".")], files=[name],
        compatibility=compat.aid_sections(obj),
        creator=_s(nexus.get("creator") or user.get("username")),
        source_url=_s(nexus.get("source_url")), license=_s(nexus.get("license")),
        permission_note=_s(nexus.get("permission_note")),
        external_use=nexus.get("external_use") if isinstance(nexus.get("external_use"), bool) else None,
        ignored_fields=[k for k in obj if k not in _KNOWN_SCENARIO],
    )
    short = _s(obj.get("shortId"))
    if not d.source_url and re.fullmatch(r"[A-Za-z0-9_-]{3,40}", short):
        kind = "adventure" if isinstance(obj.get("actions") or obj.get("actionWindow"), list) else "scenario"
        d.source_url = f"https://play.aidungeon.com/{kind}/{short}"
    actions = obj.get("actions") if isinstance(obj.get("actions"), list) else obj.get("actionWindow")
    if isinstance(actions, list):
        if obj.get("actionWindow") and not obj.get("actions"):
            actions = list(reversed(actions))  # actionWindow is newest-first
        bundle = aidungeon.adventure_bundle({**obj, "actions": actions})
        d.history = [{"role": m["role"], "action_type": m["action_type"], "content": m["content"]} for m in bundle["messages"]]
        if not d.opening and d.history and d.history[0]["role"] == "ai":
            d.opening = d.history[0]["content"]
    return d


def _parse_story_text(text: str) -> list[dict]:
    """A plain-text story (AI Dungeon "Download Adventure", exporter Raw.txt):
    lines starting with '>' or [DO]/[SAY]/[STORY] are the player's; the rest is narration."""
    turns: list[dict] = []
    buf: list[str] = []

    def flush():
        t = aidungeon.clean_narration("\n".join(buf), first=not turns)
        if t:
            turns.append({"role": "ai", "action_type": "opening" if not turns else "continue", "content": t})
        buf.clear()

    for line in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^\s*(?:>\s*|\[(DO|SAY|STORY)\]\s*)(.*)$", line)
        if m and m.group(2).strip():
            flush()
            kind = (m.group(1) or "DO").lower()
            action, content = aidungeon._player_turn(kind, m.group(2))
            if kind == "say" and action == "do":  # "[SAY] Hello?" — bare dialogue, no "You say"
                action, content = "say", m.group(2).strip().strip('"“”')
            elif kind == "do":  # '> You say "Where am I?"' is dialogue, not an action
                action, content = aidungeon.normalize_player_turn(action, content)
            if content.strip():
                turns.append({"role": "user", "action_type": action, "content": content})
        else:
            buf.append(line)
    flush()
    return turns


_SECTION = re.compile(r"^#{1,4}\s*(plot essentials|memory|author'?s note|authors note|ai instructions|instructions|"
                      r"story|adventure|story so far)\s*:?\s*$", re.I | re.M)
_SECTION_FIELD = {"plot essentials": "plot_essentials", "memory": "plot_essentials", "author's note": "authors_note",
                  "authors note": "authors_note", "ai instructions": "instructions", "instructions": "instructions"}


def _markdown_sections(text: str) -> tuple[dict, str]:
    """'## Plot Essentials' / '## Author's Note' / '## AI Instructions' sections in a
    Markdown export become their fields; the rest stays story text."""
    marks = list(_SECTION.finditer(text))
    if not marks:
        return {}, text
    fields, story = {}, [text[:marks[0].start()]]
    for i, m in enumerate(marks):
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)].strip("\n")
        key = _SECTION_FIELD.get(m.group(1).lower())
        if key:
            fields[key] = body.strip()
        else:
            story.append(body)
    return fields, "\n\n".join(s for s in story if s.strip())


def _card_from_txt(text: str) -> StoryCard | None:
    """AIDungeon_Exporter Story_Cards/*.txt: 'Title:/Type:/Triggers:/Description:' lines, blank line, entry."""
    head, _, body = text.replace("\r\n", "\n").partition("\n\n")
    fields = {}
    for line in head.split("\n"):
        k, sep, v = line.partition(":")
        if sep and k.strip().lower() in ("title", "type", "triggers", "description"):
            fields[k.strip().lower()] = v.strip()
    if not fields:
        return None
    return StoryCard(title=fields.get("title", ""), type=fields.get("type", ""), keys=fields.get("triggers", ""),
                     value=body.strip(), description=fields.get("description", ""))


def _role_of_text(path: str) -> str | None:
    low = path.lower()
    stem = PurePosixPath(low).stem
    if "story_cards/" in low or "story cards/" in low:
        return "card"
    if stem in ("memory", "plot_essentials", "plot essentials", "plotessentials") or "plot_essential" in stem:
        return "plot_essentials"
    if "author" in stem:
        return "authors_note"
    if "instruction" in stem:
        return "instructions"
    if stem in ("prompt", "opening"):
        return "opening"
    if stem in ("readable", "statistics") or "readme" in stem or "license" in stem:
        return None if stem != "license" else "license"
    return "story"


def scenario_compatibility(obj: dict, filename: str) -> dict:
    """Reuse wizard diagnostics when a recognized scenario uses the file shortcut."""
    draft = _from_scenario_obj(obj, filename)
    return compat.report(draft.compatibility, _issues(draft))


def _json_to_draft(obj, name: str) -> Draft:
    if isinstance(obj, dict) and obj.get("format") == PACKAGE_FORMAT:
        return _manifest_draft(obj, name)
    kind = aidungeon.detect(obj)
    if kind == "story_cards":
        return Draft(story_cards=_cards_from(obj), files=[name])
    if kind in ("adventure", "scenario"):
        return _from_scenario_obj(aidungeon._unwrap(obj), name)
    if kind == "list":
        items = aidungeon.items(obj)
        if items:
            d = _from_scenario_obj(items[0][1], name)
            if len(items) > 1:
                d.issues.append(Issue(code="multi", severity="warning", message=(
                    f"This file holds {len(items)} adventures/scenarios; the wizard uses the first ("
                    f"“{d.title or 'untitled'}”). Use Discover → From files to import all of them as adventures.")))
            return d
    raise HTTPException(400, f"{name}: not an AI Dungeon adventure, scenario, story-card export or NEXUS package")


def _manifest_draft(m: dict, name: str) -> Draft:
    return Draft(title=_s(m.get("title")), creator=_s(m.get("creator")), source_url=_s(m.get("source_url")),
                 license=_s(m.get("license")), permission_note=_s(m.get("permission_note")),
                 external_use=m.get("external_use") if isinstance(m.get("external_use"), bool) else None,
                 compatibility=compat.aid_sections(m), scripts=_script_infos(m), files=[name])


def _image_b64(blob: bytes) -> str | None:
    if len(blob) <= 10 * 1024 * 1024 and cards.image_mime(blob):
        return base64.b64encode(blob).decode()
    return None


def parse_file(name: str, data: bytes) -> Draft:
    if data[:2] == b"PK":
        return _parse_zip(name, data)
    if cards.image_mime(data):
        return Draft(cover_b64=_image_b64(data), files=[name])
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, f"{name}: not a text, JSON, image or zip file") from exc
    if name.lower().endswith(SCRIPT_SUFFIXES):
        return Draft(scripts=[ScriptInfo(name=name[:200], size=len(text), features=describe_script(text))], files=[name])
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            return _json_to_draft(json.loads(text), name)
        except json.JSONDecodeError as exc:
            raise HTTPException(400, f"{name}: invalid JSON ({exc.msg} at line {exc.lineno})") from exc
    role = _role_of_text(name) or "story"
    return _merge(Draft(files=[name]), _text_part(role, text, name))


def _text_part(role: str, text: str, name: str) -> Draft:
    if role == "card":
        c = _card_from_txt(text)
        return Draft(story_cards=[c] if c else [], files=[name])
    if role == "story":
        fields, text = _markdown_sections(text)
        turns = _parse_story_text(text)
        d = Draft(history=turns, files=[name], **fields)
        if turns and turns[0]["role"] == "ai":
            d.opening = turns[0]["content"]
        return d
    if role == "license":
        return Draft(license=text.strip().split("\n")[0][:200], files=[name])
    return Draft(**{role: text.strip()}, files=[name])


def _parse_zip(name: str, data: bytes) -> Draft:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, f"{name}: not a valid zip file") from exc
    d = Draft(files=[name])
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_MEMBERS:
            raise HTTPException(400, f"{name}: too many files in the zip")
        # A JSON with the full item (exporter Info/metadata.json, package scenario.json) beats loose text files.
        jsons = sorted((i for i in infos if i.filename.lower().endswith(".json") and i.file_size < MAX_TEXT),
                       key=lambda i: (PurePosixPath(i.filename).name.lower() not in ("manifest.json", "scenario.json", "metadata.json"), i.filename))
        for i in jsons:
            try:
                obj = json.loads(zf.read(i).decode("utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                d.issues.append(Issue(code="bad_json", severity="warning", message=f"Skipped {i.filename}: not valid JSON"))
                continue
            try:
                d = _merge(d, _json_to_draft(obj, i.filename))
            except HTTPException:
                d.issues.append(Issue(code="skipped", message=f"Skipped {i.filename}: not an AI Dungeon file"))
        # Download Adventure splits a single timeline into part-01.md, part-02.md, ...
        # ZIP order is arbitrary. Keep other exporters' alternative renderings separate.
        parts = []
        raw = next((i for i in infos if i.filename.lower().endswith("main_story/raw.txt")), None)
        if not d.history and raw is None:
            for item in infos:
                match = re.fullmatch(r"part[-_ ](\d{1,9})\.(?:md|txt)", PurePosixPath(item.filename).name, re.I)
                if match and _role_of_text(item.filename) == "story":
                    parts.append((int(match[1]), item))
        if parts and len({PurePosixPath(i.filename).parent for _, i in parts}) == 1:
            parts.sort(key=lambda pair: pair[0])
            numbers = [n for n, _ in parts]
            if numbers != list(range(numbers[0], numbers[0] + len(parts))) or numbers[0] > 1:
                d.issues.append(Issue(code="skipped", severity="warning",
                                      message="The adventure has missing or repeated part numbers. Check the export."))
            if sum(i.file_size for _, i in parts) > MAX_FILE:
                raise HTTPException(413, "The expanded adventure exceeds the import size limit.")
            history = []
            for _, item in parts:
                part = _text_part("story", zf.read(item).decode("utf-8-sig", "replace"), item.filename)
                if history and part.history:
                    if part.history[0]["action_type"] == "opening":
                        part.history[0]["action_type"] = "continue"
                    part.opening = ""
                history.extend(part.history)
                part.history = []
                d = _merge(d, part)
            d.history = history
        for i in infos:
            low = i.filename.lower()
            if i.file_size > MAX_TEXT and not low.endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            if low.endswith(SCRIPT_SUFFIXES):
                code = zf.read(i).decode("utf-8", "replace")
                d.scripts.append(ScriptInfo(name=i.filename, size=len(code), features=describe_script(code)))
            elif low.endswith((".txt", ".md")):
                role = _role_of_text(i.filename)
                if role is None:
                    continue
                if role == "story":
                    if d.history or (raw and i is not raw):
                        continue  # prefer JSON history, then the exporter's Raw.txt, over other story text
                d = _merge(d, _text_part(role, zf.read(i).decode("utf-8-sig", "replace"), i.filename))
            elif low.endswith((".png", ".jpg", ".jpeg", ".webp")) and not d.cover_b64 and i.file_size <= 10 * 1024 * 1024:
                d.cover_b64 = _image_b64(zf.read(i))
    if not (d.opening or d.history or d.story_cards or d.plot_essentials or d.options):
        raise HTTPException(400, f"{name}: found nothing to import in this zip")
    return d


def _merge(base: Draft, new: Draft) -> Draft:
    """Fill what's empty; never overwrite what the user (or an earlier file) set. Cards are
    appended, dropping exact duplicates (same keys and entry), as AI Dungeon does."""
    out = base.model_copy(deep=True)
    for f in ("title", "description", "opening", "plot_essentials", "authors_note", "instructions", "tags",
              "content_rating", "creator", "source_url", "license", "permission_note"):
        if not getattr(out, f) and getattr(new, f):
            setattr(out, f, getattr(new, f))
    out.third_person = out.third_person or new.third_person
    if out.external_use is None:
        out.external_use = new.external_use
    if not out.cover_b64 and new.cover_b64:
        out.cover_b64 = new.cover_b64
    if not out.history and new.history:
        out.history = new.history
    seen = {(c.keys, c.value) for c in out.story_cards}
    for c in new.story_cards:
        if (c.keys, c.value) not in seen:
            out.story_cards.append(c)
            seen.add((c.keys, c.value))
    if not out.options:
        out.options = new.options
    names = {s.name for s in out.scripts}
    out.scripts += [s for s in new.scripts if s.name not in names]
    out.files += [f for f in new.files if f not in out.files]
    out.ignored_fields += new.ignored_fields
    out.compatibility = compat.bounded_sections(compat.AID_PATHS, out.compatibility, new.compatibility)
    out.issues = [i for i in out.issues if i.code in ("multi", "bad_json", "skipped")] + \
                 [i for i in new.issues if i.code in ("multi", "bad_json", "skipped")]
    return out


def _finish(d: Draft) -> dict:
    d.compatibility = compat.bounded_sections(compat.AID_PATHS, d.compatibility)
    d.issues = [i for i in d.issues if i.code in ("multi", "bad_json", "skipped")] + _issues(d)
    return {**d.model_dump(), "placeholders": find_placeholders(d)}


# ---------------------------------------------------------------- routes


@router.post("/parse")
async def parse(file: UploadFile = File(...), base: str = Form(""), draft_file: UploadFile | None = File(None)):
    """Parse one file and merge it into `base` (the wizard's current draft, JSON)."""
    data = await _read_upload(file, MAX_FILE)
    # Large adventures exceed the multipart text-field limit when cards are added second.
    previous = await _read_upload(draft_file, MAX_FILE) if draft_file is not None else base
    try:
        draft = Draft.model_validate_json(previous) if previous.strip() else Draft()
    except ValidationError as exc:
        raise HTTPException(400, "The wizard sent an invalid draft") from exc
    return _finish(_merge(draft, parse_file(file.filename or "file", data)))


@router.post("/review")
async def review(draft: Draft):
    """Recompute placeholders and limitation notes after the user edits the draft."""
    return _finish(draft)


class SaveIn(BaseModel):
    draft: Draft
    # "personal": fetched through the browser companion from the user's own AI Dungeon session, for private play
    authorization: Literal["own", "creator", "permission", "personal"]
    option_index: int | None = Field(None, ge=0)
    play: bool = False
    values: dict[str, str] = {}
    keep_history: bool = True
    instructions_mode: Literal["add", "replace"] = "add"
    model: str = ""


class SaveOut(BaseModel):
    scenario: ScenarioOut
    adventure: AdventureOut | None = None


_RATING = {"everyone": "standard", "teen": "mature", "mature": "mature", "unrated": "mature"}
_KIND = {"location": "location", "place": "location", "faction": "faction", "item": "item", "object": "item"}


def _characters(d: Draft) -> list[dict]:
    return [aidungeon.card_character(c.title or c.keys.split(",")[0], c.value, c.keys, c.description)
            for c in d.story_cards if c.include and c.value.strip() and aidungeon.is_character_card({"type": c.type})]


def _world_entries(d: Draft) -> list[dict]:
    out = []
    for c in d.story_cards:
        if not c.include or not c.value.strip() or aidungeon.is_character_card({"type": c.type}):
            continue
        first_key = c.keys.split(",")[0].strip()
        out.append({"name": (c.title or first_key or "Story card")[:200], "kind": _KIND.get(c.type.lower(), "lore"),
                    "content": c.value.strip(), "keywords": c.keys[:2000], "always_on": False})
    return out


def _system_prompt(d: Draft, mode: str) -> str:
    instr = d.instructions.strip()
    if not instr:
        return ""
    if mode == "replace":
        return instr
    return DEFAULT_SYSTEM_PROMPTS["adventure"] + "\n\nScenario instructions from the creator (follow them unless they " \
                                                  "conflict with the rules below):\n" + instr


def _valid_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    p = urlparse(url)
    if p.scheme not in ("https", "http") or not p.hostname:
        raise HTTPException(400, "Source URL must be an http(s) address")
    return url[:500]


@router.post("/save", response_model=SaveOut)
async def save(body: SaveIn, session: AsyncSession = Depends(get_session)):
    d = body.draft
    d.compatibility = compat.bounded_sections(compat.AID_PATHS, d.compatibility)
    if not (d.opening.strip() or d.options or d.history or d.plot_essentials.strip() or d.story_cards):
        raise HTTPException(400, "Nothing to save — add an opening, plot essentials or story cards first.")
    title = d.title.strip() or "AI Dungeon scenario"
    opening = d.opening
    if d.options:
        if body.option_index is None or body.option_index >= len(d.options):
            raise HTTPException(400, "Choose one of the scenario's options first.")
        opt = d.options[body.option_index]
        opening = opt.prompt or opening
        title = f"{title} — {opt.title}" if opt.title else title
    third = "\n\n(Written for third-person play: refer to the player character by name, not “you”.)" if d.third_person else ""
    source = {
        "provider": "aidungeon", "url": _valid_url(d.source_url), "creator": d.creator.strip()[:200],
        "license": d.license.strip()[:200], "authorization": body.authorization,
        "permission_note": d.permission_note.strip()[:1000], "files": d.files[:50],
        "scripts_ignored": [{"name": s.name, "size": s.size, "features": s.features} for s in d.scripts],
        "import_compatibility": compat.report(d.compatibility, _issues(d)),
        "rating": d.content_rating, "imported_at": _now().isoformat(),
    }
    sc = Scenario(title=title[:300], description=d.description.strip()[:600], mode="adventure", tags=d.tags[:1000],
                  opening=opening.strip(), system_prompt=_system_prompt(d, body.instructions_mode),
                  plot_essentials=(d.plot_essentials.strip() + third).strip(), authors_note=d.authors_note.strip(),
                  characters=_characters(d), world_entries=_world_entries(d), builtin=False, source=source)
    session.add(sc)
    await session.commit()
    await session.refresh(sc)
    if d.cover_b64:
        try:
            blob = base64.b64decode(d.cover_b64, validate=True)
        except ValueError:
            blob = b""
        if cards.image_mime(blob) and len(blob) <= 10 * 1024 * 1024:
            COVER_DIR.mkdir(parents=True, exist_ok=True)
            cover_path(sc.id).write_bytes(blob)
    out = SaveOut(scenario=ScenarioOut.model_validate(with_cover(sc)))
    if not body.play:
        return out
    rating = _RATING.get(d.content_rating.lower(), "mature")
    if body.keep_history and d.history and not d.options:
        adv = await _import_history(session, sc, d, body.values, rating)
    else:
        from .routers.scenarios import start_scenario

        adv = await start_scenario(sc.id, StartScenario(values=body.values), session)
        adv.content_rating = rating
    if body.model.strip():
        adv.model_name = body.model.strip()[:200]
    await session.commit()
    await session.refresh(adv)
    out.adventure = AdventureOut.model_validate(adv)
    return out


async def _import_history(session: AsyncSession, sc: Scenario, d: Draft, values: dict, rating: str) -> Adventure:
    """Continue an exported adventure where it left off (full history, one branch)."""
    import uuid

    msgs, parent = [], None
    for i, t in enumerate(d.history):
        mid = str(uuid.uuid4())
        msgs.append({"id": mid, "parent_id": parent, "role": t.get("role", "ai"), "action_type": t.get("action_type", "continue"),
                     "content": fill_placeholders(_s(t.get("content")), values), "seq": i})
        parent = mid
    bundle = {
        "format": "nexus-adventure", "format_version": 1,
        "adventure": {"title": sc.title, "mode": "adventure", "description": sc.description,
                      "plot_essentials": fill_placeholders(sc.plot_essentials, values),
                      "authors_note": fill_placeholders(sc.authors_note, values), "system_prompt": sc.system_prompt,
                      "content_rating": rating, "head_id": parent},
        "messages": msgs,
        "world_entries": [{**w, "content": fill_placeholders(w["content"], values)} for w in sc.world_entries],
        "characters": [{**ch, "description": fill_placeholders(ch.get("description", ""), values)} for ch in sc.characters or []],
    }
    return await import_bundle(session, bundle, {})


# ---------------------------------------------------------------- saved AI Dungeon links (no network)


class LinkIn(BaseModel):
    url: str = Field(max_length=500)
    title: str = Field("", max_length=200)
    note: str = Field("", max_length=1000)


def parse_aid_url(url: str) -> tuple[str, str] | None:
    m = _AID_URL.match(url.strip())
    return (m.group(3), m.group(4)) if m else None


@router.get("/links")
async def list_links(session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(DiscoverMark).where(DiscoverMark.provider == "aidungeon", DiscoverMark.kind == "link")
                                  .order_by(DiscoverMark.viewed_at.desc()))).scalars().all()
    return {"links": [m.item for m in rows]}


@router.post("/links")
async def save_link(body: LinkIn, session: AsyncSession = Depends(get_session)):
    parsed = parse_aid_url(body.url)
    if not parsed:
        raise HTTPException(400, "Not an AI Dungeon scenario or adventure link (https://play.aidungeon.com/scenario/…)")
    kind, short = parsed
    slug = body.url.rstrip("/").split("/")[-1] if body.url.rstrip("/").split("/")[-1] != short else ""
    title = body.title.strip() or (slug.replace("-", " ").strip().title() if slug else f"AI Dungeon {kind} {short}")
    mid = f"aidungeon:link:{short}"
    m = await session.get(DiscoverMark, mid) or DiscoverMark(id=mid, provider="aidungeon", kind="link", key=short, item={})
    m.item = {"key": short, "kind": kind, "title": title, "note": body.note.strip(), "url": body.url.strip()}
    m.viewed_at = _now()
    session.add(m)
    await session.commit()
    return m.item


@router.delete("/links/{short}")
async def delete_link(short: str, session: AsyncSession = Depends(get_session)):
    m = await session.get(DiscoverMark, f"aidungeon:link:{short}")
    if m:
        await session.delete(m)
        await session.commit()
    return {"ok": True}
