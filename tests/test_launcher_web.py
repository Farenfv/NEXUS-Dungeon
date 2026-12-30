"""Launcher 2.0 HTTP API and controller tests; fixture providers only, no network beyond loopback."""
from contextlib import closing, contextmanager
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / directory) for directory in ('scripts', 'backend')]

GIB = 1 << 30
HARDWARE = {'windows': True, 'windows_build': 22631, 'arch': 'amd64', 'ram_bytes': 32 * GIB,
            'ram_available_bytes': 20 * GIB, 'cpu_features': ('SSE4.2', 'AVX2'), 'cpu_logical': 16,
            'disk_free_bytes': 200 * GIB, 'gpu': 'Fixture GPU', 'gpu_vendor': 'NVIDIA', 'vram_bytes': 16 * GIB,
            'nvidia_cuda': True, 'amd_vulkan': False, 'backend_candidate': 'CUDA'}


def fixture_snapshot(launcher, app_state='Installed', webview_state='Ready'):
    CS = launcher.ComponentStatus
    checks = {'app': CS(app_state, 'Required entry points found.', r'C:\private\install'),
              'webview': CS(webview_state, 'The host detected WebView2.'),
              'runtime': CS('Missing', 'Managed runtime not detected.', r'C:\private\runtime', 2_000_000),
              'narrator': CS('Listed', 'private:story listed.', 'http://127.0.0.1:24181', 42),
              'semantic': CS('Missing', 'Missing model file.', r'C:\private\semantic', 90_000_000),
              'images': CS('Unknown', 'Service not probed.'),
              'voice': CS('Missing', 'Kokoro missing.', r'C:\private\voice', 360_000_000)}
    return lambda *args, **kwargs: (checks, (360_000_000, 800_000_000))


