"""Read-only build identity shown in About, diagnostics and the launcher.

Packaged builds carry ``build-info.json`` at the install root (written by
``scripts/build_windows.py``). A development checkout reports ``dev`` plus the
Git revision when one can be read locally; nothing here touches the network.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.1.3"
FIELDS = ("version", "build_id", "source_revision", "source_digest", "built_at", "channel")


def _git_revision(root: Path) -> str | None:
    head = root / ".git" / "HEAD"
    try:
        ref = head.read_text(encoding="ascii").strip()
        if ref.startswith("ref: "):
            target = root / ".git" / ref[5:]
            if target.is_file():
                return target.read_text(encoding="ascii").strip()[:12]
            packed = root / ".git" / "packed-refs"
            for line in packed.read_text(encoding="ascii").splitlines():
                if line.endswith(" " + ref[5:]):
                    return line[:12]
            return None
        return ref[:12]
    except (OSError, UnicodeError):
        return None


@lru_cache(maxsize=1)
def build_info() -> dict:
    path = ROOT / "build-info.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("build_id"), str):
            return {key: (str(raw[key])[:120] if raw.get(key) is not None else None) for key in FIELDS}
    except (OSError, ValueError):
        pass
    revision = _git_revision(ROOT)
    return {"version": VERSION, "build_id": f"dev-{revision or 'unknown'}", "source_revision": revision,
            "source_digest": None, "built_at": None, "channel": "development"}
