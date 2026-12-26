"""Recommended setup through the real launcher API, with disposable fixture paths."""
from contextlib import contextmanager
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch
import zipfile

try:
    from .test_launcher_web import GIB, ROOT, harness
except ImportError:  # unittest discovery with -s tests
    from test_launcher_web import GIB, ROOT, harness


@contextmanager
def fixture_host(**kwargs):
    with harness(**kwargs) as h, patch.object(h.launcher, 'passive_ollama', return_value=(None, None, None)), \
            patch.object(h.provision, 'default_model_dir', return_value=h.controller.data / 'model-store'), \
            patch.dict(os.environ, LOCALAPPDATA=str(h.controller.data.parent / 'appdata')):
        h.login()
        yield h


def start_checks(h):
    h.controller.start_detect()
    h.wait_idle()


class ReleaseResponse(io.BytesIO):
    status = 200
    headers = Message()


def tiny_release():
    # Synthetic inventory in the real archive format. No fixture executable is started.
    files = {'ollama.exe': b'test executable', 'lib/ollama/llama-server.exe': b'cpu',
             'lib/ollama/ggml-cpu-x64.dll': b'cpu dll'}
    cuda = {f'lib/ollama/{suffix}/ggml-cuda.dll': b'cuda dll' for suffix in ('cuda_v12', 'cuda_v13')}
    vulkan = {'lib/ollama/vulkan/ggml-vulkan.dll': b'vulkan dll'}
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, 'w') as archive:
        for name, data in {**files, **cuda, **vulkan}.items():
            archive.writestr(name, data)
    raw = payload.getvalue()
    cpu, gpu, amd = (sum(map(len, group.values())) for group in (files, cuda, vulkan))
    asset = {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), 'entries': len(files) + len(cuda) + len(vulkan),
             'expanded_bytes': cpu + gpu + amd, 'cpu_bytes': cpu, 'cuda_bytes': gpu, 'vulkan_bytes': amd}
    return {'ollama': {'tag': 'v0.40.17', 'windows': {'amd64': asset}}}, raw


def tiny_narrator(store, data=b'GGUF synthetic weights', same_size_corruption=False, *, tag='7b'):
    digest = hashlib.sha256(data).hexdigest()
    cfg = b'{}'
    cfg_digest = hashlib.sha256(cfg).hexdigest()
    path = store / f'manifests/registry.ollama.ai/library/qwen2.5/{tag}-instruct-q4_K_M'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'schemaVersion': 2, 'config': {'digest': 'sha256:' + cfg_digest, 'size': len(cfg)},
        'layers': [{'mediaType': 'application/vnd.ollama.image.model', 'digest': 'sha256:' + digest, 'size': len(data)}]}))
    blobs = store / 'blobs'
    blobs.mkdir()
    (blobs / ('sha256-' + cfg_digest)).write_bytes(cfg)
    weight = blobs / ('sha256-' + digest)
    weight.write_bytes(b'!' * len(data) if same_size_corruption else data)
    return (len(data), digest), weight


