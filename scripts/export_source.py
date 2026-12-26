"""Export the audited working-tree source, not an installer or a Git archive.

Each path is intentionally named. Audit new files before extending the list.
No repository traversal, Git commands, network, or app code are used here.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from os import stat_result
import re
import shutil
import stat
import sys


ROOT = Path(__file__).resolve().parents[1]
MAX_FILE_BYTES = 2 * 1024 * 1024
# The exact list includes real app files/tests that are untracked in the source
# checkout. Never use a glob, git archive, or a recursive copy for this export.
SOURCE_FILES = tuple("""
.gitattributes
.github/workflows/windows-verify.yml
.gitignore
Enable-Phone-Access.bat
README.md
Start-Nexus-Dungeon.bat
backend/app/__init__.py
backend/app/adapters/__init__.py
backend/app/adapters/base.py
backend/app/adapters/fake_adapter.py
backend/app/adapters/ollama_adapter.py
backend/app/build_info.py
backend/app/aid_bridge.py
backend/app/aid_wizard.py
backend/app/aidungeon.py
backend/app/backups.py
backend/app/cards.py
backend/app/comfy.py
backend/app/comfy_workflow.py
backend/app/context_budget.py
backend/app/continuity.py
backend/app/db.py
backend/app/defaults.py
backend/app/discover.py
backend/app/experiences.py
backend/app/fake_discover.py
backend/app/generation.py
backend/app/gpu.py
backend/app/illustration_context.py
backend/app/images.py
backend/app/import_compatibility.py
backend/app/main.py
backend/app/mechanics.py
backend/app/memory.py
backend/app/models.py
backend/app/narrative_status.py
backend/app/prompting.py
backend/app/providers.py
backend/app/recall.py
backend/app/routers/__init__.py
backend/app/routers/adventures.py
backend/app/routers/lore.py
backend/app/routers/manuscript.py
backend/app/routers/mechanics.py
backend/app/routers/world_simulation.py
backend/app/routers/memory.py
backend/app/routers/voice.py
backend/app/routers/ask.py
backend/app/observations.py
backend/app/aid_repair.py
backend/app/routers/scenarios.py
backend/app/schemas.py
backend/app/seed.py
backend/app/semantic_recall.py
backend/app/settings.py
backend/app/story.py
backend/app/transfer.py
backend/app/turns.py
backend/app/voice.py
backend/app/voice_assets.py
backend/pytest.ini
backend/requirements-dev.txt
backend/requirements-semantic.txt
backend/requirements-semantic-windows.txt
backend/requirements.txt
backend/scripts/backfill_probe.py
backend/scripts/benchmark_illustration_context.py
backend/scripts/check_illustration_comfy_schema.py
backend/scripts/compare_illustrations.py
backend/scripts/campaign_eval.py
backend/scripts/configure_narrator.py
backend/scripts/context_bench.py
backend/scripts/context_compare.py
backend/scripts/doctor.py
backend/scripts/evaluate_narration.py
backend/scripts/live_campaign.py
backend/scripts/live_v6_eval.py
backend/scripts/long_context_ab.py
backend/scripts/long_context_fixture.py
backend/scripts/long_context_windows.py
backend/scripts/long_fixture.py
backend/scripts/prewarm_check.py
backend/scripts/recall_probe.py
backend/scripts/script-runtime/package-lock.json
backend/scripts/script-runtime/package.json
backend/scripts/script-runtime/serve_test.py
backend/scripts/script-runtime/ui-smoke.mjs
backend/scripts/script-runtime/worker.mjs
backend/tests/__init__.py
backend/tests/conftest.py
backend/tests/e2e_server.py
backend/tests/narration_benchmark.py
backend/tests/test_adaptive_experiences.py
backend/tests/test_adaptive_memory.py
backend/tests/test_aid_bridge.py
backend/tests/test_aid_wizard.py
backend/tests/test_backups.py
backend/tests/test_branch_state_read.py
backend/tests/test_canon.py
backend/tests/test_cards.py
backend/tests/test_character_roleplay.py
backend/tests/test_comfy_cancellation.py
backend/tests/test_content_controls.py
backend/tests/test_context_accounting_speed.py
backend/tests/test_context_hardening.py
backend/tests/test_discover.py
backend/tests/test_discover_adult_preference.py
backend/tests/test_doctor.py
backend/tests/test_explicit_remember.py
backend/tests/test_gpu_priority1.py
backend/tests/test_historical_recall.py
backend/tests/test_illustration_benchmark.py
backend/tests/test_illustration_comparison.py
backend/tests/test_illustration_observations.py
backend/tests/test_image_adapter_diagnostics.py
backend/tests/test_image_cancellation.py
backend/tests/test_image_profiles.py
backend/tests/test_images.py
backend/tests/test_images_live.py
backend/tests/test_images_priority1.py
backend/tests/test_import_compatibility.py
backend/tests/test_installed_settings.py
backend/tests/test_launcher_model_warm.py
backend/tests/test_long_context_ab.py
backend/tests/test_manuscript_proposal.py
backend/tests/test_mechanics.py
backend/tests/test_mechanics_archive.py
backend/tests/test_rpg_state.py
backend/tests/test_world_simulation.py
backend/tests/test_memory.py
backend/tests/test_memory_teardown.py
backend/tests/test_narration.py
backend/tests/test_narration_defaults.py
backend/tests/test_narration_eval_controls.py
backend/tests/test_narration_evaluation.py
backend/tests/test_narration_finish.py
backend/tests/test_narrator_continuity.py
backend/tests/test_narrator_setup.py
backend/tests/test_narrative_status.py
backend/tests/test_offline_transport_checkpoint.py
backend/tests/test_ollama_continuation.py
backend/tests/test_recall_hardening.py
backend/tests/test_remember_preflight.py
backend/tests/test_release_readiness.py
backend/tests/test_semantic_recall.py
backend/tests/test_story.py
backend/tests/test_story_intelligence.py
backend/tests/test_story_memory_v6.py
backend/tests/test_story_prewarm.py
backend/tests/test_transfer.py
backend/tests/test_turn_durability.py
backend/tests/test_voice.py
backend/tests/test_voice_assets.py
backend/tests/test_v11_ask.py
backend/tests/test_v11_memory.py
backend/tests/test_v11_narration.py
backend/tests/test_v11_voice.py
backend/tests/test_v111_db_lock.py
backend/tests/test_v112_import.py
backend/tests/test_v113_memory.py
backend/tests/test_ask_observation.py
backend/tests/test_v113_continuity.py
backend/tests/test_v113_images.py
backend/tests/test_v112_images.py
docs/AIDUNGEON_PACKAGE.md
docs/INSTALL-WINDOWS.md
docs/PRIVACY.md
frontend/.gitignore
frontend/.oxlintrc.json
frontend/e2e/01-story.spec.ts
frontend/e2e/02-data.spec.ts
frontend/e2e/03-discover.spec.ts
frontend/e2e/04-aidungeon.spec.ts
frontend/e2e/05-aid-browse.spec.ts
frontend/e2e/06-mobile.spec.ts
frontend/e2e/07-illustration.spec.ts
frontend/e2e/08-phone.spec.ts
frontend/e2e/09-reading-redesign.spec.ts
frontend/e2e/10-browse-redesign.spec.ts
frontend/e2e/11-phone-shell.spec.ts
frontend/e2e/12-content-controls.spec.ts
frontend/e2e/13-comfy-status.spec.ts
frontend/e2e/14-reader-overhaul.spec.ts
frontend/e2e/15-shell-overhaul.spec.ts
frontend/e2e/16-catalog-overhaul.spec.ts
frontend/e2e/17-generation-settings.spec.ts
frontend/e2e/18-settings-race.spec.ts
frontend/e2e/19-recovery.spec.ts
frontend/e2e/20-engine-hardening.spec.ts
frontend/e2e/21-mechanics.spec.ts
frontend/e2e/22-canon.spec.ts
frontend/e2e/23-voice.spec.ts
frontend/e2e/24-ask.spec.ts
frontend/e2e/25-long-story-perf.spec.ts
frontend/e2e/26-reading-room.spec.ts
frontend/e2e/27-midnight-noir.spec.ts
frontend/e2e/28-midnight-evidence.spec.ts
frontend/e2e/29-import-compatibility.spec.ts
frontend/e2e/29-narrative-reader.spec.ts
frontend/e2e/30-adaptive-experiences.spec.ts
frontend/e2e/30-remember.spec.ts
frontend/e2e/31-manuscript-workspace.spec.ts
frontend/e2e/32-world-simulation.spec.ts
frontend/e2e/35-world-economy.spec.ts
frontend/e2e/33-character-roleplay.spec.ts
frontend/e2e/34-rpg-journal.spec.ts
frontend/e2e/remember-fixture.jsx
frontend/e2e/helpers.ts
frontend/index.html
frontend/package-lock.json
frontend/package.json
frontend/playwright.config.ts
frontend/public/favicon.svg
frontend/public/icons.svg
frontend/public/nexus-mark.svg
frontend/scripts/aid-live-check.mjs
frontend/scripts/mobile-access.test.mjs
frontend/scripts/serve-ui.mjs
frontend/scripts/serve-ui.test.mjs
frontend/scripts/stream-sse.test.mjs
frontend/src/App.tsx
frontend/src/api.ts
frontend/src/assets/hero.png
frontend/src/assets/react.svg
frontend/src/assets/vite.svg
frontend/src/components/AdventurePanel.tsx
frontend/src/components/adaptive/BranchStatus.tsx
frontend/src/components/adaptive/ExperienceSelect.tsx
frontend/src/components/adaptive/Rail.tsx
frontend/src/components/adaptive/ReadingWorkspaces.tsx
frontend/src/components/adaptive/RoleplayWorkspace.tsx
frontend/src/components/adaptive/RpgWorkspace.tsx
frontend/src/components/adaptive/RpgResource.tsx
frontend/src/components/adaptive/SceneProposal.tsx
frontend/src/components/adaptive/WorldWorkspace.tsx
frontend/src/components/adaptive/WorldEconomy.tsx
frontend/src/components/adaptive/useWorldEconomy.ts
frontend/src/components/adaptive/adaptive.css
frontend/src/components/adaptive/commands.ts
frontend/src/components/adaptive/experience-stage.css
frontend/src/components/adaptive/experiences.ts
frontend/src/components/adaptive/roleplay-workspace.css
frontend/src/components/adaptive/roleplayDialogue.ts
frontend/src/components/adaptive/rpg-workspace.css
frontend/src/components/adaptive/useBranchState.ts
frontend/src/components/adaptive/useBranchMemory.ts
frontend/src/components/adaptive/useBranchStatus.ts
frontend/src/components/adaptive/useSavedResource.ts
frontend/src/components/adaptive/world-workspace.css
frontend/src/components/adaptive/world-economy.css
frontend/src/components/adaptive/xpText.ts
frontend/src/components/AidBrowse.tsx
frontend/src/components/AidDiagnostics.tsx
frontend/src/components/AidPanel.tsx
frontend/src/components/AidWizard.tsx
frontend/src/components/BackupsSection.tsx
frontend/src/components/CanonControls.tsx
frontend/src/components/DiscoverPage.tsx
frontend/src/components/DiscoverPreview.tsx
frontend/src/components/FileButton.tsx
frontend/src/components/GalleryTab.tsx
frontend/src/components/GameView.tsx
frontend/src/components/Icons.tsx
frontend/src/components/ImageView.tsx
frontend/src/components/Library.tsx
frontend/src/components/NewAdventure.tsx
frontend/src/components/catalogUi.tsx
frontend/src/components/catalogFormat.ts
frontend/src/components/MechanicsPanel.tsx
frontend/src/components/NarratorControls.tsx
frontend/src/components/NarrativePassage.tsx
frontend/src/components/PassageTypeface.tsx
frontend/src/components/narrative-passage.css
frontend/src/components/narrativeStructure.ts
frontend/src/components/narrator.css
frontend/src/components/MemoryTab.tsx
frontend/src/components/MessageItem.tsx
frontend/src/components/ScenarioBrowser.tsx
frontend/src/components/SettingsModal.tsx
frontend/src/components/Sidebar.tsx
frontend/src/components/modes.ts
frontend/src/discoverNames.ts
frontend/src/folio-surfaces.css
frontend/src/design-system.css
frontend/src/app-surfaces.css
frontend/src/index.css
frontend/src/macros.ts
frontend/src/main.tsx
frontend/src/mechanics.css
frontend/src/phone-browse.css
frontend/src/phone-game.css
frontend/src/phone-shell.css
frontend/src/placeholders.ts
frontend/src/readingPreferences.ts
frontend/src/reading-room.css
frontend/src/settingsStore.ts
frontend/src/rememberApi.ts
frontend/src/remember.css
frontend/src/turnRecovery.ts
frontend/src/usePhoneViewport.ts
frontend/src/useNarrator.ts
frontend/src/usePassageTypeface.ts
frontend/src/useReaderFollow.ts
frontend/src/useRemember.ts
frontend/tsconfig.app.json
frontend/tsconfig.json
frontend/tsconfig.node.json
frontend/vite.config.ts
installer/NEXUS-Dungeon.iss
installer/Nexus.ico
installer/NexusDesktop.cs
installer/SetupPanel.png
installer/SetupMark.png
installer/THIRD-PARTY-NOTICES.txt
scripts/Enable-Phone-Access.ps1
scripts/audit_restrictions.py
scripts/build_release.py
scripts/build_windows.py
scripts/export_source.py
scripts/installed_nexus.py
scripts/launcher_web.py
scripts/recommended_setup.py
scripts/launcher_ui/index.html
scripts/launcher_ui/launcher.css
scripts/launcher_ui/launcher.js
scripts/launcher_ui/nexus-mark.svg
scripts/launch_nexus.py
scripts/windows_assets.json
scripts/windows_provision.py
scripts/comfy_setup.py
tests/__init__.py
tests/test_build_windows.py
tests/test_export_source.py
tests/test_installed_nexus.py
tests/test_launcher_web.py
tests/test_recommended_setup.py
tests/test_windows_provision.py
tests/test_v11_models.py
tests/test_comfy_setup.py
tests/test_v111_model_store.py
""".splitlines()[1:])

# This app artwork was visually reviewed; any update requires a new review.
BINARY_SHA256 = {
    "installer/Nexus.ico": "71ac1845bba7a3a24242db31a9de6b96505e7c5c646eb5abea2d4df80cd7a372",
    "installer/SetupPanel.png": "9660dfea0fa3f358f7feec04aa11f2aeddfee0d60473191884ad56aa3e2f5d63",
    "installer/SetupMark.png": "59b601beaddf6361caa6e933321d9dd8cfd9f9e06c2efacd620299d02fc68584",
    "frontend/src/assets/hero.png": "881ffbcaafc212e49addad08846a5b82761355fa20624253af3477ba33262c5c",
}

RULES = {
    "credential-prefix": re.compile(
        r"\b(?:github_pat_\w{20,}|gh[pousr]_[a-z0-9]{20,}|sk-(?:proj-)?[\w-]{20,}"
        r"|hf_[a-z0-9]{20,}|AIza[\w-]{20,}|(?:AKIA|ASIA)[a-z0-9]{16}|xox[baprs]-[\w-]{12,})\b", re.I),
    "private-key": re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
    "credential-literal": re.compile(
        r'''\b\w*(?:api_?key|access_?token|auth_?token|client_?secret|password|passwd|secret)\w*["']?\s*[:=]\s*["'][^"'\r\n]{6,}["']''', re.I),
    "url-credentials": re.compile(r"\bhttps?://[^\s/\x22\x27:@]+:[^\s/\x22\x27@]+@", re.I),
    "owner-path": re.compile(
        r"(?:\b[a-z]:[\\/]+Users[\\/]+|/(?:Users|home)/)[\w.% -]+[\\/]"
        r"|\b[a-z]:[\\/]+AI(?=[\\/\s\x22\x27),]|$)", re.I),
    "private-ip": re.compile(r"\b(?:192\.168\.|10\.\d{1,3}\.|172\.(?:1[6-9]|2[0-9]|3[01])\.)\d{1,3}\.\d{1,3}\b"),
    "binary-control": re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"),
}

# Exact fingerprints for reviewed negative test cases; no file-wide exemptions.
FIXTURE_LINES = {
    ("backend/tests/test_doctor.py", "credential-literal"): {
        "a2db10d3ad5dc12290b56dbf426caf53a6dd80f0658db6ade5a29e5b67fb19bf"},
    ("backend/tests/test_doctor.py", "private-ip"): {
        "ce68924312c5c5fdcb77ceceae379d3ad1ca7027fe38a3de91cdc6323d09d487",
        "de88755501ce896279777c0c47e499adccc79c7fe83eeffc281938af8f55e2cb"},
    ("backend/tests/test_narration_evaluation.py", "private-ip"): {
        "2930cf5bfd6608d2be4ee27c8a84a94c2f2b680c8730ec66f038a00812195486"},
    ("backend/tests/test_narration_evaluation.py", "url-credentials"): {
        "6eb4182097e0edddaeeb4b84f4d4a5904fc3b3296b3fe94826ba45000d875725"},
    ("tests/test_installed_nexus.py", "url-credentials"): {
        "635330a3f84720abbd0c413aa262726cce65051eb9736d759a7d0bd64f523988",
        "e95a143e0a2570c52245faa3f63b43ed729c9dd2078c73eed92d450f38eae73d"},  # rejected .invalid dashboard origin fixture
}

# Change only the export, never the live checkout. An empty folder setting
# allows reuse of a running endpoint; otherwise configure a portable install.
LEGACY_COMFY_DEFAULT = b'    "comfy_dir": r"C:' + rb'\AI",'
COMFY_EXPORT_EDITS = {
    "backend/app/settings.py": ((LEGACY_COMFY_DEFAULT, b'    "comfy_dir": "",'),),
    "backend/app/comfy.py": (
        (LEGACY_COMFY_DEFAULT, b'    "comfy_dir": "",'),
        (b'"""ComfyUI client for the user\'s existing install (C:' + rb'\\AI by default).',
         b'"""ComfyUI client for a configured local install.'),
        (b"Uses the Qwen-Image 2.1 UC pipeline that Hermes validated on this machine:",
         b"This workflow expects a compatible Qwen-Image 2.1 pipeline:"),
        (b"running, it is started with the same flags as `run_hermes_local_images.bat`",
         b"running, it can be started from the configured portable installation"),
    ),
}


