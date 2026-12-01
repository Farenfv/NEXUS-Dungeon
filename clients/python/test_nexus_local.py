# SPDX-License-Identifier: MIT
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from threading import Thread
import unittest

CLIENT = Path(__file__).with_name("nexus_local.py")


class LocalFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = []

        class Fixture(BaseHTTPRequestHandler):
            def do_GET(self):
                cls.requests.append((self.command, self.path))
                routes = {
                    "/api/health": (200, b'{"status":"ok"}'),
                    "/api/scenarios": (200, b'[{"id":"station-1","title":"Kite Station"}]'),
                    "/api/scenarios/station-1": (200, b'{"id":"station-1","title":"Kite Station"}'),
                    "/api/adventures/story-1/status?message_id=passage-1": (
                        200, b'{"approach":"narrative","as_of_id":"passage-1"}'
                    ),
                    "/api/scenarios/bad-json": (200, b'{'),
                    "/api/scenarios/wrong-shape": (200, b'[]'),
                    "/api/scenarios/too-large": (200, b''),
                    "/api/scenarios/redirect": (302, b''),
                }
                status, body = routes.get(self.path, (404, b'{"detail":"private error body"}'))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(9 * 1024 * 1024 if self.path.endswith('/too-large') else len(body)))
                if status == 302:
                    self.send_header("Location", "/api/health")
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def cli(self, *args, origin=None):
        env = {**os.environ, "HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": "", "ALL_PROXY": "http://127.0.0.1:1"}
        return subprocess.run(
            [sys.executable, "-IB", str(CLIENT), "--origin", origin or self.origin, *args],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=8
        )

    def test_health_over_real_loopback_ignores_proxy_environment(self):
        result = self.cli("health")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"status": "ok"})
        self.assertEqual(self.requests[-1], ("GET", "/api/health"))

    def test_list_and_read_synthetic_scenario(self):
        listing = self.cli("scenarios")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        scenario = self.cli("scenario", json.loads(listing.stdout)[0]["id"])
        self.assertEqual(scenario.returncode, 0, scenario.stderr)
        self.assertEqual(json.loads(scenario.stdout)["title"], "Kite Station")

    def test_status_uses_named_passage_query(self):
        result = self.cli("status", "story-1", "--message-id", "passage-1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["as_of_id"], "passage-1")

    def test_only_explicit_loopback_origin_is_accepted(self):
        start = len(self.requests)
        for origin in ("http://example.invalid:80", "http://localhost:80", "http://127.0.0.1",
                       self.origin + "/api", self.origin + "/?x=1", self.origin + "/#x", self.origin + "?", self.origin + "#",
                       self.origin.replace("127.0.0.1", "user@127.0.0.1"), "http://127.0.0.1:65536"):
            with self.subTest(origin=origin):
                result = self.cli("health", origin=origin)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("loopback origin", result.stderr)
        self.assertEqual(len(self.requests), start)

    def test_id_cannot_add_path_or_query(self):
        start = len(self.requests)
        for value in ("../health", "station/1", "station?x=1", "%2fhealth", ".", ".."):
            with self.subTest(value=value):
                result = self.cli("scenario", value)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("identifier", result.stderr)
        self.assertEqual(len(self.requests), start)

    def test_redirect_is_not_followed_even_on_same_origin(self):
        start = len(self.requests)
        result = self.cli("scenario", "redirect")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("HTTP 302", result.stderr)
        self.assertEqual(self.requests[start:], [("GET", "/api/scenarios/redirect")])

    def test_http_error_does_not_echo_response_body(self):
        result = self.cli("scenario", "missing")
        self.assertEqual(result.returncode, 1)
        self.assertIn("HTTP 404", result.stderr)
        self.assertNotIn("private error body", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_malformed_wrong_type_and_over_limit_bodies_fail(self):
        for value, message in (("bad-json", "invalid JSON"), ("wrong-shape", "unexpected JSON shape"),
                               ("too-large", "response exceeds")):
            with self.subTest(value=value):
                result = self.cli("scenario", value)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, "")