class RecommendedSetupTests(unittest.TestCase):
    def test_low_end_cpu_plan_is_passive_and_exposes_estimated_context(self):
        with fixture_host() as h:
            h.provision.hardware.return_value.update(ram_bytes=8 * GIB, ram_available_bytes=4 * GIB,
                vram_bytes=512 << 20, nvidia_cuda=False, backend_candidate='CPU')
            start_checks(h)
            status, _, plan = h.action('recommended_plan')
            self.assertEqual(status, 200, plan)
            rows = {row['key']: row for row in plan['rows']}
            self.assertEqual(plan['profile'], 'low_end')
            self.assertTrue(rows['runtime']['path'].endswith('-amd64-cpu'))
            self.assertEqual(rows['narrator']['model'], 'qwen2.5:1.5b-instruct-q4_K_M')
            self.assertEqual(rows['narrator']['context_tokens'], 122880)
            for key in ('images', 'voice', 'semantic'):
                self.assertFalse(rows[key]['default_selected'])
            self.assertFalse(h.controller.data.exists())

    def test_image_download_requires_explicit_opt_in_at_api(self):
        import recommended_setup as setup

        for include in ([], ['images']):
            with self.subTest(include=include), fixture_host() as h:
                start_checks(h)
                _, _, plan = h.action('recommended_plan')
                self.assertEqual(plan['rows'][-1]['mode'], 'install')
                self.assertFalse(plan['rows'][-1]['default_selected'])
                with (patch.object(h.provision, 'provision_ollama', side_effect=setup.SetupError('inert runtime fixture')),
                      patch.object(setup.Job, '_images', return_value='fixture image step') as images):
                    params = {'review': plan['review'], 'exclude': ['voice', 'semantic']}
                    if include:
                        params['include'] = include
                    self.assertEqual(h.action('recommended_install', **params)[0], 200)
                    h.wait_idle()
                    self.assertEqual(images.call_count, int(bool(include)))
                    _, _, state = h.request('GET', '/api/state')
                    self.assertEqual(state['recommended_setup']['rows'][-1]['state'], 'verified' if include else 'skipped')

    def test_insufficient_image_space_leaves_narration_runnable(self):
        with fixture_host() as h:
            h.provision.hardware.return_value['disk_free_bytes'] = 10 * GIB
            start_checks(h)
            status, _, plan = h.action('recommended_plan')
            self.assertEqual(status, 200, plan)
            self.assertEqual(plan['rows'][1]['mode'], 'install')
            self.assertEqual(plan['rows'][-1]['mode'], 'manual')
            self.assertIn('space', plan['rows'][-1]['note'])
            self.assertEqual(h.action('recommended_install', review=plan['review'], include=['images'])[0], 409)

    def test_fresh_cpu_bundle_installs_exact_small_narrator_then_verifies_offline(self):
        import recommended_setup as setup

        weights = b'GGUF synthetic weights'
        tag = 'qwen2.5:1.5b-instruct-q4_K_M'
        pin = (len(weights), hashlib.sha256(weights).hexdigest())
        release, zip_bytes = tiny_release()
        with fixture_host() as h:
            data = h.controller.data
            store = data / 'model-store'
            exe = data / 'providers/ollama/v0.40.17-amd64-cpu/ollama.exe'
            h.provision.hardware.return_value.update(ram_bytes=8 * GIB, ram_available_bytes=4 * GIB,
                vram_bytes=0, nvidia_cuda=False, backend_candidate='CPU')
            services = Mock(ollama_store=store)
            def use_runtime(cancel, progress, provision, *, reuse, require_models):
                self.assertEqual(provision(), exe)
                self.assertEqual(exe.read_bytes(), b'test executable')
                self.assertFalse(reuse or require_models or cancel.is_set())
                return 24817
            def pull(base, name, progress, cancel):
                self.assertEqual((base, name), ('http://127.0.0.1:24817', tag))
                tiny_narrator(store, tag='1.5b')
            services.use_ollama.side_effect = use_runtime
            with (patch.dict(setup._QWEN, {'1.5b': pin}),
                  patch.object(h.provision, '_manifest', return_value=release),
                  patch.object(h.provision, '_open_release', side_effect=lambda *a, **k: ReleaseResponse(zip_bytes)) as download,
                  patch.object(h.provision, 'pull_model', side_effect=pull) as model_pull,
                  patch.object(h.launcher, 'call', return_value={'models': [{'name': tag}]}),
                  patch.object(h.launcher, 'Services', return_value=services)):
                start_checks(h)
                for mode in ('install', 'verify'):
                    status, _, plan = h.action('recommended_plan')
                    self.assertEqual(status, 200, plan)
                    self.assertEqual([(r['mode'], r['model']) for r in plan['rows'][:2]], [(mode, ''), (mode, tag)])
                    self.assertEqual(h.action('recommended_install', review=plan['review'])[0], 200)
                    h.wait_idle()
                    _, _, state = h.request('GET', '/api/state')
                    self.assertEqual(state['operation']['state'], 'completed', state['operation'])
                    self.assertEqual([r['state'] for r in state['recommended_setup']['rows']],
                                     ['verified', 'verified', 'skipped', 'skipped', 'skipped'])
                self.assertEqual(download.call_count, 1)
                self.assertEqual(model_pull.call_count, 1)
                services.close.assert_called_once()
                self.assertEqual(h.provision.setup_context([tag], None), 122880)
                self.assertFalse((data / 'launcher.json').exists())
                self.assertFalse((data / 'nexus.db').exists())

    def test_review_is_read_only_and_a_profile_change_invalidates_consent(self):
        with fixture_host() as h:
            start_checks(h)
            status, _, review = h.action('recommended_plan')
            self.assertEqual(status, 200, review)
            self.assertEqual(review['profile'], 'ultra')
            self.assertEqual(review['gpu'], 'nvidia')
            self.assertFalse(h.controller.data.exists(), 'review may not create directories or select settings')
            self.assertEqual(h.action('set_profile', profile='lite')[0], 200)
            self.assertEqual(h.action('recommended_install', review=review['review'])[0], 409)
            status, _, changed = h.action('recommended_plan')
            self.assertEqual(status, 200, changed)
            self.assertEqual(changed['profile'], 'lite')
            self.assertNotEqual(changed['review'], review['review'])

    def test_preview_cannot_install_recommended_setup(self):
        with harness(preview=True) as h:
            h.login()
            self.assertEqual(h.action('recommended_install', review='irrelevant')[0], 403)

    def test_amd_and_skip_options_are_reflected_in_the_review(self):
        with fixture_host() as h:
            hw = dict(h.provision.hardware(h.controller.data), gpu_vendor='AMD', nvidia_cuda=False, amd_vulkan=True,
                      vram_bytes=12 * GIB, backend_candidate='Vulkan')
            h.provision.hardware.return_value = hw
            start_checks(h)
            self.assertEqual(h.action('skip', component='illustrations')[0], 200)
            status, _, review = h.action('recommended_plan')
            self.assertEqual(status, 200, review)
            self.assertEqual((review['profile'], review['gpu']), ('balanced', 'amd'))
            rows = {row['key']: row for row in review['rows']}
            self.assertEqual(rows['images']['mode'], 'skip')
            self.assertEqual(rows['narrator']['mode'], 'install')
            self.assertGreater(rows['narrator']['download_bytes'], 0)

    def test_manual_illustration_package_changes_review_without_changing_ollama_target(self):
        with fixture_host() as h:
            start_checks(h)
            _, _, auto = h.action('recommended_plan')
            self.assertEqual(h.action('recommended_gpu', gpu='amd')[0], 200)
            _, _, amd = h.action('recommended_plan')
            self.assertEqual(amd['gpu'], 'amd')
            self.assertEqual(amd['rows'][0], auto['rows'][0])
            self.assertIn('detected', amd['rows'][-1]['note'])
            self.assertEqual(h.action('recommended_install', review=auto['review'])[0], 409)
            self.assertEqual(h.launcher.read_launcher(h.controller.data), {'recommended_image_gpu': 'amd'})

    def test_semantic_memory_resumes_a_short_download_without_replacing_final_files(self):
        import recommended_setup as setup
        from app import semantic_recall as semantic

        binary = b'pin-backed semantic file'
        part, requests = 7, []

        def open_asset(req, **kwargs):
            offset = req.get_header('Range')
            requests.append(offset)
            body = ReleaseResponse(binary[:part] if offset is None else binary[part:])
            body.headers = Message()
            body.headers['Content-Length'] = str(len(binary) if offset is None else len(binary) - part)
            if offset:
                body.status = 206
                body.headers['Content-Range'] = f'bytes {part}-{len(binary)-1}/{len(binary)}'
            return body

        with fixture_host() as h, patch.object(semantic, 'MODEL_FILES', {'model_quantized.onnx': ('onnx/test.onnx', len(binary), hashlib.sha256(binary).hexdigest())}), \
                patch.object(setup, 'find_spec', return_value=object()), patch.object(setup, 'urlopen', side_effect=open_asset):
            start_checks(h)
            for expected in ('failed', 'completed'):
                code, _, review = h.action('semantic_plan')
                self.assertEqual(code, 200)
                self.assertIsInstance(review, dict)
                directory = Path(review['step']['path'])
                self.assertFalse((directory / 'model_quantized.onnx').exists())
                self.assertEqual(h.action('semantic_install', review=review['review'])[0], 200)
                h.wait_idle()
                _, _, state = h.request('GET', '/api/state')
                self.assertIsInstance(state, dict)
                self.assertEqual(state['operation']['state'], expected, state['operation'])
            self.assertEqual(requests, [None, f'bytes={part}-'])
            self.assertEqual((directory / 'model_quantized.onnx').read_bytes(), binary)

    def test_semantic_memory_has_independent_confirmed_install_and_reuses_local_files(self):
        import recommended_setup as setup
        from app import semantic_recall as semantic

        binary = b'test-model pinned data'
        digest = hashlib.sha256(binary).hexdigest()
        with fixture_host() as h, patch.object(semantic, 'MODEL_FILES', {'model_quantized.onnx': ('onnx/test.onnx', len(binary), digest)}), \
                patch.object(setup, 'find_spec', return_value=object()), \
                patch.object(setup, 'urlopen', side_effect=lambda *args, **kwargs: ReleaseResponse(binary)) as download:
            start_checks(h)
            for mode in ('install', 'verify'):
                code, _, review = h.action('semantic_plan')
                self.assertEqual(code, 200, review)
                self.assertEqual(review['step']['mode'], mode)
                self.assertEqual(h.action('semantic_install', review='0'*64)[0], 409)
                self.assertEqual(h.action('semantic_install', review=review['review'])[0], 200)
                h.wait_idle()
                _, _, state = h.request('GET', '/api/state')
                self.assertEqual(state['operation']['state'], 'completed', state['operation'])
                self.assertEqual(state['operation']['component'], 'semantic')
            self.assertEqual(download.call_count, 1)
            self.assertEqual((Path(review['step']['path']) / 'model_quantized.onnx').read_bytes(), binary)
            h.launcher.Services.assert_not_called()

    def test_real_fixture_runtime_install_then_offline_reuse_and_no_story_writes(self):
        import recommended_setup as setup

        with fixture_host() as h:
            data = h.controller.data
            pin, weight = tiny_narrator(data / 'model-store')
            release, zip_bytes = tiny_release()
            with patch.dict(setup._QWEN, {'7b': pin}), patch.object(h.provision, '_manifest', return_value=release), \
                    patch.object(h.provision, '_open_release', side_effect=lambda *a, **k: ReleaseResponse(zip_bytes)) as download:
                start_checks(h)
                exclude = ['voice', 'images', 'semantic']
                for action in ('install', 'verify'):
                    status, _, plan = h.action('recommended_plan')
                    self.assertEqual(status, 200, plan)
                    self.assertEqual([r['mode'] for r in plan['rows'][:2]], [action, 'verify'])
                    self.assertEqual(h.action('recommended_install', review=plan['review'], exclude=exclude)[0], 200)
                    h.wait_idle()
                    _, _, state = h.request('GET', '/api/state')
                    self.assertEqual(state['operation']['state'], 'completed', state['operation'])
                    self.assertEqual([r['state'] for r in state['recommended_setup']['rows']],
                                     ['verified', 'verified', 'skipped', 'skipped', 'skipped'])
                    self.assertEqual(download.call_count, 1)
                self.assertEqual(weight.read_bytes(), b'GGUF synthetic weights')
                self.assertEqual((data / 'providers/ollama/v0.40.17-amd64-nvidia/ollama.exe').read_bytes(), b'test executable')
                self.assertFalse((data / 'launcher.json').exists())
                self.assertFalse((data / 'nexus.db').exists())
                h.launcher.Services.assert_not_called()

    def test_same_size_corrupt_narrator_fails_without_pull_or_overwrite(self):
        import recommended_setup as setup

        with fixture_host() as h:
            data = h.controller.data
            pin, weight = tiny_narrator(data / 'model-store', same_size_corruption=True)
            release, zip_bytes = tiny_release()
            with patch.dict(setup._QWEN, {'7b': pin}), patch.object(h.provision, '_manifest', return_value=release), \
                    patch.object(h.provision, '_open_release', side_effect=lambda *a, **k: ReleaseResponse(zip_bytes)), \
                    patch.object(h.provision, 'pull_model', side_effect=AssertionError('must not pull')) as pull:
                start_checks(h)
                _, _, plan = h.action('recommended_plan')
                self.assertEqual(h.action('recommended_install', review=plan['review'], exclude=['voice', 'images', 'semantic'])[0], 200)
                h.wait_idle()
                _, _, state = h.request('GET', '/api/state')
                self.assertEqual(state['operation']['state'], 'failed', state['operation'])
                self.assertIn('checksum', state['recommended_setup']['rows'][1]['label'])
                self.assertEqual(weight.read_bytes(), b'!' * pin[0])
                pull.assert_not_called()

    @unittest.skipUnless(os.environ.get('NEXUS_RECOMMENDED_CHROME'), 'opt-in disposable Chrome smoke')
    def test_browser_review_cancel_then_install_with_selected_components(self):
        import recommended_setup as setup

        with fixture_host() as h:
            store = h.controller.data / 'model-store'
            weights = b'GGUF synthetic weights'
            pin = len(weights), hashlib.sha256(weights).hexdigest()
            release, zip_bytes = tiny_release()
            services = Mock(ollama_store=store)
            services.use_ollama.return_value = 24817
            tag = 'qwen2.5:3b-instruct-q4_K_M'
            def pull(base, name, progress, cancel):
                self.assertEqual(name, tag)
                tiny_narrator(store, tag='3b')
            with (patch.dict(setup._QWEN, {'3b': pin}),
                  patch.object(h.provision, '_manifest', return_value=release),
                  patch.object(h.provision, '_open_release', side_effect=lambda *a, **k: ReleaseResponse(zip_bytes)) as download,
                  patch.object(h.launcher, 'Services', return_value=services),
                  patch.object(h.launcher, 'call', return_value={'models': [{'name': tag}]}),
                  patch.object(h.provision, 'pull_model', side_effect=pull)):
                start_checks(h)
                h.controller.setup_pc = True
                script = r'''
const assert = require('node:assert/strict');
const { chromium } = require('./frontend/node_modules/playwright');
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-gpu'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1100, height: 780 } });
    const origin = process.argv[1];
    await page.context().addCookies([{ name: process.argv[2], value: process.argv[3], url: origin }]);
    await page.goto(origin);
    const button = page.getByRole('button', { name: 'Install Recommended Setup' });
    const dialog = page.getByRole('dialog', { name: 'Review recommended setup' });
    await dialog.getByText(/NEXUS Ultra .* · NVIDIA CUDA candidate/).waitFor();
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    const read = async () => (await page.request.get(origin + '/api/state')).json();
    assert.equal((await read()).recommended_setup, null);
    await page.getByRole('button', { name: /Low-end.*CPU-capable/ }).click({ timeout: 4000 });
    await page.locator('.guide-card').getByText('8,192 tokens', { exact: true }).waitFor();
    await button.click();
    await dialog.getByText('NEXUS Low-end (CPU-capable)', { exact: false }).waitFor();
    const images = dialog.getByRole('checkbox', { name: 'ComfyUI + illustration models' });
    assert.equal(await images.isChecked(), false);
    assert.equal(await dialog.getByRole('checkbox', { name: 'Offline voice' }).isChecked(), false);
    const lowEndTotal = await dialog.locator('.setup-total').textContent();
    await images.check();
    assert.notEqual(await dialog.locator('.setup-total').textContent(), lowEndTotal);
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    await page.getByRole('button', { name: /Lite.*8 GB VRAM/ }).click();
    await button.click();
    await dialog.getByText('NEXUS Lite (8 GB)', { exact: false }).waitFor();
    const total = dialog.locator('.setup-total');
    const all = await total.textContent();
    for (const check of await dialog.getByRole('checkbox').all()) await check.uncheck();
    assert.notEqual(await total.textContent(), all);
    const picker = dialog.getByLabel('Story model for new adventures');
    const before = await total.textContent();
    await picker.selectOption('qwen2.5:3b-instruct-q4_K_M');
    await dialog.getByRole('button', { name: 'Install & optimize' }).waitFor();
    await page.waitForFunction(() => !document.querySelector('#setup-model').disabled);
    assert.notEqual(await total.textContent(), before);
    await dialog.getByRole('button', { name: 'Install & optimize' }).click();
    const results = page.getByRole('region', { name: 'Recommended setup results' });
    await results.getByText('Pinned managed runtime verified.').waitFor();
    await results.getByText('Pinned weights and manifest blobs verified', { exact: false }).waitFor();
    const reviewRows = (await read()).recommended_setup.rows;
    assert.equal(reviewRows.find(r => r.key === 'voice').state, 'skipped');
    assert.equal(reviewRows.find(r => r.key === 'images').state, 'skipped');
    await page.getByRole('button', { name: 'Components', exact: true }).click();
    await page.getByRole('button', { name: 'Manage models' }).waitFor();
    console.log('Chrome: Low-end context, image opt-in, cancel, Lite review, totals and verified fixture results passed.');
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''
                key, value = h.cookie.split('=', 1)
                result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{h.server.port}', key, value],
                                        cwd=ROOT, capture_output=True, text=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stderr)
                print(result.stdout, end='')
                self.assertEqual(download.call_count, 1)


if __name__ == '__main__':
    unittest.main()
