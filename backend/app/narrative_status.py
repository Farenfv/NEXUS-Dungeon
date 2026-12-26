"""Read-only projection of explicit saved status text, never a game-state writer."""
from collections import deque
import json
import math
import re
from typing import Any, Iterator, Literal

from pydantic import BaseModel, JsonValue

SECTIONS = (
    'stats', 'status', 'character_sheet', 'resources', 'inventory', 'equipment', 'skills', 'abilities',
    'quests', 'objectives', 'progression', 'combat', 'achievements', 'notifications', 'effects',
)
_TAG = re.compile(r'^[ \t]{0,3}<(?P<close>/)?(?P<section>' + '|'.join(SECTIONS)
                  + r')>[ \t]*(?=\r?$)', re.I | re.M)
_FENCE = re.compile(r'^[ ]{0,3}(?P<marker>`{3,}|~{3,})(?P<info>[^\r\n]*)', re.M)
_LABEL = re.compile(r'([ \t]*)([^:<>{}\[\]\s][^:<>{}\[\]]{0,79}):[ \t]*(.*)')
_BULLET = re.compile(r'([ \t]*)[-*+][ \t]+(.+)')
_PROGRESS = re.compile(r'(\d{1,12})\s*/\s*(\d{1,12})', re.ASCII)
_HIDDEN = {'redacted', '[redacted]', 'hidden', '[hidden]', 'classified', '[classified]'}
_UNKNOWN = {'?', '??', '???', 'unknown', '[unknown]', 'undisclosed', '[undisclosed]'}
MAX_BLOCK = 8192
MAX_BLOCKS_PER_PASSAGE = 8
MAX_FIELDS_PER_BLOCK = 64
MAX_FIELDS = 256
HISTORY_LIMIT = 100
HISTORY_CHAR_LIMIT = 256 * 1024
_LIST_SECTIONS = {'inventory', 'equipment', 'skills', 'abilities', 'quests', 'objectives',
                  'achievements', 'notifications', 'effects'}


class Progress(BaseModel):
    current: int
    max: int


class StatusField(BaseModel):
    key: str
    section: str
    path: list[str]
    value: JsonValue
    visibility: Literal['known', 'unknown', 'hidden']
    progress: Progress | None
    message_id: str


class StatusBlock(BaseModel):
    section: str
    start: int
    end: int
    raw: str
    parsed: bool


class StatusChange(BaseModel):
    key: str
    before: JsonValue
    after: JsonValue


class StatusEvent(BaseModel):
    message_id: str
    blocks: list[StatusBlock]
    changes: list[StatusChange]


class NarrativeStatus(BaseModel):
    fields: list[StatusField]
    history: list[StatusEvent]
    history_truncated: bool
    fields_truncated: bool


class ScriptedStatus(BaseModel):
    state: dict[str, Any]
    rolls: list[dict[str, Any]]
    notifications: list[dict[str, Any]]
    snapshot_message_id: str | None
    enabled: bool


class StatusView(BaseModel):
    head_id: str | None
    as_of_id: str | None
    approach: Literal['none', 'narrative', 'scripted', 'hybrid']
    narrative: NarrativeStatus
    scripted: ScriptedStatus


def _json_value(text: str):
    def bad_constant(_):
        raise ValueError('non-JSON number')

    def check(value, depth):
        if depth > 8:
            raise ValueError('status JSON too deep')
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError('non-finite number')
        if isinstance(value, str):
            value.encode('utf-8')  # unpaired JSON surrogate escapes are not serializable as UTF-8
        if isinstance(value, (list, dict)):
            if len(value) > MAX_FIELDS_PER_BLOCK:
                raise ValueError('status JSON too wide')
            if isinstance(value, dict):
                for key in value:
                    key.encode('utf-8')
            for item in value.values() if isinstance(value, dict) else value:
                check(item, depth + 1)
        return value

    return check(json.loads(text, parse_constant=bad_constant), 0)


def _literal(text: str) -> JsonValue:
    if text.startswith(('[', '{')):
        try:
            value = _json_value(text)
            if isinstance(value, (list, dict)):
                return value
        except (ValueError, RecursionError):
            pass
    return text


def _field_rows(section: str, body: str) -> dict[tuple[str, ...], JsonValue]:
    lines = body.strip('\r\n').splitlines()
    # Opening/closing wrappers inside the tag are formatting, even if one fence was lost.
    if lines and _FENCE.fullmatch(lines[0]):
        lines.pop(0)
    if lines and _FENCE.fullmatch(lines[-1]):
        lines.pop()
    body = '\n'.join(lines).strip()
    if body.startswith('{'):
        try:
            obj = _json_value(body)
            if isinstance(obj, dict) and all(k.strip() and len(k.strip()) <= 80 for k in obj):
                return {(k.strip(),): v for k, v in obj.items()}
            return {}
        except (ValueError, RecursionError):
            return {}
    if section in _LIST_SECTIONS:
        if body.startswith('['):
            value = _literal(body)
            if isinstance(value, list):
                return {(section,): value}
        items = [_BULLET.fullmatch(line) for line in lines if line.strip()]
        if 0 < len(items) <= MAX_FIELDS_PER_BLOCK and all(items):
            return {(section,): [_literal(item[2].strip()) for item in items if item is not None]}
    rows: dict[tuple[str, ...], JsonValue] = {}
    groups: list[tuple[int, str]] = []
    list_path: tuple[str, ...] | None = None
    for line in lines:
        if not line.strip():
            continue
        # A list attaches only to an explicitly labeled, more lightly indented field.
        bullet = _BULLET.fullmatch(line)
        if bullet and groups and len(bullet[1].expandtabs(4)) > groups[-1][0]:
            key = tuple(label for _, label in groups)
            if key not in rows:
                if len(rows) >= MAX_FIELDS_PER_BLOCK:
                    return {}
                rows[key] = []
                list_path = key
            items = rows[key]
            if key == list_path and isinstance(items, list) and len(items) < MAX_FIELDS_PER_BLOCK:
                items.append(_literal(bullet[2].strip()))
                continue
            return {}
        match = _LABEL.fullmatch(line)
        if not match:
            return {}  # mixed/unrecognized block: leave the whole original text visible
        indent, label, raw_value = match.groups()
        level = len(indent.expandtabs(4))
        while groups and groups[-1][0] >= level:
            groups.pop()
        label, raw_value = label.strip(), raw_value.strip()
        if len(groups) >= 8:
            return {}
        if not raw_value:
            groups.append((level, label))
            list_path = None
            continue
        if len(rows) >= MAX_FIELDS_PER_BLOCK:
            return {}
        rows[tuple(name for _, name in groups) + (label,)] = _literal(raw_value)
    return rows


