from pathlib import Path
import hashlib
import io
import os
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import comfy_setup as cs  # noqa: E402


class _Response(io.BytesIO):
    def __init__(self, data, status):
        super().__init__(data)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


class ComfySetup(unittest.TestCase):
    def test_online_download_preserves_an_existing_nonmatching_model(self):
        payload = b'expected'
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'model.bin'
            for existing in (b'short', b'changed!'):
                with self.subTest(existing=existing), mock.patch.object(cs.urllib.request, 'urlopen') as http:
                    target.write_bytes(existing)
                    http.return_value = _Response(payload, 200)
                    with self.assertRaisesRegex(cs.SetupError, 'will not replace'):
                        cs.download('https://huggingface.co/x', target, len(payload), hashlib.sha256(payload).hexdigest(),
                                    lambda *a: None, threading.Event(), 'fixture model')
                    http.assert_not_called()
                    self.assertEqual(target.read_bytes(), existing)

    def test_download_resumes_a_partial_file_and_verifies_it(self):
        payload = b'nexus' * 1000
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'model.bin'
            target.with_name('model.bin.part').write_bytes(payload[:1200])
            seen = []

            def fake(request, timeout):
                seen.append(request.headers.get('Range'))
                return _Response(payload[1200:], 206)
            with mock.patch.object(cs.urllib.request, 'urlopen', fake):
                cs.download('https://huggingface.co/x', target, len(payload), digest, lambda *a: None, threading.Event(), 'm')
            self.assertEqual(seen, ['bytes=1200-'])
            self.assertEqual(target.read_bytes(), payload)
            self.assertFalse(target.with_name('model.bin.part').exists())

    def test_checksum_mismatch_discards_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'model.bin'
            with mock.patch.object(cs.urllib.request, 'urlopen', lambda r, timeout: _Response(b'bad!', 200)):
                with self.assertRaises(cs.SetupError):
                    cs.download('https://huggingface.co/x', target, 4, '0' * 64, lambda *a: None, threading.Event(), 'm')
            self.assertFalse(target.exists())
            self.assertFalse(target.with_name('model.bin.part').exists())

    def test_unpinned_hosts_are_refused(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(cs.SetupError):
            cs.download('https://example.com/x', Path(folder) / 'a', 1, '0' * 64, lambda *a: None, threading.Event(), 'm')

    def test_detects_existing_install_and_missing_models(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'portable'
            (root / 'python_embeded').mkdir(parents=True)
            (root / 'python_embeded' / 'python.exe').write_bytes(b'')
            (root / 'ComfyUI').mkdir()
            (root / 'ComfyUI' / 'main.py').write_text('')
            state = cs.inspect(root)
            self.assertTrue(state['portable'])
            self.assertFalse(state['ready'])
            with mock.patch.object(cs, 'candidates', lambda extra=(): [Path(p) for p in extra]):
                self.assertEqual([r['folder'] for r in cs.detect([root])], [str(root)])
            need, free = cs.required_bytes(root, 'nvidia')
            self.assertEqual(need, cs.GGUF_NODE['bytes'] + sum(m[3] for m in cs.MODELS))
            self.assertGreater(free, need)

    def test_locked_rename_falls_back_to_a_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder) / 'src', Path(folder) / 'dst'
            (src / 'ComfyUI').mkdir(parents=True)
            (src / 'ComfyUI' / 'main.py').write_text('x')
            with mock.patch.object(cs.os, 'replace', side_effect=PermissionError), mock.patch.object(cs.time, 'sleep'):
                cs._move_into_place(src, dst, threading.Event())
            self.assertEqual((dst / 'ComfyUI' / 'main.py').read_text(), 'x')

    def test_gpu_choice_follows_detected_hardware(self):
        self.assertEqual(cs.describe_gpu({'nvidia_cuda': True}), 'nvidia')
        self.assertEqual(cs.describe_gpu({'amd_vulkan': True}), 'amd')
        self.assertIsNone(cs.describe_gpu({}))

    def test_manual_picker_filenames_are_the_pinned_release_names(self):
        self.assertEqual(cs.offline_filenames(), (
            '7zr.exe', 'ComfyUI_windows_portable_nvidia.7z', 'ComfyUI_windows_portable_amd.7z',
            'ComfyUI-GGUF-373048b8403a7820620065210a691263d4da0a61.zip', 'gguf-0.19.0-py3-none-any.whl',
            'qwen-image-2.1-UC-Q8_0.gguf', 'qwen3vl_8b_int8_convrot.safetensors',
            'qwen_image_2.1_vae_bf16.safetensors',
        ))
        self.assertNotIn('ComfyUI_windows_portable_amd.7z', cs.offline_filenames('nvidia'))


class OfflineComfySetup(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.root / 'portable'
        self.inputs = self.root / 'local-files'
        self.inputs.mkdir()
        self.cache = self.root / 'online-cache'
        self.cancel = threading.Event()
        self.messages = []
        self.models = {'one.gguf': b'first fixture', 'two.safetensors': b'other fixture'}
        self.enterContext(mock.patch.object(cs, 'MODELS', tuple(
            ('diffusion_models', name, f'https://huggingface.co/example/{name}',
             len(payload), hashlib.sha256(payload).hexdigest()) for name, payload in self.models.items()
        )))
        self.enterContext(mock.patch.object(cs, 'download', side_effect=AssertionError('offline download')))
        self.enterContext(mock.patch.object(cs.urllib.request, 'urlopen', side_effect=AssertionError('offline HTTP')))
        self.enterContext(mock.patch.object(socket, 'getaddrinfo', side_effect=AssertionError('offline DNS')))
        self.enterContext(mock.patch.object(socket.socket, 'connect', side_effect=AssertionError('offline socket')))
        self.enterContext(mock.patch.object(cs.shutil, 'disk_usage', return_value=mock.Mock(free=64 << 30)))
        self.probe = self.enterContext(mock.patch.object(cs.subprocess, 'run', return_value=mock.Mock(returncode=0)))

    def make_portable(self, root):
        (root / 'python_embeded').mkdir(parents=True)
        (root / 'python_embeded' / 'python.exe').write_bytes(b'not an executable')
        (root / 'ComfyUI').mkdir()
        (root / 'ComfyUI' / 'main.py').write_bytes(b'original portable')

    def model_path(self, name):
        return self.target / 'ComfyUI' / 'models' / 'diffusion_models' / name

    @property
    def node_dir(self):
        return self.target / 'ComfyUI' / 'custom_nodes' / 'ComfyUI-GGUF'

    def provide_models(self):
        for name, payload in self.models.items():
            (self.inputs / name).write_bytes(payload)

    def make_existing_node(self):
        self.node_dir.mkdir(parents=True)
        (self.node_dir / 'nodes.py').write_bytes(b'existing GGUF node')

    def provide_node_zip(self, files):
        root = cs.GGUF_NODE['root']
        source = self.inputs / f'{root}.zip'
        with zipfile.ZipFile(source, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, payload in files.items():
                archive.writestr(f'{root}/{name}', payload)
        self.enterContext(mock.patch.object(cs, 'GGUF_NODE', {
            **cs.GGUF_NODE, 'bytes': source.stat().st_size, 'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        }))
        return source

    def provide_runtime(self):
        gpu = 'nvidia'
        extractor = self.inputs / '7zr.exe'
        extractor.write_bytes(b'extractor fixture, not executable')
        source = self.inputs / 'ComfyUI_windows_portable_nvidia.7z'
        with zipfile.ZipFile(source, 'w') as bundle:
            bundle.writestr('ComfyUI_windows_portable/python_embeded/python.exe', b'portable Python fixture')
            bundle.writestr('ComfyUI_windows_portable/ComfyUI/main.py', b'portable ComfyUI fixture')
        pins = lambda path: {'bytes': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        self.enterContext(mock.patch.object(cs, 'PORTABLE', {gpu: {**cs.PORTABLE[gpu], **pins(source)}}))
        self.enterContext(mock.patch.object(cs, 'SEVEN_ZIP', {**cs.SEVEN_ZIP, **pins(extractor)}))
        return source, extractor

    def complete_offline(self, gpu=None, progress=None):
        return cs.install(self.target, gpu, self.cache, progress or (lambda *args: self.messages.append(args)),
                          self.cancel, local_dir=self.inputs)

    def test_existing_portable_takes_only_the_missing_local_model(self):
        self.make_portable(self.target)
        node = self.node_dir / 'nodes.py'
        node.parent.mkdir(parents=True)
        node.write_bytes(b'existing GGUF node')
        existing = self.model_path('one.gguf')
        existing.parent.mkdir(parents=True)
        existing.write_bytes(self.models[existing.name])
        original_mtime = existing.stat().st_mtime_ns
        source = self.inputs / 'two.safetensors'
        source.write_bytes(self.models[source.name])
        # Manual setup must neither require nor consume an old online partial.
        self.cache.mkdir()
        partial = self.cache / 'ComfyUI_windows_portable_nvidia.7z.part'
        partial.write_bytes(b'old online download')

        status = self.complete_offline()

        self.assertTrue(status['ready'])
        self.assertEqual(existing.stat().st_mtime_ns, original_mtime)
        self.assertEqual(node.read_bytes(), b'existing GGUF node')
        self.assertEqual(self.model_path(source.name).read_bytes(), self.models[source.name])
        self.assertEqual(source.read_bytes(), self.models[source.name])
        self.assertEqual(partial.read_bytes(), b'old online download')
        self.probe.assert_called_once()
        self.assertIn('import gguf', self.probe.call_args.args[0][-1])

    def test_missing_node_is_extracted_from_its_pinned_local_zip(self):
        self.make_portable(self.target)
        self.provide_models()
        source = self.provide_node_zip({'nodes.py': b'node fixture', 'data/config.json': b'{}'})
        original = source.read_bytes()

        self.assertTrue(self.complete_offline()['gguf_node'])

        self.assertEqual((self.node_dir / 'nodes.py').read_bytes(), b'node fixture')
        self.assertEqual((self.node_dir / 'data' / 'config.json').read_bytes(), b'{}')
        self.assertEqual(source.read_bytes(), original)

    def test_pinned_node_zip_with_unsafe_member_is_not_activated(self):
        self.make_portable(self.target)
        self.provide_models()
        self.provide_node_zip({'nodes.py': b'valid fixture', '../escape.txt': b'do not write'})

        with self.assertRaisesRegex(cs.SetupError, 'unsafe.*path'):
            self.complete_offline()

        self.assertFalse(self.node_dir.exists())
        self.assertEqual(list(self.root.rglob('escape.txt')), [])

    def test_node_zip_refuses_windows_device_names_with_a_space_before_the_extension(self):
        self.make_portable(self.target)
        self.provide_models()
        self.provide_node_zip({'nodes.py': b'valid fixture', 'AUX .txt': b'not a file'})

        with self.assertRaisesRegex(cs.SetupError, 'unsafe.*path'):
            self.complete_offline()

        self.assertFalse(self.node_dir.exists())

    def test_new_portable_uses_verified_local_archive_and_extractor(self):
        source, extractor = self.provide_runtime()
        self.provide_node_zip({'nodes.py': b'node fixture'})
        self.provide_models()
        self.target.mkdir()

        def extract(staged_extractor, staged_archive, output, cancel):
            self.assertNotEqual(staged_archive, source)
            self.assertNotEqual(staged_extractor, extractor)
            self.assertEqual(staged_extractor.read_bytes(), extractor.read_bytes())
            self.assertEqual(staged_archive.read_bytes(), source.read_bytes())
            self.assertEqual(list(self.target.iterdir()), [])
            with zipfile.ZipFile(staged_archive) as bundle:
                bundle.extractall(output)  # fixture authored above; not the production 7z implementation

        with mock.patch.object(cs, '_extract_local_portable', side_effect=extract, create=True) as run:
            self.assertTrue(self.complete_offline('nvidia')['ready'])
        run.assert_called_once()
        self.assertEqual((self.target / 'ComfyUI' / 'main.py').read_bytes(), b'portable ComfyUI fixture')
        self.assertEqual(self.model_path('one.gguf').read_bytes(), self.models['one.gguf'])
        self.assertEqual(list(self.root.glob('.nexus-*')), [])
        self.assertFalse(self.cache.exists())

    def test_corrupt_extractor_is_not_run_or_activated(self):
        _, extractor = self.provide_runtime()
        self.provide_node_zip({'nodes.py': b'node fixture'})
        self.provide_models()
        original = extractor.read_bytes()
        extractor.write_bytes(b'X' + original[1:])

        with mock.patch.object(cs, '_extract_local_portable', create=True) as run:
            with self.assertRaisesRegex(cs.SetupError, '7zr.exe.*SHA-256'):
                self.complete_offline('nvidia')

        run.assert_not_called()
        self.probe.assert_not_called()
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.root.glob('.nexus-*')), [])

    def test_missing_gguf_package_uses_only_the_verified_local_wheel(self):
        self.make_portable(self.target)
        self.make_existing_node()
        self.provide_models()
        filename = 'gguf-0.19.0-py3-none-any.whl'
        source = self.inputs / filename
        payload = b'synthetic wheel fixture'
        source.write_bytes(payload)
        installed = False

        def run(cmd, **kwargs):
            nonlocal installed
            if '-m' in cmd:
                self.assertFalse(installed)
                self.assertIn('--no-index', cmd)
                self.assertIn('--no-deps', cmd)
                self.assertIn('--isolated', cmd)
                self.assertEqual(kwargs['env']['PIP_CONFIG_FILE'], cs.os.devnull)
                wheel = Path(cmd[-1])
                self.assertEqual(wheel.name, filename)
                self.assertNotEqual(wheel, source)
                self.assertEqual(wheel.read_bytes(), payload)
                installed = True
            else:
                self.assertIn('import gguf', cmd[-1])
            return mock.Mock(returncode=0 if installed else 1)

        self.probe.side_effect = run
        wheel_pin = {'filename': filename, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        with mock.patch.object(cs, 'GGUF_WHEEL', wheel_pin, create=True):
            self.assertTrue(self.complete_offline()['ready'])

        self.assertTrue(installed)
        self.assertEqual(self.probe.call_count, 3)
        self.assertEqual(source.read_bytes(), payload)

    def test_missing_gguf_wheel_is_reported_without_pip(self):
        self.make_portable(self.target)
        self.make_existing_node()
        self.provide_models()
        self.probe.return_value = mock.Mock(returncode=1)

        with self.assertRaisesRegex(cs.SetupError, r'Missing local file: gguf-0\.19\.0-py3-none-any\.whl'):
            self.complete_offline()

        self.probe.assert_called_once()
        self.assertFalse(self.model_path('one.gguf').exists())

    def test_missing_model_reports_exact_filename_without_touching_the_cache(self):
        self.make_portable(self.target)
        self.make_existing_node()
        with self.assertRaisesRegex(cs.SetupError, r'Missing local file: one\.gguf'):
            self.complete_offline()
        self.assertFalse(self.cache.exists())
        self.assertFalse(self.model_path('one.gguf').exists())
        self.probe.assert_not_called()

    def test_same_size_wrong_local_model_is_rejected_and_retry_keeps_completed_model(self):
        self.make_portable(self.target)
        self.make_existing_node()
        self.provide_models()
        first = self.model_path('one.gguf')
        second = self.model_path('two.safetensors')
        source = self.inputs / second.name
        wrong = b'X' * len(self.models[second.name])
        source.write_bytes(wrong)

        with self.assertRaisesRegex(cs.SetupError, r'two\.safetensors.*SHA-256'):
            self.complete_offline()

        self.assertFalse(second.exists())
        self.assertEqual(source.read_bytes(), wrong)
        self.assertEqual(first.read_bytes(), self.models[first.name])
        self.assertEqual(list(first.parent.glob('.nexus-model-*')), [])
        mtime = first.stat().st_mtime_ns
        (self.inputs / first.name).unlink()
        source.write_bytes(self.models[second.name])
        self.assertTrue(self.complete_offline()['ready'])
        self.assertEqual(first.stat().st_mtime_ns, mtime)
        self.assertEqual(second.read_bytes(), self.models[second.name])

    def test_existing_same_size_wrong_model_is_not_overwritten(self):
        self.make_portable(self.target)
        self.make_existing_node()
        self.provide_models()
        first = self.model_path('one.gguf')
        first.parent.mkdir(parents=True)
        original = b'X' * len(self.models[first.name])
        first.write_bytes(original)

        with self.assertRaisesRegex(cs.SetupError, r'Existing one\.gguf.*move it aside'):
            self.complete_offline()

        self.assertEqual(first.read_bytes(), original)
        self.assertFalse(self.model_path('two.safetensors').exists())

    def test_cancel_after_copy_does_not_publish_staged_model(self):
        self.make_portable(self.target)
        self.make_existing_node()
        self.provide_models()

        def cancel_after_copy(label, fraction):
            if label.startswith('Verifying local two.safetensors') and fraction == 1.0:
                self.cancel.set()

        with self.assertRaisesRegex(cs.SetupError, 'cancelled'):
            self.complete_offline(progress=cancel_after_copy)

        self.assertEqual(self.model_path('one.gguf').read_bytes(), self.models['one.gguf'])
        self.assertFalse(self.model_path('two.safetensors').exists())
        self.assertEqual(list(self.target.rglob('.nexus-model-*')), [])
        self.cancel.clear()
        self.assertTrue(self.complete_offline()['ready'])

    @unittest.skipUnless(os.name == 'nt', 'Windows junction fixture')
    def test_destination_junction_is_refused_without_writing_to_its_target(self):
        import _winapi

        self.make_portable(self.target)
        self.make_existing_node()
        self.provide_models()
        outside = self.root / 'other-model-store'
        outside.mkdir()
        link = self.target / 'ComfyUI' / 'models'
        _winapi.CreateJunction(str(outside), str(link))

        with self.assertRaisesRegex(cs.SetupError, 'junction'):
            self.complete_offline()

        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue(link.is_junction())
        self.probe.assert_not_called()


if __name__ == '__main__':
    unittest.main()
