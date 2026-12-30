"""Offline checks for the installer build (no application imports)."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))


class PayloadTests(unittest.TestCase):
    def test_source_snapshot_excludes_private_data_and_fixtures(self):
        from build_windows import copy_tree

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'source'
            public = ['main.py', 'routers/story.py', 'adapters/fake_adapter.py']
            private = ['.env', 'game.db', 'data/client.py', 'fixtures/story.py',
                       'tests/regression.py', 'test_repro.py', '__pycache__/main.pyc',
                       'models/model.py', 'backups/account.py', 'tokens/keys.py']
            for rel in public + private:
                path = src / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture', encoding='ascii')
            dest = root / 'payload'
            copy_tree(src, dest, {'.py'})
            self.assertEqual(sorted(public), sorted(p.relative_to(dest).as_posix()
                                                    for p in dest.rglob('*') if p.is_file()))

    def test_missing_launcher_fails_before_creating_build_or_output(self):
        from build_windows import build

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'source'
            output = Path(tmp) / 'release'
            work = Path(tmp) / 'scratch'
            with self.assertRaisesRegex(FileNotFoundError, 'installed_nexus.py'):
                build(root, work, output, '1.0.0', None)
            self.assertFalse(output.exists())
            self.assertFalse(work.exists())

    def test_semantic_runtime_installs_only_hash_locked_wheels_and_checks_imports(self):
        from unittest.mock import patch
        import build_windows as builder

        lock = Path(__file__).resolve().parents[1] / 'backend/requirements-semantic-windows.txt'
        python = Path('runtime/python/python.exe')
        env = {'PATH': 'fixture'}
        with patch.object(builder, 'run') as run:
            builder.install_semantic_runtime(python, lock, env)
            builder.verify_semantic_runtime(python, env)
        install = run.call_args_list[0].args[0]
        self.assertEqual(install[0], python)
        self.assertIn('--require-hashes', install)
        self.assertIn('--no-deps', install)
        self.assertIn('--only-binary=:all:', install)
        self.assertEqual(install[-2:], ['-r', lock])
        self.assertEqual(len(run.call_args_list), 3)
        for call in run.call_args_list[1:]:
            args = call.args[0]
            self.assertEqual(args[:4], [python, '-I', '-B', '-c'])
            for module in ('onnxruntime', 'numpy', 'tokenizers', 'sherpa_onnx'):
                self.assertIn(module, args[-1])
        self.assertIn('backend/requirements-semantic-windows.txt', builder.SOURCE_FILES)
        rows = [row for row in lock.read_text().splitlines() if row and not row.startswith('#')]
        self.assertTrue(all(__import__('re').fullmatch(r'[a-z0-9-]+==[0-9.]+ --hash=sha256:[a-f0-9]{64}', row) for row in rows))

    def test_local_test_uses_separate_output_and_install_identity(self):
        from build_windows import installer_profile

        self.assertEqual(installer_profile(False), ('NEXUS-Dungeon-Setup', ()))
        self.assertEqual(installer_profile(True), ('NEXUS-Dungeon-Local-Test-Setup', ('/DLocalTest=1',)))

    def test_build_identity_matches_staged_inputs_and_has_no_local_paths(self):
        from build_windows import make_build_info, write_build_info
        from datetime import datetime, timezone
        import json

        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp)
            (snapshot / 'frontend').mkdir()
            (snapshot / 'frontend/app.js').write_bytes(b'current')
            (snapshot / 'launcher.py').write_bytes(b'launcher')
            now = datetime(2026, 11, 30, 18, 0, 0, tzinfo=timezone.utc)
            files = ('launcher.py', 'frontend/app.js')
            info = make_build_info(snapshot, files, '1.1.3.2', local_test=True, now=now)
            self.assertEqual(info, make_build_info(snapshot, reversed(files), '1.1.3.2',
                                                   local_test=True, now=now))
            self.assertRegex(info['source_digest'], r'^[a-f0-9]{64}$')
            self.assertEqual(info['built_at'], '2026-11-30T18:00:00Z')
            self.assertEqual(info['channel'], 'local-test')
            self.assertIn(info['source_digest'][:12], info['build_id'])
            payload = snapshot / 'payload'
            payload.mkdir()
            write_build_info(payload, info)
            raw = (payload / 'build-info.json').read_text(encoding='utf-8')
            self.assertEqual(json.loads(raw), info)
            self.assertNotIn(str(snapshot), raw)
            (snapshot / 'frontend/app.js').write_bytes(b'new')
            self.assertNotEqual(make_build_info(snapshot, files, '1.1.3.2', local_test=True,
                                                now=now)['build_id'], info['build_id'])

    def test_launcher_assets_are_explicit_and_distribution_rejects_extras(self):
        from build_windows import LAUNCHER_WEB_FILES, stage_launcher_web, prepare_distribution_payload

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'source'
            for rel in LAUNCHER_WEB_FILES:
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(rel.encode('ascii'))
            (root / 'scripts/launcher_ui/extra.html').write_bytes(b'unreviewed')
            payload = Path(tmp) / 'payload'
            stage_launcher_web(root, payload)
            prepare_distribution_payload(payload)
            self.assertEqual(sorted(LAUNCHER_WEB_FILES), sorted(
                p.relative_to(payload).as_posix() for p in payload.rglob('*') if p.is_file()))
            (payload / 'scripts/launcher_ui/extra.html').write_bytes(b'unreviewed')
            with self.assertRaisesRegex(ValueError, 'Non-distribution file'):
                prepare_distribution_payload(payload)

    def test_updates_from_versions_with_a_compiled_launcher(self):
        import os
        import subprocess
        from build_windows import LAUNCHER, compile_legacy_launcher, prepare_distribution_payload

        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp)
            (payload / LAUNCHER).parent.mkdir(parents=True)
            (payload / LAUNCHER).write_text('import sys; print(sys.argv[1])', encoding='ascii')
            compile_legacy_launcher(Path(sys.executable), payload, dict(os.environ))
            prepare_distribution_payload(payload)
            legacy = payload / (LAUNCHER + 'c')
            self.assertNotIn(os.fsencode(payload.name), legacy.read_bytes())
            self.assertEqual(subprocess.check_output([sys.executable, legacy, '--stop'], text=True).strip(), '--stop')
        setup = (Path(__file__).resolve().parents[1] / 'installer/NEXUS-Dungeon.iss').read_text(encoding='utf-8')
        stop = setup.split('function StopNexus', 1)[1].split('end;', 1)[0]
        self.assertIn('installed_nexus.pyc', stop)

    def test_distribution_removes_debug_artifacts_but_keeps_runtime_and_notices(self):
        from build_windows import prepare_distribution_payload

        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp)
            keep = ('frontend/dist/assets/app.js', 'backend/app/main.py',
                    'runtime/python/LICENSE.txt', 'notices/Frontend-npm.txt')
            artifacts = ('frontend/dist/assets/app.js.map', 'runtime/python/helper.PDB',
                         'runtime/python/Lib/site-packages/dep.dist-info/direct_url.json',
                         'backend/scripts/script-runtime/node_modules/dep/foo.d.ts.map')
            for item in (*keep, *artifacts):
                path = payload / item
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'fixture')
            prepare_distribution_payload(payload)
            self.assertEqual(sorted(keep), sorted(p.relative_to(payload).as_posix()
                                                  for p in payload.rglob('*') if p.is_file()))

    def test_distribution_rejects_private_input_without_deleting_it(self):
        from build_windows import prepare_distribution_payload

        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp)
            for item in ('backend/data/story.db', 'frontend/src/Reader.tsx',
                         'scripts/.env.local', 'PROJECT_STATE.md', 'archive/source.zip'):
                with self.subTest(item=item):
                    path = payload / item
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'private fixture')
                    with self.assertRaisesRegex(ValueError, 'Non-distribution file'):
                        prepare_distribution_payload(payload)
                    self.assertEqual(path.read_bytes(), b'private fixture')
                    path.unlink()


if __name__ == '__main__':
    unittest.main()
