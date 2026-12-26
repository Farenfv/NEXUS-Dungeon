"""Pinned v1.1.3 review-source vs worktree long-context evidence (Windows)."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from typing import Any
import zipfile

import httpx

MODEL = "hf.co/llmfan46/G4-MeroMero-26B-A4B-it-uncensored-heretic-GGUF:Q4_K_M"
CONTEXT = 122880
VERSION = "0.40.18"
REVIEW_SHA = "17a9b0c0ee756b1532dee5c073be62d250e27c7d51dcad8bf0d440883d9d9552"
EXE_SHA = "17360a495b8bad5ae12440961527dd5ddc406a75eab85a929cd49290bed88c32"
RUNNER_SHA = "007b12085fe3a329ee6a47cf6226180338daf7ee7dcd65956d4ad8b425f6be23"
MODEL_SHA = "05ff8b39a79a4fe53949bafa8fef5b516dc92f9ba130ab0bfc7f2c3ad2c9f712"
HTTP_MODEL_SHA = "6dfb323b373569bcf72598d0823d8251defe86eadba7c1c63e5896421ee21633"
ROOT = Path(__file__).resolve().parents[2]
ARMS = ("review-v1.1.3", "worktree")
PHASES = {"cold": "narration", "warm-identical": "narration", "track-state": "memory",
          "after-tracking-replay": "narration", "next-turn-fixed-state": "next_narration_fixture_only"}
PER_REQUEST = 140
START_SECONDS = 20
TOTAL_SECONDS = 25 * 60  # Includes both starts and both arms; allow up to 5 s cleanup per child.
GIB = 1 << 30
STAT_FIELDS = ("total_duration", "load_duration", "prompt_eval_count", "prompt_eval_cached_count",
               "prompt_eval_duration", "eval_count", "eval_duration", "done_reason")


class Blocked(RuntimeError):
    pass


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def json_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def save_json(path, value):
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")
    temp.replace(path)


def check_port(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))
            probe.listen(1)
    except OSError as exc:
        raise Blocked(f"TCP port admission: cannot exclusively bind 127.0.0.1:{port} ({exc})") from exc


def child_env(parent, store, scratch, port):
    env = {key: value for key, value in parent.items() if not key.upper().startswith(
        ("OLLAMA_", "CUDA_", "GGML_", "HIP_", "ROCR_", "HSA_", "LLAMA_ARG_", "GPU_DEVICE_ORDINAL"))
        and not key.upper().endswith("_PROXY") and key.upper() not in {"TMP", "TEMP", "TMPDIR"}}
    env.update(TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch),
               OLLAMA_HOST=f"127.0.0.1:{port}", OLLAMA_MODELS=str(store), OLLAMA_NO_CLOUD="1",
               OLLAMA_NOPRUNE="1", OLLAMA_NOHISTORY="1", OLLAMA_VULKAN="0", OLLAMA_KEEP_ALIVE="10m",
               OLLAMA_NUM_PARALLEL="1", OLLAMA_MAX_QUEUE="1", OLLAMA_MAX_LOADED_MODELS="1",
               OLLAMA_LOAD_TIMEOUT="120s", OLLAMA_LLM_LIBRARY="cpu", OLLAMA_FLASH_ATTENTION="1",
               OLLAMA_KV_CACHE_TYPE="q8_0", CUDA_VISIBLE_DEVICES="-1", GGML_VK_VISIBLE_DEVICES="-1",
               HIP_VISIBLE_DEVICES="-1", ROCR_VISIBLE_DEVICES="-1")
    return env


def verify_store(store):
    p = store / "manifests" / Path(MODEL.replace(":", "/"))
    if not p.is_file() or p.stat().st_size > 65536 or digest(p) != MODEL_SHA:
        raise Blocked(f"pinned stored model manifest missing/changed: {p}")
    m = json.loads(p.read_bytes())
    rows = [m["config"], *m["layers"]]
    for row in rows:
        blob = store / "blobs" / row["digest"].replace(":", "-")
        if not blob.is_file() or blob.stat().st_size != row["size"]:
            raise Blocked(f"model layer missing or wrong length: {blob.name}")
    # Ollama 0.40.18 exposes the original HF manifest layer's digest, not
    # the local wrapper manifest hash, for this installed HF model.
    original = store / "blobs" / f"sha256-{HTTP_MODEL_SHA}"
    if not any(row["digest"] == f"sha256:{HTTP_MODEL_SHA}" for row in rows) or digest(original) != HTTP_MODEL_SHA:
        raise Blocked("original model manifest layer does not match the pinned HTTP model digest")
    return {"model": MODEL, "store": str(store), "manifest_sha256": MODEL_SHA, "http_model_sha256": HTTP_MODEL_SHA,
            "blobs": rows, "total_blob_bytes": sum(row["size"] for row in rows),
            "validation": "wrapper/original manifest SHA-256 and blob lengths"}


def verify_provider(exe):
    if not exe.is_file() or exe.name.lower() != "ollama.exe" or digest(exe) != EXE_SHA:
        raise Blocked(f"exact Ollama executable missing/changed: {exe}")
    runner = exe.parent / "lib/ollama/llama-server.exe"
    if not runner.is_file() or digest(runner) != RUNNER_SHA:
        raise Blocked(f"exact bundled runner missing/changed: {runner}")
    return {"exe": str(exe), "exe_sha256": EXE_SHA, "runner": str(runner), "runner_sha256": RUNNER_SHA}


async def readiness(get, model_sha):
    version = (await get("/api/version")).get("version")
    if version != VERSION:
        raise Blocked(f"unexpected Ollama HTTP version: {version!r}")
    tags = [row for row in (await get("/api/tags"))["models"] if row.get("name") == MODEL]
    if len(tags) != 1 or tags[0].get("digest") != model_sha:
        raise Blocked("HTTP /api/tags missing the exact local model tag/digest")
    if (await get("/api/ps"))["models"] != []:
        raise Blocked("HTTP /api/ps is not empty before dispatch")
    return {"version": version, "tag": tags[0], "resident_before": []}


def payload(messages, model, kw, *, streaming):
    if model != MODEL or kw.get("num_ctx") != CONTEXT:
        raise Blocked("fixture requested an unexpected model or context length")
    body = {"model": model, "messages": messages, "stream": True, "think": False, "keep_alive": "10m",
            "options": {"num_ctx": CONTEXT, "num_batch": 2048, "num_gpu": 0, "num_thread": 4,
                        "num_predict": kw["max_tokens"], "temperature": 0, "seed": 52}}
    if not streaming:
        if kw.get("json_mode") is not True:
            raise Blocked("expected JSON state extraction, not another memory workload")
        body["format"] = "json"
    return body


def validate_request(body, *, tracking):
    messages = body.get("messages")
    if (not isinstance(messages, list) or not 2 <= len(messages) <= 200
            or any(not isinstance(m, dict) or set(m) != {"role", "content"}
                   or m["role"] not in ("system", "user", "assistant") or not isinstance(m["content"], str)
                   for m in messages)
            or not 300_000 <= sum(len(m["content"]) for m in messages) <= 480_000):
        raise Blocked("unexpected long-context request shape")
    budget = 900 if tracking else 160
    expected = payload(messages, MODEL, {"num_ctx": CONTEXT, "max_tokens": budget, "json_mode": tracking},
                       streaming=not tracking)
    if body != expected:
        raise Blocked("capture did not match the fixed benchmark options")


async def chat(http, body, row):
    start = time.monotonic()
    row["ttft_s"] = None
    terminal = None
    try:
        async with http.stream("POST", "/api/chat", json=body) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if "error" in chunk:
                    raise Blocked(f"provider error: {str(chunk['error'])[:400]}")
                if text := chunk.get("message", {}).get("content"):
                    if row["ttft_s"] is None:
                        row["ttft_s"] = time.monotonic() - start
                    row["text"] += text
                    if len(row["text"]) > 64000:
                        raise Blocked("oversized provider response")
                if chunk.get("done") is True:
                    row["wall_s"] = time.monotonic() - start
                    terminal = chunk
                    break
        if terminal is None or not row["text"].strip():
            raise Blocked("chat ended without terminal metadata or visible output")
        row["provider"] = {key: terminal.get(key) for key in STAT_FIELDS}
        for key in STAT_FIELDS[:-1]:
            value = row["provider"][key]
            if key == "prompt_eval_cached_count" and value is None:
                continue  # not all Ollama runners surface a cache count
            if type(value) is not int or value < 0:
                raise Blocked(f"missing/malformed terminal Ollama statistic: {key}")
        duration, count = terminal.get("eval_duration"), terminal.get("eval_count")
        row["decode_tok_s"] = count * 1e9 / duration if count is not None and duration else None
    finally:
        row.setdefault("wall_s", time.monotonic() - start)


def check_cold_tokens(stats):
    count = stats.get("prompt_eval_count")
    if type(count) is not int or not 75000 <= count <= 100000:
        raise Blocked(f"cold provider prompt_eval_count outside 75000–100000: {count!r}")


def stage_capture(review_zip, out):
    if not review_zip.is_file() or review_zip.stat().st_size > 2_000_000 or digest(review_zip) != REVIEW_SHA:
        raise Blocked("expected the pinned, QA-reviewed v1.1.3 source ZIP")
    # Only extract the pinned archive, and only the backend Python sources used by the replay.
    source = out / "review-source"
    with zipfile.ZipFile(review_zip) as z:
        selected = [n for n in z.namelist() if n.startswith("backend/app/") and n.endswith(".py")]
        selected += ["backend/scripts/context_bench.py"]
        for name in selected:
            p = source / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(z.read(name))
    output = {"review_zip": str(review_zip), "review_sha256": REVIEW_SHA, "captures": {}}
    for label, root in zip(ARMS, (source, ROOT)):
        target = out / label
        target.mkdir()
        env = {key: val for key, val in os.environ.items() if not key.upper().startswith(("NEXUS_", "PYTHON"))
               and key.upper() not in {"TMP", "TEMP", "TMPDIR"}}
        env.update({k: str(target) for k in ("TMP", "TEMP", "TMPDIR")})
        # Equal-frequency phrase hints traverse sets; fix their ordering across
        # invocations without patching either version's narration code. -E in
        # this child would ignore this one deliberately supplied Python var.
        env["PYTHONHASHSEED"] = "1413"
        app_source = root / "backend/app"
        def file_hashes():
            return {str(p.relative_to(root).as_posix()): digest(p) for p in sorted(app_source.rglob("*.py"))}
        before = file_hashes()
        with (target / "fixture.log").open("xb") as log:
            result = subprocess.run([sys.executable, "-s", "-B", str(Path(__file__).with_name("long_context_fixture.py")),
                                     str(root), str(target)], cwd=target, env=env, timeout=85, stdout=log,
                                    stderr=subprocess.STDOUT)
        if result.returncode != 0:
            raise Blocked(f"{label} fixture failed (exit {result.returncode}); see {target / 'fixture.log'}")
        if file_hashes() != before:
            raise Blocked(f"{label} source files changed during capture")
        save_json(target / "source-sha256.json", before)
        capture = target / "capture.json"
        data = json.loads(capture.read_bytes())
        keys = ("narration", "memory", "next_narration_fixture_only")
        for k in keys:
            validate_request(data[k], tracking=k == "memory")
        output["captures"][label] = {"sha256": digest(capture), "source_hashes": digest(target / "source-sha256.json"),
            "fixture_history_sha256": data["metadata"]["fixture_history_sha256"],
            "payload_sha256": {k: json_digest(data[k]) for k in keys},
            "messages": {k: len(data[k]["messages"]) for k in keys},
            "characters": {k: sum(len(m["content"]) for m in data[k]["messages"]) for k in keys}}
    if len({capture["fixture_history_sha256"] for capture in output["captures"].values()}) != 1:
        raise Blocked("the two source trees generated different fixture histories")
    save_json(out / "captures.json", output)
    return output


async def wait_ready(owner, http, port, log, model_sha):
    from long_context_windows import listener_pid
    start = time.monotonic()

    async def get(path):
        response = await http.get(path, timeout=0.8)
        response.raise_for_status()
        return response.json()

    last = "TCP listener absent"
    try:
        async with asyncio.timeout(START_SECONDS):
            while True:
                if owner.worker.poll() is not None:
                    raise Blocked(f"owned Ollama exited ({owner.worker.returncode}); see {log}")
                pid = listener_pid(port)
                if pid is not None and pid != owner.worker.pid:
                    raise Blocked(f"unowned PID {pid} took the admitted port; not contacting it")
                if pid == owner.worker.pid:
                    try:
                        info = await readiness(get, model_sha)
                    except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                        last = type(exc).__name__
                    else:
                        with log.open("rb") as f:
                            startup = f.read(262144).decode("utf-8", errors="replace")
                        compute = [line for line in startup.splitlines() if 'msg="inference compute"' in line]
                        if compute:
                            if any(not re.search(r"\blibrary=(?:CPU|cpu)\b", line) for line in compute):
                                raise Blocked("provider reports non-CPU compute; no model request dispatched")
                            return dict(info, pid=pid, ready_s=time.monotonic() - start, compute=compute)
                        last = "HTTP ready but CPU compute confirmation absent"
                await asyncio.sleep(0.25)
    except TimeoutError as exc:
        raise Blocked(f"owned provider readiness deadline: {last}") from exc


def check_resources(sample, initial):
    if sample["gpu_uuid"] != initial["gpu_uuid"] or sample["vram_free_mib"] < 4096:
        raise Blocked("GPU telemetry changed or dedicated headroom below 4096 MiB")
    if sample["vram_used_mib"] > initial["vram_used_mib"] + 1024:
        raise Blocked("dedicated VRAM rose more than 1024 MiB during CPU-only run")
    if min(sample["ram_available_bytes"], sample["commit_available_bytes"]) < 4 * GIB:
        raise Blocked("physical/commit headroom below 4 GiB")


def resource_summary(samples):
    return {"samples": len(samples), "peak_system_vram_mib": max(s["vram_used_mib"] for s in samples),
            "min_free_vram_mib": min(s["vram_free_mib"] for s in samples),
            "peak_system_ram_in_use_bytes": max(s["ram_total_bytes"] - s["ram_available_bytes"] for s in samples),
            "min_available_ram_bytes": min(s["ram_available_bytes"] for s in samples),
            "min_available_commit_bytes": min(s["commit_available_bytes"] for s in samples)}


async def provider_arm(args, out, inventory, arm, report, initial, captured=None):
    from long_context_windows import listener_pid, owned_server, resources
    check_port(args.port)
    arm["tcp_port_admission"] = "exclusive IPv4 loopback bind/listen succeeded; released for owned child"
    log = out / "provider.log"
    env = child_env(os.environ, args.store, out, args.port)
    with owned_server(args.exe, out, env) as owner:
        arm["owned_pid"] = owner.worker.pid
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.port}", trust_env=False,
                                     follow_redirects=False, timeout=httpx.Timeout(3, read=None)) as http:
            arm["readiness"] = await wait_ready(owner, http, args.port, log, inventory["http_model_sha256"])
            if captured is None:
                return
            for row in arm["rows"]:
                if owner.worker.poll() is not None or listener_pid(args.port) != owner.worker.pid:
                    raise Blocked("owned provider listener lost before dispatch")
                first = await asyncio.to_thread(resources)
                check_resources(first, initial)
                samples = [first]
                guard = []

                async def monitor():
                    try:
                        while True:
                            await asyncio.sleep(0.75)
                            snap = await asyncio.to_thread(resources)
                            samples.append(snap)
                            check_resources(snap, initial)
                    except Exception as exc:
                        guard.append(str(exc))
                        owner.abort()

                body = captured[PHASES[row["case"]]]
                row.update(status="started", text="", request_options=body["options"])
                save_json(args.out / "result.json", report)
                task = asyncio.create_task(monitor())
                try:
                    async with asyncio.timeout(PER_REQUEST):
                        await chat(http, body, row)
                        if listener_pid(args.port) != owner.worker.pid:
                            raise Blocked("owned listener lost after chat")
                        ps = await http.get("/api/ps", timeout=2)
                        ps.raise_for_status()
                        rows = ps.json()["models"]
                        if len(rows) != 1 or rows[0].get("name") != MODEL or rows[0].get("digest") != HTTP_MODEL_SHA:
                            raise Blocked("requested model not the sole exact resident after chat")
                        row["resident"] = {k: rows[0].get(k) for k in ("name", "digest", "context_length", "size", "size_vram")}
                        if row["resident"]["context_length"] != CONTEXT or row["resident"]["size_vram"] != 0:
                            raise Blocked("Ollama did not report exact context with CPU-only residency")
                        if row["case"] == "cold":
                            check_cold_tokens(row["provider"])
                        snap = await asyncio.to_thread(resources)
                        samples.append(snap)
                        check_resources(snap, initial)
                        if guard:
                            raise Blocked(f"resource guard: {guard[0]}")
                    row["status"] = "complete"
                except BaseException as exc:
                    row.update(status="failed", failure=f"{type(exc).__name__}: {exc}", resource_guard=guard)
                    raise
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    row["resources"] = resource_summary(samples)
                    save_json(args.out / "result.json", report)


def require_safe_fit(inventory, snap, mode):
    if mode == "run-gpu":
        raise Blocked("GPU disabled: no enforced no-spill cap; model weights alone exceed available dedicated VRAM")
    required = inventory["total_blob_bytes"] + 8 * GIB
    if min(snap["ram_available_bytes"], snap["commit_available_bytes"]) < required:
        raise Blocked(f"CPU admission: require {required} bytes of physical and commit headroom; "
                      f"have RAM={snap['ram_available_bytes']}, commit={snap['commit_available_bytes']}")
    check_resources(snap, snap)


async def exercise(args, report):
    from long_context_windows import listener_pid, resources
    check_port(args.port)
    report["tcp_port_admission"] = "passed"
    report["provider"] = verify_provider(args.exe)
    inventory = report["inventory"] = verify_store(args.store)
    if args.mode == "inspect":
        sample = report["probe"] = await asyncio.to_thread(resources)
        report["admission"] = {}
        for mode in ("run-cpu", "run-gpu"):
            try:
                require_safe_fit(inventory, sample, mode)
            except Blocked as exc:
                report["admission"][mode] = str(exc)
            else:
                report["admission"][mode] = "initial headroom checks passed (no model dispatched)"
        return
    report["arms"] = []
    if args.mode != "ready":
        initial = report["preflight_resources"] = await asyncio.to_thread(resources)
        require_safe_fit(inventory, initial, args.mode)
    else:
        initial = None
    async with asyncio.timeout(TOTAL_SECONDS):
        labels = list(reversed(ARMS)) if args.reverse else ARMS
        arms: list[dict[str, Any]] = [{"label": label, "rows": [{"case": phase, "status": "not_dispatched"}
                                                                  for phase in PHASES]}
                                      for label in labels] if initial else [{"label": "metadata-only", "rows": []}]
        report["arms"] = arms
        captures = read_captures(args.captures, arms) if initial else {}
        for arm in arms:
            label = arm["label"]
            directory = args.out / label
            directory.mkdir()
            if initial:
                require_safe_fit(inventory, await asyncio.to_thread(resources), args.mode)
            try:
                await provider_arm(args, directory, inventory, arm, report, initial, captures.get(label))
            finally:
                # The process handle can be signaled before the TCP listener
                # row disappears. Never wait on or stop an unrelated PID.
                if own := arm.get("owned_pid"):
                    for _ in range(20):
                        if listener_pid(args.port) != own:
                            break
                        await asyncio.sleep(0.1)
                arm["bound_pid_after_teardown"] = listener_pid(args.port)
                if arm.get("owned_pid") and arm["bound_pid_after_teardown"] == arm["owned_pid"]:
                    raise Blocked("owned listener still present after teardown")


def read_captures(folder, arms):
    manifest = json.loads((folder / "captures.json").read_bytes())
    if manifest.get("review_sha256") != REVIEW_SHA:
        raise Blocked("capture does not identify the required previous review source")
    data = {}
    for arm in arms:
        label = arm["label"]
        path = folder / label / "capture.json"
        sha = digest(path)
        if path.stat().st_size > 2_000_000 or manifest["captures"][label]["sha256"] != sha:
            raise Blocked(f"invalid benchmark capture for {label}")
        data[label] = json.loads(path.read_bytes())
        arm["capture_sha256"] = sha
        for key in set(PHASES.values()):
            validate_request(data[label][key], tracking=key == "memory")
    if len({value["metadata"]["fixture_history_sha256"] for value in data.values()}) != 1:
        raise Blocked("capture histories do not match")
    return data


def validate_output_directory(output, protected_roots):
    """Return a new output path outside every protected input tree."""
    output = Path(output).resolve()
    for label, value in protected_roots:
        root = Path(value).resolve()
        if output == root or output.is_relative_to(root):
            raise Blocked(f"--out must not be inside {label}")
    if output.exists():
        raise Blocked("--out must be a new directory that does not already exist")
    return output


def main():
    local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture", "inspect", "ready", "run-cpu", "run-gpu"))
    parser.add_argument("--out", required=True, type=Path, help="new scratch output directory")
    parser.add_argument("--port", type=int, default=11437, choices=range(11435, 11450), metavar="11435..11449")
    parser.add_argument("--review-zip", type=Path, default=Path.home() /
                        "Desktop/NEXUS Dungeon Release/v1.1.3/NEXUS-Dungeon-v1.1.3-source.zip")
    parser.add_argument("--exe", type=Path, default=local / "Programs/Ollama/ollama.exe")
    parser.add_argument("--store", type=Path, default=Path.home() / ".ollama/models")
    parser.add_argument("--captures", type=Path)
    parser.add_argument("--reverse", action="store_true", help="run worktree first (separate output)")
    args = parser.parse_args()
    if args.mode == "run-cpu" and not args.captures:
        parser.error("run-cpu requires --captures from an earlier capture command")
    args.exe, args.store = args.exe.resolve(), args.store.resolve()
    # Keep benchmark output out of source and the user-selected Ollama inputs.
    try:
        args.out = validate_output_directory(args.out, (
            ("the NEXUS source", ROOT),
            ("the Ollama model store", args.store),
            ("the Ollama program directory", args.exe.parent),
        ))
    except Blocked as exc:
        parser.error(str(exc))
    args.out.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    report = {"mode": args.mode, "argv": sys.argv[1:], "port": args.port, "status": "started",
              "per_request_s": PER_REQUEST, "total_deadline_s": TOTAL_SECONDS}
    try:
        if args.mode == "capture":
            report.update(stage_capture(args.review_zip, args.out))
        else:
            asyncio.run(exercise(args, report))
        report["status"] = "complete"
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        report.update(status="blocked_or_failed", error=f"{type(exc).__name__}: {exc}")
        print(report["error"], file=sys.stderr, flush=True)
        return 2
    finally:
        report["wall_s"] = time.monotonic() - start
        save_json(args.out / "result.json", report)
        print(args.out / "result.json", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
