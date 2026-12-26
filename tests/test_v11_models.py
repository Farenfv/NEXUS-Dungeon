"""v1.1 launcher model management: catalog, storage location, default switching."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

GIB = 1 << 30


class Catalog(unittest.TestCase):
    def test_low_end_chooses_a_cpu_starter_without_hiding_smaller_choices(self):
        import windows_provision as wp
        desktop = {'ram_bytes': 32 * GIB, 'ram_available_bytes': 20 * GIB,
                   'vram_bytes': 16 * GIB, 'nvidia_cuda': True, 'disk_free_bytes': 100 * GIB}
        starters = wp.catalog(desktop, profile='low_end')
        self.assertEqual([(item['model'].split(':')[1].split('-')[0], item['context'], item['recommended'])
                          for item in starters], [('3b', 8192, True), ('1.5b', 8192, False), ('0.5b', 4096, False)])
        self.assertEqual(wp.catalog(desktop)[0]['context'], 122880)

    def test_cpu_starter_varies_with_total_and_available_ram_and_disk(self):
        import windows_provision as wp
        cpu = {'ram_bytes': 16 * GIB, 'ram_available_bytes': 8 * GIB,
               'vram_bytes': 16 * GIB, 'nvidia_cuda': False, 'disk_free_bytes': 100 * GIB}
        for overrides, expected in (({}, '3b'), ({'ram_bytes': 8 * GIB}, '1.5b'),
                                    ({'ram_available_bytes': 2 * GIB}, '0.5b'),
                                    ({'disk_free_bytes': 2 * GIB}, '1.5b')):
            with self.subTest(overrides=overrides):
                info = dict(cpu, **overrides)
                self.assertEqual(wp.recommended_profile(info), 'low_end')
                self.assertEqual(wp.catalog(info)[0]['model'], f'qwen2.5:{expected}-instruct-q4_K_M')
        self.assertEqual(wp.catalog(dict(cpu, ram_available_bytes=GIB)), [])
        self.assertEqual(wp.catalog(dict(cpu, disk_free_bytes=None)), [])

    def test_meromero_is_recommended_on_a_16gb_nvidia_desktop(self):
        import windows_provision as wp
        info = {'ram_bytes': 32 * GIB, 'vram_bytes': 16 * GIB, 'nvidia_cuda': True, 'disk_free_bytes': 200 * GIB}
        items = wp.catalog(info)
        self.assertEqual(items[0]['model'], wp.MEROMERO['model'])
        self.assertTrue(items[0]['recommended'])
        self.assertIn(wp.ORION['model'], [i['model'] for i in items])
        self.assertTrue(any(i['model'].startswith('qwen2.5:') for i in items))
        self.assertEqual(items[0]['context'], 122880)

    def test_vulkan_detection_without_dedicated_vram_does_not_admit_large_model(self):
        import windows_provision as wp
        amd = wp.catalog({'ram_bytes': 32 * GIB, 'amd_vulkan': True, 'disk_free_bytes': 200 * GIB})
        self.assertTrue(amd[0]['model'].startswith('qwen2.5:'))
        self.assertNotIn(wp.MEROMERO['model'], [i['model'] for i in amd])
        small = wp.catalog({'ram_bytes': 16 * GIB, 'vram_bytes': 8 * GIB, 'nvidia_cuda': True, 'disk_free_bytes': 200 * GIB})
        self.assertTrue(small[0]['model'].startswith('qwen2.5:') and small[0]['recommended'])
        full = wp.catalog({'ram_bytes': 32 * GIB, 'vram_bytes': 16 * GIB, 'nvidia_cuda': True, 'disk_free_bytes': 10 * GIB})
        self.assertNotIn(wp.MEROMERO['model'], [i['model'] for i in full])

    def test_nominal_profiles_account_for_backend_host_ram_and_capacity(self):
        import windows_provision as wp
        info = {'arch': 'amd64', 'ram_bytes': 32 * GIB, 'nvidia_cuda': True, 'disk_free_bytes': 100 * GIB}
        for mib, expected in ((8000, 'low_end'), (8064, 'lite'), (12200, 'balanced'), (16303, 'ultra')):
            with self.subTest(mib=mib):
                self.assertEqual(wp.recommended_profile(dict(info, vram_bytes=mib << 20)), expected)
        self.assertEqual(wp.recommended_profile(dict(info, vram_bytes=16 * GIB, ram_bytes=16 * GIB)), 'lite')
        self.assertEqual(wp.recommended_profile(dict(info, vram_bytes=16 * GIB, nvidia_cuda=False)), 'low_end')
        amd = dict(info, vram_bytes=12 * GIB, nvidia_cuda=False, amd_vulkan=True)
        self.assertEqual(wp.recommended_profile(amd), 'balanced')
        self.assertIsNone(wp.recommended_profile(dict(amd, disk_free_bytes=1 * GIB)))

    def test_manual_tier_guides_fresh_catalog_but_never_asserts_hardware_fit(self):
        import windows_provision as wp
        desktop = {'ram_bytes': 32 * GIB, 'vram_bytes': 16303 << 20, 'nvidia_cuda': True, 'disk_free_bytes': 100 * GIB}
        lite = wp.catalog(desktop, profile='lite')
        self.assertEqual(lite[0]['context'], 16384)
        self.assertNotIn(wp.MEROMERO['model'], [i['model'] for i in lite])
        self.assertEqual(wp.catalog(desktop, profile='ultra')[0]['context'], 122880)
        self.assertNotIn(wp.MEROMERO['model'], [i['model'] for i in wp.catalog(dict(desktop, vram_bytes=8 * GIB), profile='ultra')])
        amd = dict(desktop, nvidia_cuda=False, amd_vulkan=True)
        offered = wp.catalog(amd, profile='ultra')
        self.assertTrue(offered[0]['model'].startswith('qwen2.5:'))
        self.assertIn(wp.MEROMERO['model'], [i['model'] for i in offered])

    def test_hardware_inventory_keeps_available_ram_and_dedicated_amd_vram_separate(self):
        import windows_provision as wp
        with (patch.object(wp, '_native_arch', return_value='amd64'),
              patch.object(wp, '_memory_status', return_value=(32 * GIB, 20 * GIB)),
              patch.object(wp, '_cpu_features', return_value=('AVX2',)),
              patch.object(wp, '_nvidia', return_value=('', 0, False)),
              patch.object(wp, '_amd_vulkan', return_value=True),
              patch.object(wp, '_dxgi_adapters', return_value=[(0x1002, 'AMD iGPU', 512 << 20),
                                                                (0x1002, 'AMD Radeon', 12 * GIB)])):
            if sys.platform != 'win32':
                self.skipTest('native hardware wiring is Windows-only')
            info = wp.hardware(Path.cwd())
        self.assertEqual((info['gpu_vendor'], info['gpu'], info['vram_bytes']), ('AMD', 'AMD Radeon', 12 * GIB))
        self.assertEqual((info['ram_bytes'], info['ram_available_bytes']), (32 * GIB, 20 * GIB))
        self.assertEqual(info['cpu_features'], ('AVX2',))
        self.assertEqual(info['backend_candidate'], 'Vulkan')

    def test_pull_accepts_catalog_models_only_from_hf(self):
        import windows_provision as wp
        self.assertTrue(wp._pull_endpoint('http://127.0.0.1:11434', wp.MEROMERO['model']).endswith('/api/pull'))
        with self.assertRaises(wp.ProvisionError):
            wp._pull_endpoint('http://127.0.0.1:11434', 'hf.co/someone/other-GGUF:Q4_K_M')

    def test_setup_context_uses_exact_starter_tag_not_unrelated_tier(self):
        import windows_provision as wp
        starter = 'qwen2.5:7b-instruct-q4_K_M'
        self.assertEqual(wp.setup_context([starter], None), 122880)
        self.assertEqual(wp.setup_context([wp.MEROMERO['model']], None), 122880)
        self.assertEqual(wp.setup_context(['nexus-orion-story:latest', starter], None), 122880)
        self.assertEqual(wp.setup_context([starter], starter), 122880)


class Storage(unittest.TestCase):
    def test_default_folder_choice_and_existing_store(self):
        import windows_provision as wp
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / 'data'
            data.mkdir()
            home = Path(folder) / 'home'
            self.assertEqual(wp.default_model_dir(data, {'USERPROFILE': str(home)}), home / '.ollama' / 'models')
            self.assertEqual(wp.default_model_dir(data, {'OLLAMA_MODELS': r'E:\models', 'USERPROFILE': str(home)}),
                             Path(r'E:\models'))
            env = {'USERPROFILE': str(home)}
            (data / 'model-store' / 'manifests' / 'registry').mkdir(parents=True)
            self.assertEqual(wp.default_model_dir(data, env), home / '.ollama' / 'models')  # empty legacy store: not used
            tag = data / 'model-store' / 'manifests' / 'registry.ollama.ai' / 'library' / 'qwen3' / '8b'
            tag.parent.mkdir(parents=True)
            tag.write_text('{}')
            self.assertEqual(wp.default_model_dir(data, env), data / 'model-store')  # only store with models keeps them
            wp.save_model_dir(data, Path(r'D:\Models\Ollama'))
            self.assertEqual(wp.default_model_dir(data, env), Path(r'D:\Models\Ollama'))
            wp.save_model_dir(data, None)
            self.assertEqual(wp.default_model_dir(data, env), data / 'model-store')


class DefaultSwitch(unittest.TestCase):
    def test_existing_adventures_keep_their_narrator(self):
        import installed_nexus as app
        calls = []
        adventures = [{'id': 'a', 'model_name': ''}, {'id': 'b', 'model_name': 'qwen2.5:7b'}]

        def fake(port, path, body=None, *, method=None, timeout=2, raw=False):
            calls.append((path, body, method))
            if path == '/api/settings' and body is None:
                return {'default_model': 'orion'}
            if path == '/api/adventures':
                return adventures
            return {}

        with patch.object(app, 'call', fake):
            self.assertEqual(app.apply_default_model(1, 'meromero', True), 1)
        self.assertIn(('/api/adventures/a', {'model_name': 'orion'}, 'PATCH'), calls)
        self.assertNotIn('/api/adventures/b', [c[0] for c in calls])
        self.assertEqual(calls[-1], ('/api/settings', {'default_model': 'meromero'}, 'PUT'))
        calls.clear()
        with patch.object(app, 'call', fake):
            self.assertEqual(app.apply_default_model(1, 'meromero', False), 0)
        self.assertEqual([c[0] for c in calls], ['/api/settings', '/api/settings'])


if __name__ == '__main__':
    unittest.main()