class ExportError(Exception):
    """Only safe, repository-relative diagnostics may reach the CLI."""


@dataclass
class Plan:
    files: dict[str, bytes]
    missing: list[str]


def is_reparse(info: stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read_candidate(root: Path, name: str) -> bytes | None:
    path = root
    try:
        parts = name.split("/")
        for part in parts[:-1]:
            path /= part
            info = path.lstat()
            if is_reparse(info) or stat.S_ISLNK(info.st_mode):
                raise ExportError(f"{name}: symbolic link or reparse point")
            if not stat.S_ISDIR(info.st_mode):
                raise ExportError(f"{name}: parent is not a directory")
        path /= parts[-1]
        info = path.lstat()
        if is_reparse(info) or stat.S_ISLNK(info.st_mode):
            raise ExportError(f"{name}: symbolic link or reparse point")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ExportError(f"{name}: expected a regular, non-linked file")
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ExportError(f"{name}: file exceeds review size limit")
        return data
    except FileNotFoundError:
        return None
    except OSError:
        raise ExportError(f"{name}: could not read this file") from None


def audit_candidate(name: str, data: bytes) -> bytes:
    if name in BINARY_SHA256:
        if sha256(data).hexdigest() != BINARY_SHA256[name]:
            raise ExportError(f"{name}: reviewed binary hash changed")
        return data
    for old, new in COMFY_EXPORT_EDITS.get(name, ()):
        data = data.replace(old, new, 1)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ExportError(f"{name}: expected UTF-8 text") from None
    for number, line in enumerate(text.split("\n"), 1):
        for rule, pattern in RULES.items():
            if pattern.search(line):
                fingerprint = sha256(line.strip().encode()).hexdigest()
                if fingerprint not in FIXTURE_LINES.get((name, rule), ()):
                    raise ExportError(f"{name}:{number}: {rule}")
    return data


def plan_export(root: Path, *, preview: bool = False) -> Plan:
    files, missing = {}, []
    for name in SOURCE_FILES:
        data = read_candidate(root, name)
        if data is None:
            missing.append(name)
        else:
            files[name] = audit_candidate(name, data)
    if missing and not preview:
        raise ExportError("missing required inputs:\n  " + "\n  ".join(missing))
    if not files:
        raise ExportError("no approved files found")
    return Plan(files, missing)


def write_export(root: Path, output: Path, plan: Plan) -> None:
    if output == root or output.is_relative_to(root) or root.is_relative_to(output):
        raise ExportError("output must be outside the checkout")
    try:
        output.mkdir()  # Exclusive: an existing output is always refused.
    except OSError:
        raise ExportError("output already exists or its parent is unavailable") from None
    try:
        for name, data in plan.files.items():
            target = output / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
    except BaseException:
        shutil.rmtree(output)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="source checkout (defaults to this script's repository)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="scan without writing files")
    mode.add_argument("--output", type=Path, help="new directory outside the checkout; parent must exist")
    parser.add_argument("--preview", action="store_true", help="scratch only: list and tolerate missing inputs")
    parser.add_argument("--list", action="store_true", help="show SHA-256 and relative path for each included file")
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ExportError("source root must be a directory")
        plan = plan_export(root, preview=args.preview)
        if args.output is not None:
            write_export(root, args.output.resolve(), plan)
    except ExportError as exc:
        print(f"Source export refused: {exc}", file=sys.stderr)
        return 2
    except (OSError, RuntimeError):
        print("Source export refused: filesystem operation failed", file=sys.stderr)
        return 2
    if args.list:
        for name, data in plan.files.items():
            print(f"{sha256(data).hexdigest()}  {name}")
    label = "PREVIEW" if args.preview else "Source export"
    operation = "checked" if args.check else "wrote"
    print(f"{label}: {operation} {len(plan.files)} files; {len(plan.missing)} required files missing.")
    for name in plan.missing:
        print(f"  missing: {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
