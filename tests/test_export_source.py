"""Offline integration tests for the audited source-export CLI."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/export_source.py"


class ExportSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.root = self.workspace / "checkout"
        self.root.mkdir()
        self.output = self.workspace / "output"

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-E", str(SCRIPT), "--root", str(self.root), *map(str, args)],
            cwd=self.workspace, capture_output=True, text=True, timeout=20,
        )

    def test_preview_copies_only_explicit_names_from_current_worktree(self):
        expected = {"README.md": b"# Source\r\n", "backend/app/turns.py": b"# untracked source\n",
                    "frontend/src/components/CanonControls.tsx": b"// current source\n"}
        for name, data in expected.items():
            self.write(name, data)
        for name in (".git/objects/hidden", "docs/evidence/notes.md", "backend/data/nexus.db",
                     "backend/app/private.py", "backend/tests/test_private.py", "frontend/src/secret.svg",
                     "frontend/shots/cover.png", "frontend/node_modules/package/index.js",
                     "backend/models/test.gguf", "backend/venv/python.exe", "backend/app/.env",
                     "frontend/e2e/zz-shots.spec.ts", "frontend/package-lock.copy.json"):
            self.write(name, b"not source")
        result = self.run_cli("--preview", "--output", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PREVIEW", result.stdout)
        self.assertIn("3 files", result.stdout)
        files = {path.relative_to(self.output).as_posix(): path.read_bytes()
                 for path in self.output.rglob("*") if path.is_file()}
        self.assertEqual(files, expected)

    def test_preview_contains_adaptive_runtime_dependencies(self):
        paths = (
            "backend/app/experiences.py",
            "backend/app/import_compatibility.py",
            "backend/app/narrative_status.py",
            "backend/app/routers/manuscript.py",
            "frontend/src/components/AidDiagnostics.tsx",
            "frontend/src/components/NarrativePassage.tsx",
            "frontend/src/components/PassageTypeface.tsx",
            "frontend/src/components/narrative-passage.css",
            "frontend/src/components/narrativeStructure.ts",
            "frontend/src/components/adaptive/WorldWorkspace.tsx",
            "frontend/src/components/adaptive/WorldEconomy.tsx",
            "frontend/src/components/adaptive/useWorldEconomy.ts",
            "frontend/src/components/adaptive/RoleplayWorkspace.tsx",
            "frontend/src/components/adaptive/RpgWorkspace.tsx",
            "frontend/src/components/adaptive/rpg-workspace.css",
            "frontend/src/components/adaptive/SceneProposal.tsx",
            "frontend/src/components/adaptive/roleplayDialogue.ts",
            "frontend/src/components/adaptive/roleplay-workspace.css",
            "frontend/src/components/adaptive/world-workspace.css",
            "frontend/src/components/adaptive/useBranchMemory.ts",
            "frontend/src/usePassageTypeface.ts",
            "frontend/src/useReaderFollow.ts",
        )
        for name in paths:
            self.write(name, b"adaptive runtime fixture\n")
        result = self.run_cli("--preview", "--output", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in paths:
            self.assertEqual((self.output / name).read_bytes(), b"adaptive runtime fixture\n")

    def test_private_release_export_contains_beta_regressions_and_privacy_guide(self):
        paths = (
            "backend/tests/test_discover_adult_preference.py",
            "backend/tests/test_offline_transport_checkpoint.py",
            "docs/PRIVACY.md",
            "frontend/e2e/31-manuscript-workspace.spec.ts",
            "frontend/e2e/32-world-simulation.spec.ts",
            "frontend/e2e/33-character-roleplay.spec.ts",
            "backend/tests/test_character_roleplay.py",
            "backend/tests/test_manuscript_proposal.py",
            "frontend/e2e/34-rpg-journal.spec.ts",
        )
        for name in paths:
            self.write(name, b"beta verification fixture\n")
        result = self.run_cli("--preview", "--output", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in paths:
            with self.subTest(name=name):
                self.assertEqual((self.output / name).read_bytes(), b"beta verification fixture\n")

    def test_content_rejection_reports_location_without_value_or_partial_copy(self):
        fragments = {
            "credential-literal": 'api_key = "' + 'private' + '-key-dummy"',
            "credential-prefix": "gh" + "p_" + "Z" * 36,
            "url-credentials": "https://alice:" + "dummy" + "@example.invalid",
            "owner-path": "C:/" + "Users/fixture-name/Filename",
            "private-ip": "10." + "2.3.4",
        }
        for rule, sample in fragments.items():
            with self.subTest(rule=rule):
                self.write("README.md", f"# Example\n{sample}\n".encode())
                result = self.run_cli("--preview", "--output", self.output)
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"README.md:2: {rule}", result.stderr)
                self.assertNotIn(sample, result.stdout + result.stderr)
                self.assertFalse(self.output.exists())

    def test_copy_rewrites_only_the_legacy_comfy_location_without_mutating_source(self):
        path = "backend/app/settings.py"
        old = '    "comfy_dir": r"' + 'C:' + '\\AI",'
        data = f"DEFAULTS = {{\r\n{old}\r\n}}\r\n".encode()
        original = self.write(path, data)
        result = self.run_cli("--preview", "--output", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(original.read_bytes(), data)
        self.assertEqual((self.output / path).read_bytes(), data.replace(old.encode(), b'    "comfy_dir": "",'))

    def test_binary_rename_and_modified_artwork_are_refused(self):
        for name, data in (("README.md", b"\xff\x00"), ("frontend/src/assets/hero.png", b"not the reviewed art")):
            with self.subTest(name=name):
                item = self.write(name, data)
                result = self.run_cli("--preview", "--output", self.output)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(name, result.stderr)
                self.assertFalse(self.output.exists())
                item.unlink()

    def test_missing_inputs_block_final_and_existing_outputs_are_not_overwritten(self):
        self.write("README.md", b"# Test")
        result = self.run_cli("--output", self.output)
        self.assertEqual(result.returncode, 2)
        self.assertIn("missing required inputs", result.stderr)
        self.assertFalse(self.output.exists())
        self.output.mkdir()
        marker = self.output / "keep"
        marker.touch()
        result = self.run_cli("--preview", "--output", self.output)
        self.assertEqual(result.returncode, 2)
        self.assertTrue(marker.is_file())
        self.assertFalse((self.output / "README.md").exists())

    def test_linked_inputs_and_inside_checkout_output_are_refused(self):
        original = self.write("README.md", b"# Test")
        result = self.run_cli("--preview", "--output", self.root / "new")
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.root / "new").exists())
        linked = self.root / "backend/app/turns.py"
        linked.parent.mkdir(parents=True)
        linked.hardlink_to(original)
        result = self.run_cli("--preview", "--output", self.output)
        self.assertEqual(result.returncode, 2)
        self.assertIn("non-linked file", result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
