"""Import-only metadata. Never interpret a captured section as rules, prompts or code."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

Status = Literal["supported", "translated", "partial", "unsupported"]
MAX_SECTION_BYTES = 16 * 1024
MAX_INERT_BYTES = 32 * 1024
MAX_DEPTH = 12
MAX_NODES = 2048

# Exact section names only. Do not copy an entire state/details/extension object
# or infer a runtime feature from prose, an unknown key, or a script's tokens.
FIELDS = {
    "modules": "Module definitions", "scenarioModules": "Module definitions",
    "regex": "Regex transformations", "regexScripts": "Regex transformations",
    "customScripts": "Regex/script transformations",
    "scripts": "Script definitions", "triggerscript": "Trigger scripts",
    "customFormatting": "Custom formatting", "backgroundHTML": "Custom formatting",
    "statusBlock": "Status blocks", "statusBlocks": "Status blocks",
    "mechanics": "Custom mechanics", "customMechanics": "Custom mechanics",
    "quests": "Quest definitions", "progression": "Progression definitions",
    "relationships": "Relationship definitions", "relationshipSystem": "Relationship definitions",
}
AID_FIELDS = {key: label for key, label in FIELDS.items() if key != "scripts"}
AID_PATHS = {prefix + key: label for prefix in ("", "state.", "details.") for key, label in AID_FIELDS.items()}
CARD_PATHS = {prefix + key: label for prefix in ("", "extensions.", "extensions.risuai.") for key, label in FIELDS.items()}
CARD_PATHS["module.risum"] = "Embedded Risu module"


class Issue(BaseModel):
    code: str
    severity: Literal["info", "warning", "blocked"] = "info"
    message: str
    status: Status | None = None


def finding(code: str, status: Status, message: str) -> Issue:
    return Issue(code=code, status=status, message=message,
                 severity="warning" if status in ("partial", "unsupported") else "info")


class InertSections(BaseModel):
    inert_sections: dict = Field(default_factory=dict)
    omitted_sections: list[str] = Field(default_factory=list)


def _section_size(value) -> int | None:
    # Reject oversized/deep values before doing a recursive serialization.
    pending = [(value, 0)]
    nodes, chars = 0, 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if nodes > MAX_NODES or depth > MAX_DEPTH:
            return None
        if isinstance(item, str):
            chars += len(item)
        elif isinstance(item, (dict, list)):
            if nodes + len(pending) + len(item) > MAX_NODES:
                return None
            if isinstance(item, dict):
                chars += sum(len(key) for key in item)
                pending.extend((child, depth + 1) for child in item.values())
            else:
                pending.extend((child, depth + 1) for child in item)
        if chars > MAX_SECTION_BYTES:
            return None
    try:
        # Match JSON persistence accounting, including escape expansion.
        return len(json.dumps(value, separators=(",", ":"), allow_nan=False))
    except (TypeError, ValueError):
        return None


def bounded_sections(paths: dict[str, str], *inputs: InertSections) -> InertSections:
    """First accepted value per allowlisted path wins; no clipping of JSON values."""
    kept, omitted = {}, set()
    used = 0
    for source in inputs:
        omitted.update(key for key in source.omitted_sections if key in paths)
        for key in paths:
            if key not in source.inert_sections or key in kept:
                continue
            value = source.inert_sections[key]
            if value is None or value is False or value == "" or value == [] or value == {}:
                continue
            size = _section_size(value)
            if size is None or size > MAX_SECTION_BYTES or used + size + len(key) + 4 > MAX_INERT_BYTES:
                omitted.add(key)
                continue
            kept[key] = value
            used += size + len(key) + 4  # quotes, colon and separator
    return InertSections(inert_sections=kept, omitted_sections=sorted(omitted - kept.keys()))


def section_findings(sections: InertSections, paths: dict[str, str]) -> list[Issue]:
    groups: dict[str, list[str]] = {}
    for key in sections.inert_sections:
        groups.setdefault(paths[key], []).append(key)
    out = [finding("inert:" + keys[0], "unsupported",
                   f"{label} ({', '.join(keys)}) kept as inert metadata. NEXUS will not apply or run them.")
           for label, keys in groups.items()]
    if sections.omitted_sections:
        out.append(finding("inert_limit", "unsupported",
                           "Not retained (metadata limit or unreadable): " + ", ".join(sections.omitted_sections) + "."))
    return out


def report(sections: InertSections, issues: list[Issue]) -> dict:
    return {**sections.model_dump(), "diagnostics": [i.model_dump() for i in issues if i.status]}


def from_sections(fields: dict[str, str], containers: dict[str, object]) -> InertSections:
    values = {prefix + key: obj[key] for prefix, obj in containers.items() if isinstance(obj, dict)
              for key in fields if key in obj}
    return InertSections(inert_sections=values)


def aid_sections(obj: dict) -> InertSections:
    return bounded_sections(AID_PATHS, from_sections(AID_FIELDS, {"": obj, "state.": obj.get("state"),
                                                                 "details.": obj.get("details")}))
