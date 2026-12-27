"""Offline release/launcher tests: run directly, without app/conftest imports."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest
import json
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def load_script(name):
    file = ROOT / 'scripts' / f'{name}.py'
    if not file.is_file():
        raise AssertionError(f'{name} implementation is missing')
    spec = importlib.util.spec_from_file_location(name, file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class LauncherTests(unittest.TestCase):
    def test_project_venv_commands_and_clean_child_environment(self):
        launch = load_script('launch_nexus')
        env = launch.child_environment({'Path': 'kept', 'PYTHONPATH': 'bad', 'pythonhome': 'bad', 'NEXUS_API_PORT': '1', 'NEXUS_DB_PATH': 'bad', 'OLLAMA_HOST': '0.0.0.0:1'})
        self.assertFalse(any(k.upper() in {'PYTHONPATH', 'PYTHONHOME', 'NEXUS_DB_PATH'} for k in env))
        self.assertEqual(env['Path'], 'kept')
        self.assertEqual(env['NEXUS_API_PORT'], '8420')
        self.assertEqual(env['NEXUS_UI_PORT'], '5173')
        self.assertEqual(env['OLLAMA_HOST'], '127.0.0.1:11434')
        commands = launch.service_commands(ROOT, node='node.exe', ollama='ollama.exe')
        self.assertEqual(Path(commands['backend'][0]), ROOT / 'backend/venv/Scripts/python.exe')
        self.assertEqual(commands['backend'][1:5], ['-E', '-m', 'uvicorn', 'app.main:app'])
        self.assertIn(str(ROOT / 'backend'), commands['backend'])
        self.assertEqual(commands['backend'][-4:], ['--host', '127.0.0.1', '--port', '8420'])
        self.assertEqual(commands['ui'], ['node.exe', str(ROOT / 'frontend/scripts/serve-ui.mjs')])
        self.assertEqual(commands['ollama'], ['ollama.exe', 'serve'])


    def test_listener_ownership_health_and_private_bind_are_required(self):
        launch = load_script('launch_nexus')
        commands = launch.service_commands(ROOT, node='C:/node.exe', ollama='C:/ollama.exe')
        self.assertEqual(launch.classify_service('backend', [], commands, None), 'missing')
        row = {'port': 8420, 'pid': 123, 'address': '127.0.0.1', 'exe': commands['backend'][0], 'argv': commands['backend']}
        self.assertEqual(launch.classify_service('backend', [row], commands, {'status': 'ok'}), 'owned-healthy')
        self.assertEqual(launch.classify_service('backend', [row], commands, None), 'owned-unhealthy')
        self.assertEqual(launch.classify_service('backend', [{**row, 'address': '0.0.0.0'}], commands, {'status': 'ok'}), 'conflict')
        self.assertEqual(launch.classify_service('backend', [{**row, 'argv': ['python', '-m', 'http.server']}], commands, {'status': 'ok'}), 'conflict')
        self.assertEqual(launch.classify_service('backend', [{**row, 'pid': 999}, row], commands, {'status': 'ok'}), 'conflict')
        ui = {'port': 5173, 'pid': 456, 'address': '0.0.0.0', 'exe': commands['ui'][0], 'argv': commands['ui']}
        health = {'service': 'nexus-production-ui', 'pid': 456, 'dist': str(ROOT / 'frontend/dist'), 'apiOrigin': 'http://127.0.0.1:8420'}
        self.assertEqual(launch.classify_service('ui', [ui], commands, health), 'owned-healthy')
        self.assertEqual(launch.classify_service('ui', [ui], commands, {**health, 'pid': 999}), 'owned-unhealthy')

    def test_preflight_in_empty_checkout_distinguishes_missing_prerequisites(self):
        launch = load_script('launch_nexus')
        with tempfile.TemporaryDirectory() as directory:
            report = launch.preflight(Path(directory), inspect_services=False)
            by_name = {item['name']: item for item in report['checks']}
            self.assertEqual(by_name['python-runtime']['status'], 'missing-runtime')
            self.assertEqual(by_name['compiled-ui']['status'], 'missing-build')
            self.assertEqual(by_name['models']['status'], 'not-checked')
            self.assertFalse(report['ready'])
            self.assertFalse(list(Path(directory).iterdir()))

    def test_real_check_cli_does_not_import_app_connect_or_start_services(self):
        launch = load_script('launch_nexus')
        guard = r"""
import sys, runpy, subprocess, socket
class AppBlocker:
    def find_spec(self, fullname, *args):
        if fullname == 'app' or fullname.startswith('app.'):
            raise AssertionError('application imported during check')
