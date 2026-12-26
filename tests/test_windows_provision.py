"""No live providers, public HTTP, GPU probes or real assets are used here."""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch
import zipfile

from scripts import windows_provision as wp


class Response(io.BytesIO):
    status = 200

    def __init__(self, data, headers=None):
        super().__init__(data)
        self.headers = headers or {}


class WindowsProvisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "user data"
        self.cancel = Event()
        self.progress = []
        self.report = lambda text, fraction: self.progress.append((text, fraction))
        self.info = {"windows": True, "windows_build": 26100, "arch": "amd64",
                     "ram_bytes": 16 << 30, "disk_free_bytes": 20 << 30,
                     "nvidia_cuda": False, "vram_bytes": 0}

    def asset_fixture(self, entries=None):
        if entries is None:
            entries = {"ollama.exe": b"fake executable", "lib/ollama/llama-server.exe": b"cpu",
                       "lib/ollama/ggml-cpu-x64.dll": b"cpu library",
                       "lib/ollama/cuda_v12/ggml-cuda.dll": b"gpu library",
                       "lib/ollama/cuda_v13/ggml-cuda.dll": b"gpu library",
                       "lib/ollama/vulkan/ggml-vulkan.dll": b"other gpu library"}
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        payload = stream.getvalue()
        asset = {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
                 "expanded_bytes": sum(map(len, entries.values())), "entries": len(entries),
                 "cpu_bytes": sum(len(b) for p, b in entries.items() if '/cuda_' not in p and '/vulkan/' not in p),
                 "cuda_bytes": sum(len(b) for p, b in entries.items() if '/cuda_' in p),
                 "vulkan_bytes": sum(len(b) for p, b in entries.items() if '/vulkan/' in p)}
        manifest = {"ollama": {"tag": "v0.40.17", "windows": {"amd64": asset}}}
        self.enterContext(patch.object(wp, "_manifest", return_value=manifest))
        self.enterContext(patch.object(wp, "hardware", return_value=self.info))
        self.enterContext(patch.object(wp, "_check_space"))
        return manifest, payload

    def fixture(self):
        manifest, payload = self.asset_fixture()
        transport = self.enterContext(patch.object(wp, "_open_release", side_effect=lambda _: Response(payload)))
        return transport, manifest["ollama"]["windows"]["amd64"]

    def provision(self):
        return wp.provision_ollama(self.data, self.report, self.cancel)

    def test_managed_runtime_resumes_after_setup_process_exits(self):
        manifest, payload = self.asset_fixture()
        prefix = len(payload) // 2
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requested = self.headers.get("Range")
                requests.append(requested)
                if requested == f"bytes={prefix}-":
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {prefix}-{len(payload)-1}/{len(payload)}")
                    self.send_header("Content-Length", str(len(payload) - prefix))
                    self.end_headers()
                    self.wfile.write(payload[prefix:])
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload if len(requests) > 1 else payload[:prefix])

            def log_message(self, format, *args):
                pass

        child = """
import json, sys
from pathlib import Path
from threading import Event
from scripts import windows_provision as wp
data, manifest, info, url, attempts = sys.argv[1:]
wp._manifest = lambda: json.loads(manifest)
wp.hardware = lambda _: json.loads(info)
wp._check_space = lambda *args: None
native = wp._open_release
wp._release_url = lambda value: value == url
wp._open_release = lambda _, **kwargs: native(url, **kwargs)
wp._ATTEMPTS = int(attempts)
try:
    installed = wp.provision_ollama(Path(data), lambda *args: None, Event())
except wp.ProvisionError as exc:
    print(exc, file=sys.stderr)
    sys.exit(23)
assert installed.read_bytes() == b'fake executable'
"""
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                command = [sys.executable, "-E", "-B", "-c", child, str(self.data), json.dumps(manifest),
                           json.dumps(self.info), f"http://127.0.0.1:{server.server_port}/release.zip"]
                first = subprocess.run([*command, "1"], capture_output=True, text=True, timeout=12)
                self.assertEqual(first.returncode, 23, first.stderr)
                self.assertIn("ended before the pinned size", first.stderr)
                second = subprocess.run([*command, "1"], capture_output=True, text=True, timeout=12)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual(requests, [None, f"bytes={prefix}-"])
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_cpu_install_is_staged_and_reused_without_network(self):
        transport, _ = self.fixture()
        exe = self.provision()
        self.assertEqual(exe.read_bytes(), b"fake executable")
        self.assertEqual(exe, self.data / "providers/ollama/v0.40.17-amd64-cpu/ollama.exe")
        self.assertTrue((exe.parent / "lib/ollama/ggml-cpu-x64.dll").is_file())
        self.assertFalse((exe.parent / "lib/ollama/cuda_v12").exists())
        self.assertFalse((exe.parent / "lib/ollama/vulkan").exists())
        self.assertEqual(self.provision(), exe)
        transport.assert_called_once_with(
            "https://github.com/ollama/ollama/releases/download/v0.40.17/ollama-windows-amd64.zip")
        self.assertEqual(list(exe.parent.parent.iterdir()), [exe.parent])

    def test_managed_runtime_can_install_verified_zip_offline(self):
        _, payload = self.asset_fixture()
        source = self.data.parent / "downloaded Ollama.zip"
        source.write_bytes(payload)
        with patch.object(wp, "_open_release", side_effect=AssertionError("must not contact network")):
            exe = wp.provision_ollama(self.data, self.report, self.cancel, local_archive=source)
        self.assertEqual(exe.read_bytes(), b"fake executable")
        self.assertEqual(source.read_bytes(), payload)
        self.assertTrue((exe.parent / wp._RECEIPT).is_file())

    def test_offline_only_runtime_verifies_installed_copy_without_network(self):
        transport, _ = self.fixture()
        exe = self.provision()
        self.assertEqual(wp.provision_ollama(self.data, self.report, self.cancel, offline_only=True), exe)
        self.assertEqual(transport.call_count, 1)

    def test_offline_only_runtime_missing_does_not_start_setup(self):
        transport, _ = self.fixture()
        with self.assertRaisesRegex(wp.ProvisionUnavailable, "Install Ollama"):
            wp.provision_ollama(self.data, self.report, self.cancel, offline_only=True)
        self.assertFalse(self.data.exists())
        transport.assert_not_called()

    def test_managed_runtime_rejects_wrong_local_zip_without_network(self):
        _, payload = self.asset_fixture()
        source = self.data.parent / "wrong Ollama.zip"
        modified = bytes([payload[0] ^ 1]) + payload[1:]
        source.write_bytes(modified)
        with patch.object(wp, "_open_release", side_effect=AssertionError("must not contact network")):
            with self.assertRaisesRegex(wp.ProvisionError, "SHA-256"):
                wp.provision_ollama(self.data, self.report, self.cancel, local_archive=source)
        self.assertEqual(source.read_bytes(), modified)
        self.assertEqual(list((self.data / "providers/ollama").iterdir()), [])

    def test_amd_installs_vulkan_without_cuda(self):
        self.info['amd_vulkan'] = True
        self.fixture()
        exe = self.provision()
        self.assertEqual(exe.parent.name, 'v0.40.17-amd64-vulkan')
        self.assertTrue((exe.parent / 'lib/ollama/vulkan/ggml-vulkan.dll').is_file())
        self.assertFalse((exe.parent / 'lib/ollama/cuda_v13').exists())

    def runtime_download_fixture(self):
        payload = b"1234567890"
        archive = self.data / "release.zip"
        asset = {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        self.data.mkdir()
        self.enterContext(patch.object(self.cancel, "wait", return_value=False))
        return payload, archive, asset

    def test_runtime_download_resumes_after_native_http_disconnect(self):
        payload, archive, asset = self.runtime_download_fixture()
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received_range = self.headers.get("Range")
                requests.append(received_range)
                if received_range == "bytes=4-":
                    self.send_response(206)
                    self.send_header("Content-Range", "bytes 4-9/10")
                    self.send_header("Content-Length", "6")
                    self.end_headers()
                    self.wfile.write(payload[4:])
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", "10")
                    self.end_headers()
                    self.wfile.write(payload if len(requests) > 1 else payload[:4])

            def log_message(self, format, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/release.zip"
                with patch.object(wp, "_release_url", side_effect=lambda candidate: candidate == url):
                    wp._download(url, archive, asset, self.report, self.cancel)
                self.assertEqual(archive.read_bytes(), payload)
                self.assertEqual(requests, [None, "bytes=4-"])
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_runtime_download_restarts_cleanly_if_server_ignores_range(self):
        payload, archive, asset = self.runtime_download_fixture()
        with patch.object(wp, "_open_release", side_effect=[Response(b"junk"), Response(payload)]) as transport:
            wp._download("url", archive, asset, self.report, self.cancel)
        self.assertEqual(archive.read_bytes(), payload)
        self.assertEqual(transport.call_args.kwargs, {"offset": 4})

    def test_runtime_download_rejects_wrong_resume_range(self):
        payload, archive, asset = self.runtime_download_fixture()
        wrong_range = Response(payload[4:], {"Content-Range": "bytes 3-9/10"})
        wrong_range.status = 206
        with patch.object(wp, "_open_release", side_effect=[Response(payload[:4]), wrong_range]):
            with self.assertRaisesRegex(wp.ProvisionError, "Content-Range"):
                wp._download("url", archive, asset, self.report, self.cancel)
        self.assertFalse(archive.exists())

    def test_runtime_download_verifies_full_hash_after_resume(self):
        payload, archive, asset = self.runtime_download_fixture()
        tail = Response(payload[4:], {"Content-Range": "bytes 4-9/10"})
        tail.status = 206
        with patch.object(wp, "_open_release", side_effect=[Response(b"junk"), tail]):
            with self.assertRaisesRegex(wp.ProvisionError, "SHA-256"):
                wp._download("url", archive, asset, self.report, self.cancel)
        self.assertFalse(archive.exists())

    def test_runtime_download_cancel_does_not_resume_or_keep_staged_data(self):
        payload, archive, asset = self.runtime_download_fixture()

        def report(text, fraction):
            if "interrupted; retrying" in text:
                self.cancel.set()

        with patch.object(wp, "_open_release", return_value=Response(payload[:4])) as transport:
            with self.assertRaises(wp.ProvisionCancelled):
                wp._download("url", archive, asset, report, self.cancel)
        transport.assert_called_once_with("url")
        self.assertFalse(archive.exists())

    def test_runtime_download_does_not_replace_an_existing_staging_file(self):
        payload, archive, asset = self.runtime_download_fixture()
        archive.write_bytes(b"existing file")
        with patch.object(wp, "_open_release", return_value=Response(payload)) as transport:
            with self.assertRaises(FileExistsError):
                wp._download("url", archive, asset, self.report, self.cancel)
        transport.assert_not_called()
        self.assertEqual(archive.read_bytes(), b"existing file")

    def test_pull_reports_ndjson_and_requires_terminal_success(self):
        response = Response(b'{"status":"pulling manifest"}\n\n'
                            b'{"status":"pulling layer","total":200,"completed":50}\r\n'
                            b'{"status":"success"}\n')
        with patch.object(wp, "_open_pull", return_value=response) as sent:
            self.assertIsNone(wp.pull_model("http://127.0.0.1:54123/", "qwen2.5:1.5b-instruct-q4_K_M",
                                            self.report, self.cancel))
        request = sent.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:54123/api/pull")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {"model": "qwen2.5:1.5b-instruct-q4_K_M", "stream": True})
        self.assertIn(("pulling layer", 0.25), self.progress)
        self.assertEqual(self.progress[-1][1], 1.0)
        self.assertTrue(response.closed)

    def test_comfy_optional_gap_mutates_nothing(self):
        with self.assertRaisesRegex(wp.ProvisionUnavailable, "ComfyUI"):
            wp.provision_comfy(self.data, self.report, self.cancel)
        self.assertFalse(self.data.exists())


if __name__ == "__main__":
    unittest.main()
