"""No GPU, running application, or real provider is used by these tests."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import httpx
import asyncio
import importlib.util

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "backend/scripts/evaluate_narration.py"


def guarded_cli(arguments, cwd):
    # Run the actual command entry point in a clean child; deny sockets, DNS,
    # generation imports and app imports even if a future refactor adds them.
    bootstrap = '''
import runpy, socket, sys
class NoApplication:
    def find_spec(self, fullname, *args):
        if fullname == 'app' or fullname.startswith('app.'):
            raise AssertionError('application imports are forbidden')
sys.meta_path.insert(0, NoApplication())
def denied(*a, **k):
    raise AssertionError('dry run attempted networking')
socket.socket = socket.create_connection = socket.getaddrinfo = denied
sys.argv = [sys.argv[1], *sys.argv[2:]]
runpy.run_path(sys.argv[0], run_name='__main__')
'''
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
    return subprocess.run([sys.executable, "-E", "-c", bootstrap, str(SCRIPT), *arguments],
                          cwd=cwd, env=env, capture_output=True, text=True, timeout=10)


def test_actual_dry_run_is_socket_and_application_free_from_any_cwd(tmp_path):
    result = guarded_cli(["--dry-run"], tmp_path)
    assert result.returncode == 0, result.stderr
    plan = json.loads(result.stdout)
    assert plan["generation_executed"] is False
    assert {case["max_tokens"] for case in plan["cases"]} == {160}
    assert {case["action"] for case in plan["cases"]} == {"do", "say", "story", "continue"}
    assert {case["fixture"] for case in plan["cases"]} == {"simple", "long_memory", "canon"}
    assert all(case["manual_ratings"] == {"agency": None, "coherence": None, "personality": None}
               for case in plan["cases"])
    assert list(tmp_path.iterdir()) == []


def test_legacy_module_works_from_root_and_backend():
    for cwd in (REPO, REPO / "backend"):
        env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
        result = subprocess.run([sys.executable, "-E", "-m", "tests.narration_benchmark", "--dry-run", "--compare-baseline"],
                                cwd=cwd, env=env, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        plan = json.loads(result.stdout)
        assert plan["generation_executed"] is False
        assert len(plan["cases"]) == 32
        assert {c["max_tokens"] for c in plan["cases"]} == {150, 250, 350, 500}
        assert {c["variant"] for c in plan["cases"]} == {"baseline", "length_aware"}


def evaluator():
    spec = importlib.util.spec_from_file_location("narration_eval_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Frames(httpx.AsyncByteStream):
    def __init__(self, frames, stall=False):
        self.frames, self.stall, self.closed = frames, stall, False

    async def __aiter__(self):
        for frame in self.frames:
            yield (json.dumps(frame) + "\n").encode()
        if self.stall:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def test_mock_transport_records_raw_metadata_errors_and_each_case(tmp_path):
    ev = evaluator()
    output = tmp_path / "run.json"
    requests = []
    stream = Frames([
        {"message": {"content": "Mara says, 'Steady as she goes.' "}},
        {"message": {"content": "You say"}, "done": True, "done_reason": "length", "eval_count": 160,
         "prompt_eval_count": 900, "total_duration": 1200000000, "eval_duration": 1000000000},
    ])

    async def handler(request):
        requests.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "test:installed"}]})
        prior = json.loads(output.read_text())
        if len([r for r in requests if r.url.path == "/api/chat"]) == 1:
            return httpx.Response(200, stream=stream)
        assert prior["cases"][0]["status"] == "completed"
        assert prior["cases"][0]["raw_output"].endswith("You say")
        return httpx.Response(503, text="offline provider unavailable")

    report = asyncio.run(ev.run_evaluation(ev.build_cases()[:2], model="test:installed", output=output,
                         request_seconds=1, total_seconds=3, transport=httpx.MockTransport(handler)))
    first, second = report["cases"]
    assert first["raw_output"] == "Mara says, 'Steady as she goes.' You say"
    assert first["output_tokens"] == 160
    assert first["prompt_tokens"] == 900
    assert first["provider_finish_reason"] == "length"
    assert first["provider_metrics"]["total_duration"] == 1200000000
    assert 0 <= first["first_token_seconds"] <= first["total_seconds"]
    assert first["mechanical_flags"]["length_cutoff"] is True
    assert first["mechanical_flags"]["dangling_player_cue"] is True
    assert first["manual_ratings"] == {"agency": None, "coherence": None, "personality": None}
    assert second["status"] == "failed"
    assert "503" in second["error"]
    assert report["generation_executed"] is True
    assert report["status"] == "completed_with_failures"
    assert json.loads(output.read_text()) == report
    assert stream.closed
    assert all(r.url.host == "127.0.0.1" for r in requests)
    payload = json.loads(requests[1].content)
    assert payload["options"]["num_predict"] == 160
    assert "num_ctx" not in payload["options"]
    assert "keep_alive" not in payload


@pytest.mark.parametrize("limit", ["request", "total", "early_total"])
def test_deadlines_keep_partial_output_close_stream_and_skip_rest(tmp_path, limit, monkeypatch):
    ev = evaluator()
    total_limited = limit != "request"
    # Leave room for Windows filesystem work before the first frame. Exercise
    # a real asyncio cancellation, including a timer waking before the clock
    # reaches the deadline. The other two cases run on their normal timers.
    timers = []
    real_timeout = asyncio.timeout

    def record_timeout(delay):
        timer = real_timeout(delay)
        timers.append((delay, timer))
        return timer

    class StalledStream(Frames):
        async def __aiter__(self):
            async for frame in super().__aiter__():
                yield frame
            delay, timer = timers[-1]
            assert 0 < delay <= 10
            timer.reschedule(asyncio.get_running_loop().time())
            await asyncio.Event().wait()

    frames = [{"message": {"content": "Mara waits by the door"}}]
    if limit == "early_total":
        monkeypatch.setattr(asyncio, "timeout", record_timeout)
        stream = StalledStream(frames)
    else:
        stream = Frames(frames, stall=True)
    output = tmp_path / "partial.json"
    chats = []

    async def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "ready"}]})
        chats.append(request)
        return httpx.Response(200, stream=stream)

    report = asyncio.run(ev.run_evaluation(ev.build_cases()[:3], model="ready", output=output,
                         request_seconds=20 if total_limited else .1,
                         total_seconds=1 if limit == "total" else 10,
                         transport=httpx.MockTransport(handler)))
    assert report["status"] == ("deadline_exceeded" if total_limited else "request_timeout")
    assert [r["status"] for r in report["cases"]] == ["timeout", "skipped", "skipped"]
    assert report["cases"][0]["raw_output"] == "Mara waits by the door"
    assert report["cases"][0]["mechanical_flags"]["missing_terminal_frame"] is True
    assert report["cases"][0]["provider_finish_reason"] is None
    assert report["cases"][0]["output_tokens"] is None
    assert report["elapsed_seconds"] < 5
    assert len(chats) == 1
    assert stream.closed
    assert json.loads(output.read_text()) == report


def test_supplied_external_samples_are_unverified_manual_evidence_only(tmp_path):
    source = tmp_path / "manual.json"
    source.write_text(json.dumps([{"case_id": "length_aware-160-simple-say", "source": "AI Dungeon (owner label)",
                                   "raw_output": "Mara taps her coat. 'Safe harbor for your compass.'"}]))
    result = guarded_cli(["--dry-run", "--external-samples", str(source)], tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    comparison = report["external_comparison"]
    assert comparison["status"] == "manual_samples_provided"
    assert comparison["provider_identity_verified"] is False
    assert comparison["samples"][0]["raw_output"] == "Mara taps her coat. 'Safe harbor for your compass.'"
    assert comparison["samples"][0]["manual_ratings"] == {"agency": None, "coherence": None, "personality": None}
    assert report["generation_executed"] is False
    assert report["quality_scores"] is None


@pytest.mark.parametrize("arguments", [
    ["--run"], ["--run", "--model", "supplied"],
    ["--dry-run", "--total-seconds", "1201"],
    ["--dry-run", "--request-seconds", "121"],
    ["--dry-run", "--request-seconds", "nan"],
    ["--dry-run", "--ollama-url", "http://192.168.50.1:11434"],
    ["--dry-run", "--ollama-url", "http://user:pass@127.0.0.1:11434"],
    ["--dry-run", "--ollama-url", "http://127.0.0.1:11434/api/chat"],
])
def test_cli_rejects_unsafe_or_unbounded_requests_before_network(tmp_path, arguments):
    result = guarded_cli(arguments, tmp_path)
    assert result.returncode == 2, result.stderr
    assert "error:" in result.stderr
    assert "dry run attempted networking" not in result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("failure", ["error_frame", "eof", "bad_json", "redirect", "oversize", "transport_error", "nested_json"])
def test_stream_failures_preserve_partial_and_do_not_follow_redirects(tmp_path, failure):
    ev = evaluator()
    output = tmp_path / (failure + ".json")
    requests = []

    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"message":{"content":"Verbatim partial. "}}\n'
            if failure == "error_frame":
                yield b'{"error":"provider failed"}\n'
            elif failure == "bad_json":
                yield b'{broken\n'
            elif failure == "oversize":
                yield b'x' * (2 * 1024 * 1024 + 1)
            elif failure == "transport_error":
                raise RuntimeError("provider stream failed unexpectedly")
            elif failure == "nested_json":
                yield b'[' * 1200 + b'0' + b']' * 1200 + b'\n'

    async def handler(request):
        requests.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "installed"}]})
        if failure == "redirect":
            return httpx.Response(307, headers={"location": "https://example.com/never-follow"})
        return httpx.Response(200, stream=BrokenStream())

    report = asyncio.run(ev.run_evaluation(ev.build_cases()[:1], model="installed", output=output,
                         request_seconds=1, total_seconds=2, transport=httpx.MockTransport(handler)))
    row = report["cases"][0]
    assert report["status"] == "completed_with_failures"
    assert row["status"] == "failed"
    assert row["raw_output"] == ("" if failure == "redirect" else "Verbatim partial. ")
    assert row["output_tokens"] is None
    assert row["mechanical_flags"]["missing_terminal_frame"] is True
    assert len(requests) == 2
    assert all(r.url.host == "127.0.0.1" for r in requests)
    assert json.loads(output.read_text()) == report


def test_missing_installed_model_is_persisted_as_skipped_without_chat(tmp_path):
    ev = evaluator()
    output = tmp_path / "no-model.json"
    requests = []

    async def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"models": [{"name": "different:latest"}]})

    report = asyncio.run(ev.run_evaluation(ev.build_cases()[:2], model="supplied-exact-name", output=output,
                         request_seconds=1, total_seconds=2, transport=httpx.MockTransport(handler)))
    assert report["status"] == "preflight_failed"
    assert report["generation_executed"] is False
    assert all(c["status"] == "skipped" for c in report["cases"])
    assert [r.url.path for r in requests] == ["/api/tags"]
    assert json.loads(output.read_text()) == report


def test_cancellation_retains_current_partial_and_skips_pending_cases(tmp_path):
    ev = evaluator()
    stream = Frames([{"message": {"content": "Unfinished but retained"}}], stall=True)
    output = tmp_path / "cancelled.json"
    entered = asyncio.Event()

    async def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "installed"}]})
        entered.set()
        return httpx.Response(200, stream=stream)

    async def run():
        task = asyncio.create_task(ev.run_evaluation(ev.build_cases()[:2], model="installed", output=output,
                                   request_seconds=1, total_seconds=2, transport=httpx.MockTransport(handler)))
        await entered.wait()
        await asyncio.sleep(.01)
        task.cancel()
        return await task

    report = asyncio.run(run())
    assert report["status"] == "interrupted"
    assert report["cases"][0]["status"] == "interrupted"
    assert report["cases"][0]["raw_output"] == "Unfinished but retained"
    assert report["cases"][1]["status"] == "skipped"
    assert stream.closed
    assert json.loads(output.read_text()) == report


def test_fixture_memory_fact_is_distant_and_canon_update_is_explicit():
    cases = evaluator().build_cases()
    long_memory = next(c for c in cases if c["fixture"] == "long_memory" and c["action"] == "say")
    assert "lent a brass compass" not in long_memory["messages"][0]["content"]
    assert len(long_memory["messages"]) > 80
    assert "Mara" in long_memory["messages"][1]["content"]
    assert "compass" not in " ".join(m["content"] for m in long_memory["messages"][2:-1])
    canon = next(c for c in cases if c["fixture"] == "canon" and c["action"] == "do")
    assert any("key already snapped" in m["content"] for m in canon["messages"])


def test_existing_report_is_not_overwritten(tmp_path):
    ev = evaluator()
    output = tmp_path / "existing.json"
    output.write_text("owner file")
    with pytest.raises(FileExistsError):
        asyncio.run(ev.run_evaluation(ev.build_cases()[:1], model="installed", output=output))
    assert output.read_text() == "owner file"
