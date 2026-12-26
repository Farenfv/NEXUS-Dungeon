"""Standalone bench tests: no app/conftest imports and no real provider loads."""
import asyncio
import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import long_context_ab as bench


class ReadinessTests(unittest.TestCase):
    def test_output_directory_allows_new_temp_path_and_rejects_protected_or_existing_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, store, program = root / "source", root / "models", root / "Ollama"
            source.mkdir()
            store.mkdir()
            program.mkdir()
            allowed = root / "scratch" / "run-1"
            protected = (("source", source), ("store", store), ("program", program))
            self.assertEqual(bench.validate_output_directory(allowed, protected), allowed.resolve())
            for path in (source, source / "nested", store / "nested", program / "nested"):
                with self.subTest(path=path), self.assertRaisesRegex(bench.Blocked, "inside"):
                    bench.validate_output_directory(path, protected)
            existing = root / "already-there"
            existing.mkdir()
            with self.assertRaisesRegex(bench.Blocked, "new directory"):
                bench.validate_output_directory(existing, protected)

    @unittest.skipUnless(sys.platform == "win32", "native Windows listener table")
    def test_tcp_listener_table_returns_exact_owner(self):
        import os
        from long_context_windows import listener_pid

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            port = sock.getsockname()[1]
            self.assertEqual(listener_pid(port), os.getpid())
        self.assertIsNone(listener_pid(port))

    def test_port_with_silent_listener_is_occupied_not_a_readiness_failure(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            with self.assertRaisesRegex(bench.Blocked, "port admission"):
                bench.check_port(other.getsockname()[1])

    def test_free_port_is_admitted_without_any_http_request(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        bench.check_port(port)

    def test_readiness_requires_exact_tag_digest_and_empty_residency(self):
        async def check(tags, running):
            async def get(path):
                return {"/api/version": {"version": "0.40.18"},
                        "/api/tags": {"models": tags}, "/api/ps": {"models": running}}[path]
            return await bench.readiness(get, "a" * 64)

        good = {"name": bench.MODEL, "digest": "a" * 64}
        self.assertEqual(asyncio.run(check([good], []))["version"], "0.40.18")
        for tags, resident in (([dict(good, digest="b" * 64)], []),
                               ([dict(good, name=bench.MODEL + "-other")], []),
                               ([good], [good])):
            with self.subTest(tags=tags, resident=resident), self.assertRaises(bench.Blocked):
                asyncio.run(check(tags, resident))

    def test_child_environment_does_not_follow_gpu_proxy_or_store_overrides(self):
        parent = {"ollama_models": "other", "OLLAMA_NO_CLOUD": "0", "HTTPS_PROXY": "elsewhere",
                  "CUDA_VISIBLE_DEVICES": "0", "OLLAMA_GPU_OVERHEAD": "0", "SystemRoot": "C:/Windows"}
        env = bench.child_env(parent, Path("models"), Path("scratch"), 11437)
        self.assertNotIn("ollama_models", env)
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertNotIn("OLLAMA_GPU_OVERHEAD", env)
        self.assertEqual(env["OLLAMA_MODELS"], "models")
        self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "-1")
        self.assertEqual(env["OLLAMA_HOST"], "127.0.0.1:11437")
        self.assertEqual(env["OLLAMA_NOPRUNE"], "1")
        self.assertEqual(env["OLLAMA_NO_CLOUD"], "1")
        self.assertEqual(parent["CUDA_VISIBLE_DEVICES"], "0")

    def test_capture_must_not_override_the_cpu_runner_options(self):
        messages = [{"role": "system", "content": "test"}, {"role": "user", "content": "a" * 350000}]
        request = bench.payload(messages, bench.MODEL, {"num_ctx": bench.CONTEXT, "max_tokens": 160}, streaming=True)
        bench.validate_request(request, tracking=False)
        request["options"]["num_gpu"] = 99
        with self.assertRaisesRegex(bench.Blocked, "fixed benchmark options"):
            bench.validate_request(request, tracking=False)

    def test_gpu_admission_has_no_telemetry_based_override(self):
        with self.assertRaisesRegex(bench.Blocked, "no enforced no-spill cap"):
            bench.require_safe_fit({}, {"vram_free_mib": 100_000}, "run-gpu")


class StreamTests(unittest.TestCase):
    def run_fixture(self, frames, *, timeout=2.0, tail_delay=0):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                try:
                    for frame in frames:
                        self.wfile.write(json.dumps(frame).encode() + b"\n")
                        self.wfile.flush()
                    threading.Event().wait(tail_delay)
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        async def run(port):
            import httpx
            row: dict[str, Any] = {"text": ""}
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                try:
                    async with asyncio.timeout(timeout):
                        await bench.chat(client, {"stream": True}, row)
                except (TimeoutError, bench.Blocked) as exc:
                    return row, type(exc)
            return row, None

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                return asyncio.run(run(server.server_port))
            finally:
                server.shutdown()
                thread.join(2)

    def test_first_visible_text_and_terminal_metadata_are_separate(self):
        row, error = self.run_fixture([{"message": {"thinking": "hidden"}}, {"message": {"content": " answer"}},
                                       {"done": True, "prompt_eval_count": 80000, "eval_count": 3,
                                        "total_duration": 80, "load_duration": 10, "prompt_eval_duration": 50,
                                        "eval_duration": 20}])
        self.assertIsNone(error)
        self.assertEqual(row["text"], " answer")
        self.assertLessEqual(row["ttft_s"], row["wall_s"])
        self.assertEqual(row["provider"]["prompt_eval_count"], 80000)
        self.assertIsNone(row["provider"]["prompt_eval_cached_count"])

    def test_eof_preserves_partial_but_is_not_success(self):
        row, error = self.run_fixture([{"message": {"content": "partial"}}])
        self.assertEqual(error, bench.Blocked)
        self.assertEqual(row["text"], "partial")

    def test_absolute_deadline_preserves_partial(self):
        row, error = self.run_fixture([{"message": {"content": "partial"}}], timeout=0.3, tail_delay=1)
        self.assertEqual(error, TimeoutError)
        self.assertEqual(row["text"], "partial")

    def test_cold_actual_token_window_does_not_accept_estimate_or_warm_count(self):
        for value in (None, 74000, 100001, "80000"):
            with self.assertRaises(bench.Blocked):
                bench.check_cold_tokens({"prompt_eval_count": value})
        bench.check_cold_tokens({"prompt_eval_count": 75000})


if __name__ == "__main__":
    unittest.main()
