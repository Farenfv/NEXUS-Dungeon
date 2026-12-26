"""Static restriction inventory. Reads application source only, never user data."""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "evidence" / "restrictions-audit.json"
EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".json", ".html", ".css", ".bat", ".ps1"}
PATTERNS = {
    "content_policy": re.compile(r"CONTENT_RULES|fade.to.black|PG-13|sexual|nsfw|refus|censor", re.I),
    "content_preference": re.compile(r"adult_mode|confirm_adult|content_rating|blur_explicit|blur_adult|effective_rating", re.I),
    "security_or_validation": re.compile(r"HTTPException|ValueError|raise |throw |\.confirm\(|\bconfirm\(|authorization|_ext_only|allow_origins|allow_methods|MAX_FILE|MAX_TEXT|MAX_MEMBERS|zip.?slip|path.travers|localhost|127\.0\.0\.1|LocalSubnet|disabled=", re.I),
    "technical_or_provider_limit": re.compile(r"max_length|\bmax=|\bmin=|\ble=|\bge=|max_tokens|num_predict|context_tokens|timeout|rate.limit|TooLarge|download.limit|never runs|never executed|scriptsEnabled|\.slice\(|limit=", re.I),
}


def main() -> None:
    candidates: set[Path] = set()
    for relative in ("backend/app", "backend/scripts", "frontend/src", "companion"):
        directory = ROOT / relative
        if directory.is_dir():
            candidates.update(p for p in directory.rglob("*") if p.is_file() and p.suffix in EXTENSIONS and "__pycache__" not in p.parts)
    for relative in ("Start-Nexus-Dungeon.bat", "Enable-Phone-Access.bat", "scripts/Enable-Phone-Access.ps1", "frontend/vite.config.ts", "frontend/index.html"):
        path = ROOT / relative
        if path.is_file():
            candidates.add(path)
    files = []
    findings = []
    python_raises = []
    for path in sorted(candidates):
        text = path.read_text(encoding="utf-8-sig")
        relative = path.relative_to(ROOT).as_posix()
        files.append({"path": relative, "lines": len(text.splitlines())})
        for line_number, line in enumerate(text.splitlines(), 1):
            categories = [name for name, regex in PATTERNS.items() if regex.search(line)]
            if categories:
                findings.append({"path": relative, "line": line_number, "categories": categories, "source": line.strip()[:1000]})
        if path.suffix == ".py":
            for node in ast.walk(ast.parse(text, filename=relative)):
                if isinstance(node, ast.Raise):
                    segment = ast.get_source_segment(text, node) or ""
                    python_raises.append({"path": relative, "line": node.lineno, "source": segment[:1000]})
    report = {
        "scope": "Application source/config only; excludes stories, database, images, credentials, third-party dependencies and generated builds.",
        "limitation": "Static lexical/AST inventory, not proof of complete runtime behavior or a recommendation to remove each match.",
        "file_count": len(files), "files": files, "finding_count": len(findings), "findings": findings,
        "python_raise_count": len(python_raises), "python_raises": python_raises,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8")
    print(json.dumps({"file_count": len(files), "matched_source_lines": len(findings), "python_raise_sites": len(python_raises), "category_line_counts": {name: sum(name in item["categories"] for item in findings) for name in PATTERNS}, "report": str(OUTPUT)}))


if __name__ == "__main__":
    main()