class Harness:
    """A real LauncherServer on an ephemeral loopback port around a controller with fixture seams."""

    def __init__(self, data, *, preview=False, app_state='Installed', webview_state='Ready'):
        import installed_nexus as launcher
        import launcher_web
        import windows_provision as provision
        self.launcher, self.web, self.provision = launcher, launcher_web, provision
        self.patches = [patch.object(launcher, 'component_snapshot', side_effect=fixture_snapshot(launcher, app_state, webview_state)),
                        patch.object(provision, 'hardware', return_value=dict(HARDWARE)),
                        patch.object(provision, 'ollama_setting', return_value=''),
                        patch.dict(os.environ, USERPROFILE=str(data.parent / 'fixture-home')),
                        patch.object(launcher, 'Services', side_effect=AssertionError('no provider or app start in API tests'))]
        for item in self.patches:
            item.start()
        self.controller = launcher_web.LauncherController(launcher, data, preview=preview,
                                                          picker=lambda *a: None, opener=lambda path: None)
        self.server = launcher_web.LauncherServer(self.controller).start()
        self.cookie = None

    def close(self):
        self.controller.shutdown()
        self.server.stop()
        for item in reversed(self.patches):
            item.stop()

    def request(self, method, path, body=None, *, headers=None, cookie=True, origin=True, marker=True) -> tuple[int, dict, Any]:
        port = self.server.port
        sent = {'Host': f'127.0.0.1:{port}'}
        if cookie and self.cookie:
            sent['Cookie'] = self.cookie
        data = None
        if method == 'POST':
            data = json.dumps(body or {}).encode()
            sent['Content-Type'] = 'application/json'
            if origin:
                sent['Origin'] = f'http://127.0.0.1:{port}'
            if marker:
                sent['X-NEXUS-Launcher'] = '1'
        sent.update(headers or {})
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=10)) as conn:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for key, value in sent.items():
                conn.putheader(key, value)
            if data is not None:
                conn.putheader('Content-Length', str(len(data)))
            conn.endheaders(data)
            with conn.getresponse() as response:
                raw = response.read()
                try:
                    value = json.loads(raw) if raw and 'json' in (response.getheader('Content-Type') or '') else raw
                except ValueError:
                    value = raw
                return response.status, dict(response.getheaders()), value

    def login(self):
        status, headers, _ = self.request('GET', '/?launch=' + self.server.new_bootstrap(), cookie=False)
        assert status == 303, status
        self.cookie = headers['Set-Cookie'].split(';', 1)[0]
        return headers

    def action(self, action, **params):
        return self.request('POST', '/api/action', {'action': action, 'params': params})

    def wait_idle(self, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not self.controller.busy:
                return
            time.sleep(.02)
        raise AssertionError('controller stayed busy')


@contextmanager
def harness(**options):
    with tempfile.TemporaryDirectory() as folder:
        item = Harness(Path(folder) / 'data', **options)
        try:
            yield item
        finally:
            item.close()


class LauncherApiSecurity(unittest.TestCase):
    def test_bootstrap_is_single_use_and_sets_a_strict_http_only_cookie(self):
        with harness() as h:
            status, _, _ = h.request('GET', '/', cookie=False)
            self.assertEqual(status, 403)
            code = h.server.new_bootstrap()
            status, headers, _ = h.request('GET', '/?launch=' + code, cookie=False)
            self.assertEqual((status, headers['Location']), (303, '/'))
            cookie = headers['Set-Cookie']
            for flag in ('HttpOnly', 'SameSite=Strict', 'Path=/'):
                self.assertIn(flag, cookie)
            self.assertNotIn(code, cookie)
            status, _, _ = h.request('GET', '/?launch=' + code, cookie=False)
            self.assertEqual(status, 403, 'a bootstrap code must not be reusable')
            h.cookie = cookie.split(';', 1)[0]
            status, headers, body = h.request('GET', '/')
            self.assertEqual(status, 200)
            self.assertIn(b'NEXUS Dungeon Launcher', body)
            self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
            self.assertEqual(headers['X-Frame-Options'], 'DENY')

    def test_api_requires_cookie_and_exact_host(self):
        with harness() as h:
            self.assertEqual(h.request('GET', '/api/state', cookie=False)[0], 403)
            h.cookie = f'{h.server.cookie_name}=wrong-token'
            self.assertEqual(h.request('GET', '/api/state')[0], 403)
            h.login()
            self.assertEqual(h.request('GET', '/api/state')[0], 200)
            self.assertEqual(h.request('GET', '/api/state', headers={'Host': 'evil.invalid'})[0], 421)
            self.assertEqual(h.request('GET', '/api/state', headers={'Host': f'localhost:{h.server.port}'})[0], 421)
            self.assertEqual(h.request('GET', '/launcher.js', cookie=False)[0], 403)
            self.assertEqual(h.request('GET', '/../scripts/launcher_web.py')[0], 404)

    def test_cross_origin_requests_are_rejected(self):
        with harness() as h:
            h.login()
            before = h.controller.data.joinpath('launcher.json').exists()
            evil = {'Origin': 'http://127.0.0.1:1'}
            self.assertEqual(h.request('GET', '/api/state', headers=evil)[0], 403)
            self.assertEqual(h.request('GET', '/api/state', headers={'Sec-Fetch-Site': 'cross-site'})[0], 403)
            body = {'action': 'set_profile', 'params': {'profile': 'lite'}}
            self.assertEqual(h.request('POST', '/api/action', body, headers=evil)[0], 403)
            self.assertEqual(h.request('POST', '/api/action', body, origin=False)[0], 403)
            self.assertEqual(h.request('POST', '/api/action', body, marker=False)[0], 403)
            self.assertEqual(h.request('POST', '/api/action', body, headers={'Content-Type': 'text/plain'})[0], 415)
            self.assertEqual(h.request('POST', '/api/action', body, cookie=False)[0], 403)
            self.assertEqual(h.controller.data.joinpath('launcher.json').exists(), before)
            status, _, _ = h.request('POST', '/api/action', body)
            self.assertEqual(status, 200)
            self.assertEqual(h.launcher.read_launcher(h.controller.data), {'hardware_profile': 'lite'})

    def test_request_size_and_method_limits(self):
        with harness() as h:
            h.login()
            self.assertEqual(h.request('PUT', '/api/action')[0], 405)
            big = {'action': 'select_starter', 'params': {'label': 'x' * (70 * 1024)}}
            self.assertEqual(h.request('POST', '/api/action', big)[0], 413)


class LauncherApiBehaviour(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('NEXUS_RECOMMENDED_CHROME'), 'opt-in disposable Chrome smoke')
    def test_browser_comfy_folder_picker_reuses_without_a_download_confirmation(self):
        with harness() as h:
            h.controller.start_detect()
            h.wait_idle()
            folder = h.controller.data / 'Portable Comfy fixture'
            for relative in ('python_embeded/python.exe', 'ComfyUI/main.py', 'ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py',
                             'ComfyUI/models/vae/fixture'):
                file = folder / relative
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b'fixture')
            h.controller.picker = lambda *args: str(folder)
            origin = f'http://127.0.0.1:{h.server.port}'
            script = r"""
const { chromium } = require('./frontend/node_modules/playwright');
(async () => {
  const browser = await chromium.launch({channel: 'chrome', args: ['--disable-gpu']});
  try {
    const page = await browser.newPage({viewport: {width: 1080, height: 750}});
    await page.route('**/*', r => r.request().url().startsWith(process.argv[1] + '/') ? r.continue() : r.abort());
    await page.goto(process.argv[2]);
    await page.getByRole('button', {name: 'Models', exact: true}).click();
    const setup = page.getByRole('button', {name: 'Set up ComfyUI…', exact: true});
    if (await page.getByRole('button', {name: 'Use this folder', exact: true}).count()) throw Error('duplicate setup button');
    const response = page.waitForResponse(async r => r.url().endsWith('/api/action') &&
      r.request().postDataJSON()?.action === 'images_install');
    await setup.click();
    const result = await response;
    if (!result.ok() || result.request().postDataJSON().params.mode !== 'reuse') throw Error(await result.text());
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
            with patch.object(h.controller.comfy, 'MODELS', (('vae', 'fixture', '', 7, ''),)), \
                    patch.object(h.controller.comfy, 'install', side_effect=AssertionError('never download or run fixture')):
                result = subprocess.run(['node', '-e', script, origin, origin + '/?launch=' + h.server.new_bootstrap()],
                                        cwd=ROOT, capture_output=True, text=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                h.wait_idle()
                self.assertEqual(h.launcher.read_launcher(h.controller.data)['comfy_dir'], str(folder))

    def test_stopped_ollama_detects_exact_meromero_files_without_starting_or_downloading(self):
        import hashlib

        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            store = h.controller.data / 'test-model-store'
            name = h.provision.MEROMERO['model']
            repo, tag = name.rsplit(':', 1)
            manifest = store / 'manifests' / repo / tag
            manifest.parent.mkdir(parents=True)
            (store / 'blobs').mkdir()

            def pin(content, media):
                digest = hashlib.sha256(content).hexdigest()
                file = store / 'blobs' / ('sha256-' + digest)
                file.write_bytes(content)
                return file, {'digest': 'sha256:' + digest, 'size': len(content), 'mediaType': media}

            _, config = pin(b'{}', 'application/vnd.docker.container.image.v1+json')
            weights, layer = pin(b'GGUF fixture only', 'application/vnd.ollama.image.model')
            manifest.write_text(json.dumps({'schemaVersion': 2, 'config': config, 'layers': [layer]}), encoding='utf-8')
            h.launcher.update_launcher(h.controller.data, model_dir=str(store))
            with patch.object(h.launcher, 'call', side_effect=AssertionError('a selected stopped store needs no HTTP probe')):
                status, _, body = h.request('GET', '/api/models')
                self.assertEqual(status, 200)
                self.assertFalse(body['port_known'])
                self.assertFalse(body['inventory'], 'server tag inventory has not been observed')
                row = next(r for r in body['rows'] if r['id'] == name)
                self.assertEqual(row['status'], 'Files present · Ollama offline')
                self.assertTrue(row['installed'])
                self.assertFalse(row['can_download'])
                self.assertTrue(row['can_remove'])
                self.assertFalse(row['can_details'])
                self.assertEqual(h.action('models_download', name=name)[0], 409)
                weights.unlink()
                row = next(r for r in h.request('GET', '/api/models')[2]['rows'] if r['id'] == name)
                self.assertTrue(row['incomplete'])
                self.assertFalse(row['installed'])
                self.assertTrue(row['can_download'])

    def test_uninstall_offline_default_checks_source_and_confirmation(self):
        from unittest.mock import Mock
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            store = h.controller.data / 'models'
            store.mkdir(parents=True)
            name = 'fixture:7b'
            local = [name, 'other:3b']
            h.launcher.update_launcher(h.controller.data, model_dir=str(store),
                                       default_model={'model': name, 'keep_existing': True},
                                       optimized_narrator={'model': name, 'context': 8192})
            services = Mock(api=None, ollama_store=store)
            services.use_ollama.return_value = 24181
            with (patch.object(h.launcher, 'Services', return_value=services),
                  patch.object(h.launcher, 'call', side_effect=lambda *a, **kw: {'models': [{'name': n} for n in local]}),
                  patch.object(h.provision, 'offline_model_inventory', return_value=(store, {name: True})),
                  patch.object(h.provision, 'delete_model', side_effect=lambda base, target: local.remove(target)) as delete):
                for invalid in (True, 0, 262145, 32000.5):
                    self.assertEqual(h.action('models_context', name=name, context=invalid)[0], 400)
                for context in (16384, 65536, 262144):
                    self.assertEqual(h.action('models_context', name=name, context=context)[0], 200)
                    saved = h.launcher.read_launcher(h.controller.data)
                    self.assertEqual(h.provision.setup_context(local, name, config=saved), context)
                    row = next(r for r in h.controller.models()['rows'] if r['id'] == name)
                    self.assertEqual(row['context'], context)
                services.use_ollama.assert_not_called()
                self.assertEqual(h.action('models_remove', name=name)[0], 409)
                delete.assert_not_called()
                self.assertEqual(h.action('models_remove', name=name, confirm_default=True)[0], 200)
                h.wait_idle()
                self.assertEqual(h.controller.operation.state, 'completed')
                delete.assert_called_once_with('http://127.0.0.1:24181', name)
                self.assertEqual(local, ['other:3b'])
                config = h.launcher.read_launcher(h.controller.data)
                self.assertNotIn('optimized_narrator', config)
                self.assertNotIn('narrator_contexts', config)
                self.assertEqual(config['default_model']['model'], 'other:3b')

    def test_models_download_while_offline_with_existing_library(self):
        from unittest.mock import Mock
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            name = 'qwen2.5:3b-instruct-q4_K_M'
            store = h.controller.data / 'models'
            store.mkdir(parents=True)
            h.launcher.update_launcher(h.controller.data, model_dir=str(store))
            services = Mock(api=None, ollama_store=store)
            services.use_ollama.return_value = 24181
            local = ['qwen2.5:7b']
            def pull(base, model, progress, cancel):
                self.assertEqual(model, name)
                local.append(model)
            def tags(*args, **kwargs):
                return {'models': [{'name': n} for n in local]}
            with (patch.object(h.launcher, 'Services', return_value=services),
                  patch.object(h.launcher, 'call', side_effect=tags),
                  patch.object(h.provision, 'offline_model_inventory', return_value=(store, {local[0]: True})),
                  patch.object(h.provision, 'present_store_models', side_effect=lambda folder, names: names),
                  patch.object(h.provision, 'pull_model', side_effect=pull) as download):
                rows = h.request('GET', '/api/models')[2]['rows']
                self.assertEqual(sum(r['can_download'] for r in rows), 12)
                self.assertEqual(next(r['context'] for r in rows if r['id'] == name), 122880)
                self.assertEqual(h.action('models_download', name=name, optimize=True, context=65536)[0], 200)
                h.wait_idle()
                self.assertEqual(h.controller.operation.state, 'completed')
                self.assertTrue(services.use_ollama.call_args.kwargs['allow_provision'])
                download.assert_called_once()
                self.assertEqual(h.provision.setup_context(local, name, config=h.launcher.read_launcher(h.controller.data)), 65536)
                self.assertEqual(h.launcher.read_launcher(h.controller.data)['default_model'],
                                 {'model': name, 'keep_existing': True})
                self.assertEqual(local, ['qwen2.5:7b', name])

    def test_catalog_update_only_after_opt_in_and_preserves_offline_cache(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            wp = h.provision
            feed = {'revision': 3, 'models': [dict(wp.STORY_CATALOG['models'][3], model='fixture:9b')]}
            with patch.object(wp, 'fetch_story_catalog', return_value=feed) as fetch:
                self.assertEqual(h.action('catalog_update')[0], 200)
                fetch.assert_not_called()
                self.assertEqual(h.action('catalog_update', enabled=True)[0], 200)
                self.assertEqual(h.action('catalog_update')[0], 200)
                fetch.assert_called_once()
                self.assertEqual(h.action('models_download', name='fixture:9b', revision=1)[0], 409)
                fetch.side_effect = OSError('offline')
                self.assertEqual(h.action('catalog_update', force=True)[0], 503)
                self.assertEqual(h.action('catalog_update', enabled=False)[0], 200)
                self.assertEqual(h.action('catalog_update', force=True)[0], 200)
                self.assertEqual(fetch.call_count, 2)
                config = h.launcher.read_launcher(h.controller.data)
                self.assertEqual(wp.current_story_catalog(config), feed)
                self.assertEqual(wp.setup_context(['other', 'fixture:9b'], 'fixture:9b', config=config), 122880)
                config['optimized_narrator'] = {'model': 'fixture:9b', 'context': 8192}
                self.assertEqual(wp.setup_context([], 'fixture:9b', config=config), 122880)
                self.assertFalse(config['catalog_auto'])
                h.launcher.Services.assert_not_called()

    def test_app_update_checks_only_after_opt_in_and_remembers_the_answer(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            h.controller._build = {'version': '1.1.3.9', 'build_id': 'fixture', 'channel': 'release'}
            updates = lambda: h.request('GET', '/api/state')[2]['updates']
            feed = {'version': '1.1.3.10', 'name': '1.1.3 beta 9'}
            with patch.object(h.provision, 'fetch_app_release', return_value=feed) as fetch:
                self.assertIsNone(updates()['auto'])
                self.assertEqual(h.action('app_update')[0], 200)
                self.assertEqual(h.action('app_update', force=True)[0], 200)
                self.assertEqual(h.action('app_update', enabled='yes')[0], 400)
                self.assertEqual(h.action('app_update', enabled=False)[0], 200)
                fetch.assert_not_called()
                self.assertIs(updates()['auto'], False)

                self.assertEqual(h.action('app_update', enabled=True)[0], 200)
                self.assertEqual(h.action('app_update')[0], 200)
                fetch.assert_called_once()
                self.assertEqual(updates()['available'], '1.1.3 beta 9')
                self.assertEqual(updates()['url'], 'https://github.com/Farenfv/NEXUS-Dungeon/releases')

                fetch.side_effect = OSError('offline')
                self.assertEqual(h.action('app_update', force=True)[0], 503)
                self.assertEqual(updates()['available'], '1.1.3 beta 9')

                h.controller._build = {'version': '1.1.3.10', 'build_id': 'fixture', 'channel': 'release'}
                self.assertIsNone(updates()['available'])
                h.controller._build = {'version': '1.1.3', 'build_id': 'dev', 'channel': 'development'}
                self.assertIsNone(updates()['available'])

                h.controller._build = {'version': '1.1.3.9', 'build_id': 'fixture', 'channel': 'release'}
                self.assertEqual(h.action('app_update', enabled=False)[0], 200)
                self.assertIsNone(updates()['available'])
                h.launcher.Services.assert_not_called()

    def test_app_update_ignores_a_damaged_saved_release(self):
        with harness() as h:
            h.login()
            h.launcher.update_launcher(h.controller.data, update_auto=True, update_checked='soon', update_release={'version': 5})
            updates = h.request('GET', '/api/state')[2]['updates']
            self.assertEqual((updates['auto'], updates['checked'], updates['available']), (True, None, None))

    def test_app_release_file_is_strictly_validated(self):
        import windows_provision as wp
        published = json.loads((ROOT / 'latest-release.json').read_text(encoding='utf-8'))
        self.assertEqual(wp.check_app_release(published), published)
        for value in (None, [], {}, {'version': '1.2.3.4'}, {'version': '1.2.3', 'name': 'x'},
                      {'version': '1.2.3.4', 'name': ''}, {'version': '1.2.3.4', 'name': 'x' * 41},
                      {'version': '1.2.3.4', 'name': 'a\nb'}, {'version': 1, 'name': 'x'},
                      {'version': '1.2.3.4\n', 'name': 'x'}, {'version': '1.2.3.4', 'name': 'x', 'url': 'https://example.com'}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                wp.check_app_release(value)
        self.assertTrue(wp.newer_version('1.1.3.12', '1.1.3.9'))
        self.assertFalse(wp.newer_version('1.1.3.12', '1.1.3.12'))
        self.assertFalse(wp.newer_version('1.1.3.12', None))
        self.assertFalse(wp.newer_version('1.1.3.12', 'unknown'))

    def test_curated_narrators_filter_by_hardware_and_validate_ids(self):
        import windows_provision as wp
        for vram, expected in ((0, wp.QWEN_HERETIC), (8, 'qwen3.5:4b'), (12, wp.EPIGON), (16, wp.RPBIZKIT)):
            choices = wp.story_choices(dict(HARDWARE, vram_bytes=vram * GIB), {})
            self.assertEqual([r['model'] for r in choices if r['recommended']], [expected])
            for row in choices:
                wp._pull_endpoint('http://127.0.0.1:11434', row['model'])
                self.assertEqual(wp.setup_context([], row['model']), 122880)
        self.assertFalse(wp.story_choices(dict(HARDWARE, disk_free_bytes=1), {}))
        for invalid in ({'model': 'a:cloud'}, {'model': 'fake/remote:latest'}, {'model': 'https://example.com'},
                        {'context': 0}, {'bytes': True}, {'label': 'bad\nlabel'}):
            with self.assertRaises(ValueError):
                wp.check_story_catalog({'revision': 2, 'models': [dict(wp.STORY_CATALOG['models'][0], **invalid)]})

    def test_ultra_catalog_keeps_previous_choices_and_rejects_stale_cache(self):
        import windows_provision as wp
        from recommended_setup import _pins
        old = {'revision': 1, 'models': wp.STORY_CATALOG['models'][2:]}
        rows = wp.story_choices(HARDWARE, {'story_catalog': old})
        names = [r['model'] for r in rows]
        self.assertEqual(names[:4], [wp.RPBIZKIT, wp.KERBEROS, wp.MEROMERO['model'], wp.ORION['model']])
        self.assertEqual(len(set(names)), 12)
        self.assertTrue(set(names).issubset(_pins(wp)))
        self.assertEqual([r['context'] for r in rows[:4]], [32768, 32768, 122880, 122880])
        for settings in ({'vram_bytes': 12 * GIB}, {'ram_available_bytes': 7 * GIB},
                         {'ram_bytes': 24 * GIB}, {'disk_free_bytes': 15 * GIB}):
            limited = wp.story_choices(dict(HARDWARE, **settings), {})
            self.assertFalse({wp.RPBIZKIT, wp.KERBEROS}.intersection(r['model'] for r in limited))

    def test_stopped_explicit_ollama_does_not_offer_download_on_unknown_inventory(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            h.launcher.update_launcher(h.controller.data, ollama_address='http://127.0.0.1:24181')
            with patch.object(h.launcher, 'call', side_effect=OSError('offline')) as calls, \
                    patch.object(h.provision, 'default_model_dir', side_effect=AssertionError('do not inspect an unrelated store')):
                body = h.request('GET', '/api/models')[2]
                name = h.provision.MEROMERO['model']
                row = next(r for r in body['rows'] if r['id'] == name)
                self.assertEqual(row['status'], 'Unknown')
                self.assertFalse(row['can_download'])
                self.assertEqual(h.action('models_download', name=name)[0], 409)
                self.assertEqual({call.args[:2] for call in calls.call_args_list}, {(24181, '/api/version')})

    def test_picked_complete_comfy_folder_is_reused_even_without_detected_gpu(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            h.controller.hardware = dict(HARDWARE, nvidia_cuda=False)
            folder = h.controller.data / 'Custom portable folder'
            for relative in ('python_embeded/python.exe', 'ComfyUI/main.py', 'ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py'):
                target = folder / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'not executed')
            model = folder / 'ComfyUI' / 'models' / 'vae' / 'test-model'
            model.parent.mkdir(parents=True)
            model.write_bytes(b'abc')
            with patch.object(h.controller.comfy, 'MODELS', (('vae', model.name, '', 3, ''),)), \
                    patch.object(h.controller.comfy, 'install', side_effect=AssertionError('existing folder must not download or run')):
                status, _, plan = h.action('images_plan', folder=str(folder))
                self.assertEqual(status, 200)
                self.assertEqual((plan['mode'], plan['download_bytes'], plan['target']), ('reuse', 0, str(folder)))
                self.assertEqual(h.action('images_install', target=str(folder), mode='reuse')[0], 200)
                h.wait_idle()
                self.assertEqual(h.launcher.read_launcher(h.controller.data)['comfy_dir'], str(folder))
                self.assertEqual(h.request('GET', '/api/state')[2]['operation']['state'], 'completed')
                self.assertEqual(model.read_bytes(), b'abc')
                model.unlink()
                self.assertEqual(h.action('images_install', target=str(folder), mode='reuse')[0], 409)

    def test_online_comfy_folder_completion_requires_explicit_download_mode(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            folder = h.controller.data / 'New portable folder'
            with patch.object(h.controller.comfy, 'install', side_effect=AssertionError('no download was authorized')):
                self.assertEqual(h.action('images_install', target=str(folder))[0], 400)
                self.assertEqual(h.action('images_install', target=str(folder), mode='reuse')[0], 409)
                self.assertNotIn('comfy_dir', h.launcher.read_launcher(h.controller.data))

    def test_state_json_shape_and_honest_build_and_hardware(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            status, _, state = h.request('GET', '/api/state')
            self.assertEqual(status, 200)
            for key in ('build', 'hardware', 'profile', 'starter', 'components', 'operation', 'history',
                        'can_play', 'play_blocker', 'updates', 'preview', 'session'):
                self.assertIn(key, state)
            self.assertTrue(state['build']['build_id'])
            self.assertEqual((state['updates']['auto'], state['updates']['checked'], state['updates']['available']), (None, None, None))
            self.assertEqual([c['key'] for c in state['components']],
                             ['app', 'webview', 'runtime', 'narrator', 'semantic', 'comfyui', 'illustrations', 'voice'])
            states = {c['key']: c['state'] for c in state['components']}
            self.assertEqual(states['app'], 'Ready')
            self.assertEqual(states['runtime'], 'Missing')
            self.assertEqual(states['narrator'], 'Ready')
            for card in state['components']:
                self.assertTrue(card['actions'], card['key'])
                self.assertIn(card['tone'], {'good', 'warn', 'bad', 'muted', 'active'})
            self.assertEqual(state['hardware']['gpu'], 'Fixture GPU')
            self.assertEqual(state['hardware']['vram_bytes'], 16 * GIB)
            self.assertEqual(state['profile']['suggested'], 'ultra')
            self.assertEqual([o['key'] for o in state['profile']['options']], ['low_end', 'lite', 'balanced', 'ultra'])
            self.assertEqual(state['profile']['context']['default'], 32768)
            self.assertTrue(state['can_play'])
            self.assertEqual(state['history'][0]['state'], 'completed')

    def test_play_is_blocked_without_webview_and_in_preview(self):
        with harness(webview_state='Unavailable') as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            status, _, body = h.action('play')
            self.assertEqual(status, 409)
            self.assertIn('WebView2', body['error'])
            cards = {c['key']: c for c in h.request('GET', '/api/state')[2]['components']}
            self.assertEqual(cards['webview']['state'], 'Missing')
            self.assertIn('repair_info', [a['id'] for a in cards['webview']['actions']])
        with harness(preview=True) as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            with patch.object(h.provision, 'provision_ollama', side_effect=AssertionError('preview must not provision')):
                for action in ('play', 'runtime_install', 'voice_install', 'models_download', 'images_install'):
                    status, _, body = h.action(action)
                    self.assertEqual(status, 403, action)
                    self.assertIn('Preview', body['error'])
            self.assertFalse(h.request('GET', '/api/state')[2]['can_play'])

    def test_dispatch_runs_existing_functions_in_a_worker_with_progress(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            seen = {}
            main = threading.get_ident()

            def verify(data, progress, cancel, **options):
                seen.update(data=data, options=options, thread=threading.get_ident())
                progress('Checking existing managed Ollama files…', .5)
                return data / 'ollama.exe'

            with patch.object(h.provision, 'provision_ollama', side_effect=verify):
                status, _, body = h.action('runtime_verify')
                self.assertEqual(status, 200)
                self.assertEqual(body['operation']['action'], 'runtime_verify')
                h.wait_idle()
            self.assertEqual(seen['options'], {'offline_only': True})
            self.assertEqual(seen['data'], h.controller.data)
            self.assertNotEqual(seen['thread'], main)
            state = h.request('GET', '/api/state')[2]
            self.assertEqual(state['operation']['state'], 'completed')
            self.assertEqual(state['operation']['phase'], 'verifying')
            self.assertIn('not started', state['operation']['message'])
            self.assertEqual(h.action('no_such_action')[0], 404)
            self.assertEqual(h.request('POST', '/api/action', {'action': '../etc', 'params': {}})[0], 404)
            self.assertEqual(h.action('set_profile', profile='mega')[0], 400)

    def test_failure_is_friendly_first_with_technical_details_and_retry(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            error = h.provision.ProvisionError('fixture managed runtime is not installed')
            with patch.object(h.provision, 'provision_ollama', side_effect=error) as call:
                h.action('runtime_verify')
                h.wait_idle()
                card = next(c for c in h.request('GET', '/api/state')[2]['components'] if c['key'] == 'runtime')
                self.assertEqual(card['state'], 'Failed')
                self.assertEqual(card['last']['message'], 'fixture managed runtime is not installed')
                self.assertIn('ProvisionError', card['last']['technical'])
                self.assertEqual(card['actions'][0]['id'], 'retry')
                self.assertEqual(h.action('retry', component='runtime')[0], 200)
                h.wait_idle()
                self.assertEqual(call.call_count, 2)

    def test_cancel_stops_a_running_download_and_reports_bytes(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            started, released = threading.Event(), threading.Event()

            def download(data, progress, cancel, **options):
                progress('Downloading official Ollama ZIP (1,000 / 4,000 bytes)…', .25)
                started.set()
                assert cancel.wait(5), 'cancel event never set'
                released.set()
                raise h.provision.ProvisionCancelled('Ollama setup cancelled.')

            with patch.object(h.provision, 'provision_ollama', side_effect=download):
                self.assertEqual(h.request('POST', '/api/cancel')[0], 409, 'nothing to cancel yet')
                self.assertEqual(h.action('runtime_install')[0], 200)
                self.assertTrue(started.wait(5))
                op = h.request('GET', '/api/state')[2]['operation']
                self.assertEqual((op['state'], op['phase'], op['bytes_done'], op['bytes_total']),
                                 ('running', 'downloading', 1000, 4000))
                self.assertTrue(op['cancellable'])
                card = next(c for c in h.request('GET', '/api/state')[2]['components'] if c['key'] == 'runtime')
                self.assertEqual(card['state'], 'Downloading')
                self.assertEqual(h.action('runtime_verify')[0], 409, 'one operation at a time')
                status, _, body = h.request('POST', '/api/cancel')
                self.assertEqual(status, 200)
                self.assertTrue(released.wait(5))
                h.wait_idle()
            op = h.request('GET', '/api/state')[2]['operation']
            self.assertEqual(op['state'], 'cancelled')
            self.assertIn('resume', op['message'])

    def test_profile_skip_and_source_changes_only_touch_launcher_settings(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            data = h.controller.data
            self.assertEqual(h.action('set_profile', profile='balanced')[0], 200)
            self.assertEqual(h.action('skip', component='app')[0], 400)
            self.assertEqual(h.action('skip', component='voice')[0], 200)
            cards = {c['key']: c for c in h.request('GET', '/api/state')[2]['components']}
            self.assertEqual(cards['voice']['state'], 'Optional – skipped')
            self.assertEqual(h.action('models_source', mode='server', address='https://remote.invalid:11434')[0], 400)
            self.assertEqual(h.action('models_source', mode='server', address='localhost:24181')[0], 200)
            h.wait_idle()
            self.assertEqual(h.launcher.read_launcher(data), {'hardware_profile': 'balanced', 'skipped_components': ['voice'],
                                                              'ollama_address': 'http://127.0.0.1:24181'})
            self.assertEqual(h.action('set_profile', profile='automatic')[0], 200)
            self.assertNotIn('hardware_profile', h.launcher.read_launcher(data))
            self.assertFalse((data / 'nexus.db').exists())

    def test_redacted_diagnostics_omit_paths_and_model_names(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            status, _, diag = h.request('GET', '/api/diagnostics')
            self.assertEqual(status, 200)
            self.assertIn('Narrator: Listed', diag['redacted'])
            self.assertIn('Build:', diag['redacted'])
            for private in ('private', 'C:\\', '24181', str(h.controller.data)):
                self.assertNotIn(private, diag['redacted'])
            self.assertIn('private', diag['technical'])
            self.assertEqual(len(diag['friendly']), 8)

    def test_pick_and_open_folder_use_injected_native_seams(self):
        with harness() as h:
            h.login()
            h.controller.picker = lambda kind, title, initial=None: rf'C:\chosen\{kind}'
            status, _, body = h.action('pick', kind='gguf')
            self.assertEqual((status, body['path']), (200, r'C:\chosen\gguf'))
            self.assertEqual(h.action('pick', kind='exe')[0], 400)
            opened = []
            h.controller.opener = opened.append
            h.controller.data.mkdir(parents=True, exist_ok=True)
            self.assertEqual(h.action('open_path', key='data')[0], 200)
            self.assertEqual(opened, [str(h.controller.data)])
            self.assertEqual(h.action('open_path', key='logs')[0], 404, 'missing folders are not created')


class PlaySession(unittest.TestCase):
    def test_cancelled_play_releases_processes_even_if_reader_started_during_cancel(self):
        from unittest.mock import Mock

        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            spawning = threading.Event()
            services = Mock(ollama_store=None, children={})

            def launch(data, services, rec, progress, cancel, **options):
                services.children['desktop'] = Mock()
                spawning.set()
                assert cancel.wait(5), 'fixture never received Play cancellation'
                return True

            with (patch.object(h.launcher, 'Services', return_value=services),
                  patch.object(h.launcher, 'launch_session', side_effect=launch)):
                self.assertEqual(h.action('play')[0], 200)
                self.assertTrue(spawning.wait(5))
                self.assertEqual(h.request('POST', '/api/cancel')[0], 200)
                h.wait_idle()
                self.assertEqual(h.controller.state()['operation']['state'], 'cancelled')
                services.close.assert_called_once()
                self.assertIsNone(h.controller.services)
                self.assertTrue(h.controller.events.empty(), 'cancelled Play must not hide the launcher')

    def test_play_uses_shared_launch_session_then_reader_close_stops_services(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()

            class Process:
                def __init__(self):
                    self.code = None
                    self.pid = 0

                def poll(self):
                    return self.code

            closed = []

            class FakeServices:
                def __init__(self, data):
                    self.data, self.children, self.ollama_store = data, {}, None

                def close(self):
                    closed.append(True)

            def launch(data, services, rec, progress, cancel, *, stage, on_port):
                on_port(24181)
                stage('narrator')
                progress('Opening NEXUS Dungeon…', None)
                services.children.update(backend=Process(), reader=Process(), desktop=Process())
                launch.services = services
                return True

            with (patch.object(h.launcher, 'Services', FakeServices),
                  patch.object(h.launcher, 'launch_session', side_effect=launch) as shared):
                self.assertEqual(h.action('play')[0], 200)
                h.wait_idle()
                deadline = time.monotonic() + 5
                while h.controller.session != 'running' and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(h.controller.session, 'running')
                self.assertEqual(shared.call_args.args[0], h.controller.data)
                self.assertEqual(h.controller.events.get(timeout=2), 'opened')
                self.assertEqual(h.action('play')[0], 409, 'a second Play is refused while running')
                self.assertEqual(h.action('set_profile', profile='lite')[0], 409)
                launch.services.children['desktop'].code = 0  # the player closed the reader
                h.controller.tick()
                self.assertEqual(h.controller.events.get(timeout=5), 'restore')
            self.assertEqual(closed, [True])
            self.assertEqual(h.controller.session, 'idle')
            self.assertIn('stopped', h.controller.notice['text'])

    def test_failed_play_drops_services_that_never_opened_the_reader(self):
        with harness() as h:
            h.login()
            h.controller.start_detect()
            h.wait_idle()
            closed = []

            class FakeServices:
                def __init__(self, data):
                    self.children, self.ollama_store = {}, None

                def close(self):
                    closed.append(True)

            failure = RuntimeError('The selected local Ollama server is offline or has no local models. Nothing was downloaded.')
            with (patch.object(h.launcher, 'Services', FakeServices),
                  patch.object(h.launcher, 'launch_session', side_effect=failure)):
                h.action('play')
                h.wait_idle()
                time.sleep(.1)
            self.assertEqual(closed, [True])
            self.assertIsNone(h.controller.services)
            self.assertEqual(h.controller.session, 'idle')
            state = h.request('GET', '/api/state')[2]
            self.assertEqual(state['operation']['state'], 'failed')
            self.assertIn('Nothing was downloaded', state['operation']['message'])
            self.assertTrue(state['can_play'])


class OperationProgress(unittest.TestCase):
    def test_bytes_speed_and_eta_from_existing_progress_labels(self):
        import launcher_web
        op = launcher_web.Operation('op-1', 'voice_install', 'Voice', 'voice')
        clock = iter([100.0, 102.0, 104.0])
        with patch.object(launcher_web.time, 'monotonic', side_effect=lambda: next(clock)):
            op.progress('Downloading Kokoro (1,000,000 / 5,000,000 bytes)', .14)
            op.progress('Downloading Kokoro (2,000,000 / 5,000,000 bytes)', .28)
            op.progress('Downloading Kokoro (3,000,000 / 5,000,000 bytes)', .42)
        snap = op.snapshot()
        self.assertEqual((snap['bytes_done'], snap['bytes_total'], snap['bytes_estimated']), (3_000_000, 5_000_000, False))
        self.assertAlmostEqual(snap['speed'], 500_000)
        self.assertAlmostEqual(snap['eta'], 4.0)
        comfy = launcher_web.Operation('op-2', 'images_install', 'ComfyUI', 'images')
        comfy.progress('Downloading qwen — 1.00 of 4.00 GB', .25)
        self.assertTrue(comfy.snapshot()['bytes_estimated'])
        pull = launcher_web.Operation('op-3', 'models_download', 'Pull', 'narrator', expected_bytes=1000)
        pull.progress('pulling 1a2b3c', .5)
        self.assertEqual((pull.snapshot()['bytes_done'], pull.snapshot()['phase']), (500, 'downloading'))

    def test_restarted_download_resets_speed_samples(self):
        import launcher_web
        op = launcher_web.Operation('op-1', 'runtime_install', 'Ollama', 'runtime')
        op.progress('Downloading official Ollama ZIP (900 / 1,000 bytes)…', .9)
        op.progress('Restarting Ollama ZIP download (0 / 1,000 bytes)…', 0)
        self.assertEqual(len(op.samples), 1)
        self.assertIsNone(op.snapshot()['speed'])


class DesktopHostContract(unittest.TestCase):
    def test_closing_launcher_host_leaves_gameplay_and_instance_until_reader_closes(self):
        import installed_nexus as launcher
        import launcher_web
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as folder:
            data, host = Path(folder) / 'data', Path(folder) / 'host.exe'
            host.touch()
            proc = Mock(pid=101)
            host_closed = threading.Event()
            proc.poll.side_effect = lambda: 0 if host_closed.is_set() else None
            desktop = Mock(pid=102)
            reader_closed = threading.Event()
            desktop.poll.side_effect = lambda: 0 if reader_closed.is_set() else None
            backend, ui = Mock(), Mock()
            backend.poll.return_value = ui.poll.return_value = None
            services = Mock(ollama_store=None, children={'desktop': desktop, 'backend': backend, 'reader': ui})
            controller = launcher_web.LauncherController(launcher, data)
            controller.hardware, controller.checked = dict(HARDWARE), True
            controller.statuses, _ = fixture_snapshot(launcher)()
            stopped, result = threading.Event(), []

            def run():
                try:
                    result.append(launcher_web.web_launcher(launcher, data, host=host))
                finally:
                    stopped.set()

            def wait_for(predicate):
                deadline = time.monotonic() + 3
                while not predicate() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(predicate())

            with (patch.object(launcher_web, 'LauncherController', return_value=controller),
                  patch.object(controller, 'start_detect'), patch.object(controller, '_scan'),
                  patch.object(launcher, 'Services', return_value=services) as make_services,
                  patch.object(launcher, 'launch_session', return_value=True) as play,
                  patch.object(launcher, 'OwnedJob'),
                  patch.object(launcher_web.subprocess, 'run', return_value=Mock(returncode=0)),
                  patch.object(launcher_web.subprocess, 'Popen', return_value=proc) as make_window,
                  patch.object(launcher_web, 'hide_window') as hide,
                  patch.object(launcher_web, 'restore_window', return_value=True) as restore):
                loop = threading.Thread(target=run)
                loop.start()
                try:
                    wait_for(lambda: make_window.call_count == 1)
                    controller.dispatch('play', {})
                    wait_for(lambda: controller.session == 'running')
                    wait_for(lambda: hide.call_count == 1)
                    hide.assert_called_once_with(proc.pid)
                    host_closed.set()
                    self.assertFalse(stopped.wait(.7), 'closing the launcher stopped its gameplay supervisor')
                    services.close.assert_not_called()
                    with launcher.Instance(data) as lock:
                        self.assertFalse(lock.acquired)

                    self.assertEqual(launcher_web.web_launcher(launcher, data, host=host), 0)
                    wait_for(lambda: restore.call_count == 1)
                    restore.assert_called_once_with(desktop.pid)

                    make_services.assert_called_once_with(data)
                    make_window.assert_called_once()
                    play.assert_called_once()

                    reader_closed.set()
                    self.assertTrue(stopped.wait(4))
                    self.assertEqual(result, [0])
                    services.close.assert_called_once()
                    with launcher.Instance(data) as lock:
                        self.assertTrue(lock.acquired)
                finally:
                    host_closed.set()
                    reader_closed.set()
                    loop.join(5)

    def test_missing_host_or_webview_falls_back_to_the_classic_launcher(self):
        import installed_nexus as launcher
        import launcher_web
        with tempfile.TemporaryDirectory() as folder:
            data, host = Path(folder) / 'data', Path(folder) / 'NEXUS-Dungeon.exe'
            with patch.object(launcher_web.subprocess, 'Popen', side_effect=AssertionError('no window')) as window:
                self.assertIsNone(launcher_web.web_launcher(launcher, data, host=host))
                host.write_bytes(b'fixture host; must not run')
                with patch.object(launcher_web.subprocess, 'run', return_value=type('R', (), {'returncode': 2})()) as check:
                    self.assertIsNone(launcher_web.web_launcher(launcher, data, host=host))
                self.assertEqual(check.call_args.args[0], [host, '--check-runtime'])
                window.assert_not_called()
            self.assertFalse(data.exists(), 'fallback must not take the instance lock or create data')
        with (patch.object(sys, 'argv', ['installed_nexus.py', '--classic-launcher', '--data-dir', 'unused']),
              patch.object(launcher, 'gui', return_value=0) as classic,
              patch.object(launcher_web, 'web_launcher', side_effect=AssertionError('classic flag bypasses WebView2')) as web):
            self.assertEqual(launcher.main(), 0)
        classic.assert_called_once()
        web.assert_not_called()

    def test_reader_arguments_unchanged_and_launcher_mode_is_restricted(self):
        source = (ROOT / 'installer/NexusDesktop.cs').read_text(encoding='utf-8')
        self.assertIn('url.PathAndQuery != "/"', source)  # reader still accepts only the root path
        self.assertIn('"--launcher"', source)
        self.assertIn('"?launch="', source)
        for restriction in ('IsWebMessageEnabled = false', 'AreHostObjectsAllowed = false',
                            'CoreWebView2PermissionState.Deny', 'AreDevToolsEnabled = false'):
            self.assertIn(restriction, source)

    def test_launcher_ui_files_exist_and_reference_only_self(self):
        import launcher_web
        for name, _ in launcher_web.STATIC.values():
            text = (launcher_web.UI_DIR / name).read_text(encoding='utf-8')
            self.assertNotRegex(text, r'https?://(?!127\.0\.0\.1|www\.w3\.org/2000/svg)')


if __name__ == '__main__':
    unittest.main()