def status_blocks(content: str) -> Iterator[tuple[str, int, int, dict[tuple[str, ...], JsonValue]]]:
    """Standalone tags outside code examples; recover strict field-only tails."""
    if '<' not in content:
        return
    tokens = re.finditer(f'(?:{_TAG.pattern})|(?P<fence>{_FENCE.pattern})', content, re.I | re.M)
    opening = None
    outer_fence = None
    emitted = depth = 0
    for token in tokens:
        if token['fence'] is not None:
            if opening is None:
                marker = token['marker']
                symbol, width = marker[0], len(marker)
                if outer_fence is None:
                    outer_fence = (symbol, width)
                elif outer_fence[0] == symbol and width >= outer_fence[1] and not token['info'].strip():
                    outer_fence = None
            continue
        if outer_fence is not None:
            continue
        section = token['section'].lower()
        if token['close'] is None:
            if depth == 0:
                opening = token
            else:
                opening = None  # nested tags are ambiguous; leave them as original text
            depth += 1
        elif depth > 1:
            depth -= 1
        elif opening is not None and opening['section'].lower() == section:
            start, end = opening.start(), token.end()
            if end - start <= MAX_BLOCK:
                yield section, start, end, _field_rows(section, content[opening.end():token.start()])
                emitted += 1
                if emitted == MAX_BLOCKS_PER_PASSAGE:
                    return
            opening, depth = None, 0
        else:
            opening, depth = None, 0
    if opening is not None and len(content) - opening.start() <= MAX_BLOCK:
        section = opening['section'].lower()
        rows = _field_rows(section, content[opening.end():])
        if len(rows) >= 2:
            yield section, opening.start(), len(content), rows


def _key(section, path):
    def part(label):
        return ' '.join(label.casefold().split()).replace('~', '~0').replace('/', '~1')
    return section + ':' + '/'.join(map(part, path))


def _utf16_length(text: str) -> int:
    return len(text.encode('utf-16-le', errors='surrogatepass')) // 2


def project(path) -> NarrativeStatus:
    fields: dict[str, StatusField] = {}
    history: deque[tuple[int, StatusEvent]] = deque()
    history_chars = 0
    history_truncated = fields_truncated = False
    for message in path:
        if message.role != 'ai' and not (message.role == 'user' and message.action_type == 'story'):
            continue
        blocks: list[StatusBlock] = []
        initial: dict[str, StatusField | None] = {}
        offset = utf16_offset = 0
        for section, start, end, rows in status_blocks(message.content):
            utf16_offset += _utf16_length(message.content[offset:start])
            raw = message.content[start:end]
            utf16_end = utf16_offset + _utf16_length(raw)
            blocks.append(StatusBlock(section=section, start=utf16_offset, end=utf16_end, raw=raw, parsed=bool(rows)))
            offset, utf16_offset = end, utf16_end
            for labels, value in rows.items():
                key = _key(section, labels)
                if key not in fields and len(fields) >= MAX_FIELDS:
                    fields_truncated = True
                    continue
                initial.setdefault(key, fields.get(key))
                marker = value.strip().casefold() if isinstance(value, str) else ''
                visibility = 'hidden' if marker in _HIDDEN else 'unknown' if marker in _UNKNOWN else 'known'
                ratio = _PROGRESS.fullmatch(value.strip()) if isinstance(value, str) else None
                progress = None
                if ratio:
                    current, maximum = map(int, ratio.groups())
                    if 0 <= current <= maximum and maximum > 0:
                        progress = Progress(current=current, max=maximum)
                fields[key] = StatusField(key=key, section=section, path=list(labels), value=value,
                                          visibility=visibility, progress=progress, message_id=message.id)
        if blocks:
            changes = []
            for key, previous in initial.items():
                value = fields[key].value
                if previous is None or type(value) is not type(previous.value) or value != previous.value:
                    changes.append(StatusChange(key=key, before=previous.value if previous else None, after=value))
            size = sum(len(block.raw) for block in blocks) + sum(
                len(json.dumps(change.model_dump(), ensure_ascii=False)) for change in changes)
            history.append((size, StatusEvent(message_id=message.id, blocks=blocks, changes=changes)))
            history_chars += size
            while len(history) > HISTORY_LIMIT or history_chars > HISTORY_CHAR_LIMIT:
                history_chars -= history.popleft()[0]
                history_truncated = True
    return NarrativeStatus(fields=list(fields.values()), history=[event for _, event in history], history_truncated=history_truncated,
                           fields_truncated=fields_truncated)