sys.meta_path.insert(0, AppBlocker())
def denied(*args, **kwargs): raise AssertionError('network/service startup during check')
socket.socket.connect = denied
socket.getaddrinfo = denied
original = subprocess.Popen
def guarded(args, *a, **kw):
    # Dependency/version and Windows listener metadata probes are allowed;
    # starting servers, shell or package installers is not.
    text = ' '.join(map(str, args))
    if any(s in text for s in ['uvicorn app.main', 'serve-ui.mjs', 'ollama.exe serve', 'pip install', 'npm install']):
        raise AssertionError('service/install subprocess during check')
    return original(args, *a, **kw)
subprocess.Popen = guarded
sys.argv = [sys.argv[1], '--check', '--offline', '--json']
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        result = subprocess.run([sys.executable, '-E', '-c', guard, str(ROOT / 'scripts/launch_nexus.py')], capture_output=True, text=True, env=launch.child_environment(), timeout=30)
        self.assertIn(result.returncode, (0, 2), result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['mode'], 'check')
        self.assertFalse(report['services_started'])
        self.assertEqual({x['name']: x['status'] for x in report['checks']}['models'], 'not-checked')


    def test_windows_venv_redirector_listener_is_owned_only_with_exact_parent(self):
        launch = load_script('launch_nexus')
        with tempfile.TemporaryDirectory() as directory:
            # The launcher canonicalizes its root before building process paths.
            # Keep the synthetic listener metadata on that same resolved path;
            # Windows CI may place its temp directory behind a path alias.
            root = Path(directory).resolve()
            venv_py = root / 'backend/venv/Scripts/python.exe'
            venv_py.parent.mkdir(parents=True)
            venv_py.write_bytes(b'')
            base = str(root / 'base/python.exe')
            (root / 'backend/venv/pyvenv.cfg').write_text(f'home = {root / "base"}\nexecutable = {base}\n', encoding='utf-8')
            commands = launch.service_commands(root, node='C:/node.exe', ollama='C:/ollama.exe')
            row = {'port': 8420, 'pid': 7, 'address': '127.0.0.1', 'exe': 'C:/real/python3.12.exe',
                   'argv': [base, *commands['backend'][1:]], 'parent_exe': str(venv_py)}
            self.assertEqual(launch.classify_service('backend', [row], commands, {'status': 'ok'}), 'owned-healthy')
            self.assertEqual(launch.classify_service('backend', [{**row, 'parent_exe': 'C:/other/python.exe'}], commands, {'status': 'ok'}), 'conflict')
            self.assertEqual(launch.classify_service('backend', [{**row, 'argv': [base, '-m', 'http.server']}], commands, {'status': 'ok'}), 'conflict')

    def test_isolated_instances_never_use_production_ports_and_pass_explicit_env(self):
        launch = load_script('launch_nexus')
        parse = lambda *a: launch.build_parser().parse_args(list(a))
        self.assertIsNone(launch.validate_isolation(parse()))
        self.assertIsNone(launch.validate_isolation(parse('--api-port', '8437', '--ui-port', '5187', '--data-dir', 'x', '--fake-model')))
        self.assertIsNotNone(launch.validate_isolation(parse('--api-port', '8437', '--ui-port', '5187')))
        self.assertIsNotNone(launch.validate_isolation(parse('--data-dir', 'x')))
        self.assertIsNotNone(launch.validate_isolation(parse('--fake-model', '--api-port', '8420', '--ui-port', '5187')))
        self.assertIsNotNone(launch.validate_isolation(parse('--api-port', '8437', '--ui-port', '8437', '--data-dir', 'x')))
        self.assertIsNotNone(launch.validate_isolation(parse('--api-port', '8437', '--ui-port', '5187', '--data-dir', 'x', '--start-ollama')))
        with tempfile.TemporaryDirectory() as directory:
            env = launch.child_environment({'NEXUS_FAKE_MODEL': '1'}, api_port=8437, ui_port=5187, data_dir=directory, fake_model=True)
            self.assertEqual(Path(env['NEXUS_DB_PATH']), Path(directory).resolve() / 'nexus.db')
            self.assertEqual((env['NEXUS_API_PORT'], env['NEXUS_UI_PORT'], env['NEXUS_FAKE_MODEL']), ('8437', '5187', '1'))
        self.assertNotIn('NEXUS_FAKE_MODEL', launch.child_environment({'NEXUS_FAKE_MODEL': '1'}))

    def test_semantic_status_is_optional_and_tolerates_a_missing_cli(self):
        launch = load_script('launch_nexus')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(launch.semantic_status(root, sys.executable, launch.child_environment())[0], 'not-checked')
            (root / 'backend/app').mkdir(parents=True)
            (root / 'backend/app/__init__.py').write_text('')
            (root / 'backend/app/semantic_recall.py').write_text('print("no cli here")\n')
            self.assertEqual(launch.semantic_status(root, sys.executable, launch.child_environment())[0], 'not-checked')
            (root / 'backend/app/semantic_recall.py').write_text('import json; print(json.dumps({"status": "model_missing", "model_dir": "m"}))\n')
            status, detail = launch.semantic_status(root, sys.executable, launch.child_environment())
            self.assertEqual(status, 'model-missing')
            self.assertIn('No download', detail)


class ReleaseTests(unittest.TestCase):
    def test_archive_allowlist_excludes_private_state_and_includes_runtime_manifests(self):
        release = load_script('build_release')
        import zipfile
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'checkout'
            allowed = ['Start-Nexus-Dungeon.bat', 'README.md', 'CONTRIBUTING.md', 'scripts/launch_nexus.py', 'scripts/build_release.py', 'backend/app/main.py', 'backend/requirements.txt', 'backend/requirements-semantic.txt', 'backend/scripts/script-runtime/package.json', 'backend/scripts/script-runtime/package-lock.json', 'backend/scripts/script-runtime/runner.mjs', 'backend/scripts/script-runtime/worker.mjs', 'Enable-Phone-Access.bat', 'frontend/package.json', 'frontend/package-lock.json', 'frontend/index.html', 'frontend/src/App.tsx', 'frontend/dist/index.html', 'frontend/dist/assets/app.js', 'frontend/scripts/serve-ui.mjs', 'companion/manifest.json']
            denied = ['.env', 'tokens.json', 'backend/data/nexus.db', 'backend/data/nexus.db-wal', 'backend/backups/story.zip', 'backend/models/weights.gguf', 'backend/venv/python.exe', 'backend/app/__pycache__/main.pyc', 'backend/app/.env', 'backend/app/tokens.json', 'backend/tests/test_private.py', 'backend/scripts/script-runtime/node_modules/quickjs/file.js', 'frontend/node_modules/package/index.js', 'frontend/dist/assets/app.js.map', 'frontend/dist/.env', 'frontend/src/working.test.ts', 'frontend/e2e/private.spec.ts', 'frontend/shots/private.png', 'docs/evidence/log.txt', 'scripts/scratch.py', 'tests/fixture.json', 'backend/scripts/script-runtime/serve_test.py', 'backend/scripts/script-runtime/ui-smoke.mjs', 'backend/app/test_helper.py', 'docs/private.log']
            for name in allowed + denied:
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text('fixture ' + name, encoding='utf-8')
            output = Path(directory) / 'snapshot.zip'
            result = release.build_release(root, output, '0.1.0-test', build_ui=False)
            with zipfile.ZipFile(output) as archive:
                names = set(archive.namelist())
                self.assertEqual(names, set(allowed) | {'RELEASE-MANIFEST.json'})
                manifest = json.loads(archive.read('RELEASE-MANIFEST.json'))
                self.assertEqual(manifest['instructions'], 'CONTRIBUTING.md')
                self.assertIn('CONTRIBUTING.md', names)
                self.assertEqual(manifest['version'], '0.1.0-test')
                self.assertTrue(manifest['snapshot'])
                self.assertFalse(manifest['ui_built_this_run'])
                for item in manifest['files']:
                    self.assertEqual(hashlib.sha256(archive.read(item['path'])).hexdigest(), item['sha256'])
            self.assertEqual(result['sha256'], hashlib.sha256(output.read_bytes()).hexdigest())
            self.assertIn(result['sha256'], output.with_suffix('.zip.sha256').read_text())

    def test_release_rejects_missing_compiled_ui_invalid_version_and_overwrite(self):
        release = load_script('build_release')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, 'version'):
                release.build_release(root, root / 'out.zip', '../bad', build_ui=False)
            with self.assertRaisesRegex(RuntimeError, 'compiled|dist'):
                release.build_release(root, root / 'out.zip', '0.1.0', build_ui=False)
            (root / 'frontend/dist').mkdir(parents=True)
            (root / 'frontend/dist/index.html').write_text('fixture')
            (root / 'out.zip').write_bytes(b'existing release')
            with self.assertRaises(FileExistsError):
                release.build_release(root, root / 'out.zip', '0.1.0', build_ui=False)
            self.assertEqual((root / 'out.zip').read_bytes(), b'existing release')

if __name__ == '__main__':
    unittest.main(verbosity=2)
