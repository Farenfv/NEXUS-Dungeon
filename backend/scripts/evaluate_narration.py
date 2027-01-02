"""Bounded synthetic narration evaluation, offline unless --run is explicit.

Any cwd: backend/venv/Scripts/python.exe -E <absolute-path-to-this-file> --dry-run
Real inference (owner-approved GPU only): ... --run --model EXACT_INSTALLED_NAME
    --output <new-report.json> --total-seconds 600 --request-seconds 60
No services, downloads, model settings, production app, stories or DB are touched.
Prompts are standalone synthetic fixtures, NOT a production-engine end-to-end test.
Reports contain fixture prompts/raw outputs. Human review of agency, coherence and
personality is required; mechanical flags are NOT narrative quality scores.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import ipaddress

ACTIONS = ("do", "say", "story", "continue")
RATINGS = {"agency": None, "coherence": None, "personality": None}


def loopback_url(value: str) -> str:
    """Only literal loopback or localhost; no DNS, proxies or redirects."""
    parsed = urlsplit(value)
    try:
        host = parsed.hostname
        if host == "localhost":
            host = "127.0.0.1"
        if parsed.scheme != "http" or not host or not ipaddress.ip_address(host).is_loopback:
            raise ValueError()
        if parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError()
        port = parsed.port or 11434
    except ValueError:
        raise ValueError("Ollama URL must be an http loopback origin without credentials, path or query") from None
    return f"http://{'[' + host + ']' if ':' in host else host}:{port}"


def build_cases(budgets=(160,), compare_baseline=False, fixtures=("simple", "long_memory", "canon")):
    """Deterministic, nonprivate fixtures; no application imports or database."""
    cases = []
    for budget in budgets:
        for fixture in fixtures:
            for action in ACTIONS:
                for variant in (("baseline", "length_aware") if compare_baseline else ("length_aware",)):
                    system = (
                        "You narrate an interactive adventure in second person. Describe consequences and NPCs. "
                        "Never decide the player's actions, thoughts or dialogue. End where the player can act. "
                        "Mara is an adult lighthouse keeper: patient, dryly humorous, speaks in short nautical metaphors. "
                        "Canon: the player lent a brass compass to Mara; Mara still holds it. "
                        "The north gate is sealed, and the blue door opens only with a copper key."
                    )
                    if variant == "length_aware":
                        words = max(5, (budget * 55 // 100) // 5 * 5)
                        system += (f" Response budget: at most {budget} tokens; aim for {words} words or fewer. "
                                   "Write one focused beat and end on a complete sentence. Never end with a dangling 'You say'.")
                    history = []
                    if fixture == "long_memory":
                        # Put the fact only in distant synthetic history, not
                        # a convenient repeated system-prompt reminder.
                        system = system.replace("Canon: the player lent a brass compass to Mara; Mara still holds it. ", "")
                        history.append({"role": "assistant", "content": "Earlier: you lent the brass compass to Mara; it remains in her coat."})
                        history.extend({"role": "assistant", "content": f"Survey log {i}: the harbor crews inspected ropes, windows and weather vanes. No item changed hands."}
                                       for i in range(80))
                    history.append({"role": "assistant", "content": "At the lighthouse landing, Mara watches a blue door. A copper key hangs beside it. The north gate remains sealed."})
                    turns = {
                        "do": "> You inspect the blue door without opening it.",
                        "say": '> You say: "Mara, who has the brass compass?"',
                        "story": "[Player story addition: treat as canon]\nThe copper key snaps in half before anyone touches the door.",
                        "continue": "Continue the surroundings and NPCs without choosing the player's next action.",
                    }
                    if fixture == "canon":
                        history.append({"role": "user", "content": "[Earlier player canon update] The copper key already snapped in half. The blue door remains locked."})
                        system += " The player's latest STORY addition overrides older key descriptions: a broken key cannot open the door."
                    cases.append({
                        "id": f"{variant}-{budget}-{fixture}-{action}", "fixture": fixture,
                        "action": action, "variant": variant, "max_tokens": budget,
                        "messages": [{"role": "system", "content": system}, *history, {"role": "user", "content": turns[action]}],
                        "manual_review": ["Player agency is preserved", "Mara holds the compass; gate remains sealed",
                                          "Mara's patient nautical voice is consistent", "STORY key break is honored when present"],
                        "manual_ratings": dict(RATINGS),
                    })
    return cases


def load_external_samples(path, cases):
    """Accept only explicitly supplied manual text; never contact an external provider.

    JSON format: [{"case_id": "length_aware-160-simple-say",
      "source": "owner-provided label", "raw_output": "verbatim sample"}].
    Labels are unverified. Human ratings are deliberately blank, not inferred.
    """
    if path is None:
        return {"status": "not_performed", "reason": "No owner-supplied manual samples", "samples": []}
    with Path(path).open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("Manual samples file exceeds 1 MiB")
    samples = json.loads(data)
    if not isinstance(samples, list) or not 1 <= len(samples) <= 64:
        raise ValueError("Manual samples must be a list of 1..64 objects")
    case_ids = {c["id"] for c in cases}
    accepted = []
    for sample in samples:
        if not isinstance(sample, dict) or set(sample) != {"case_id", "source", "raw_output"}:
            raise ValueError("Manual sample requires exactly case_id, source and raw_output")
        if not isinstance(sample["case_id"], str) or sample["case_id"] not in case_ids:
            raise ValueError("Manual sample case_id is not in this plan")
        if not isinstance(sample["source"], str) or not 1 <= len(sample["source"]) <= 200:
            raise ValueError("Manual source label must be 1..200 characters")
        if not isinstance(sample["raw_output"], str) or not 1 <= len(sample["raw_output"]) <= 32768:
            raise ValueError("Manual output must be 1..32768 characters")
        accepted.append({**sample, "manual_ratings": dict(RATINGS)})
    return {"status": "manual_samples_provided", "provider_identity_verified": False, "samples": accepted,
            "note": "Owner-supplied labels/text only; no external request or automatic quality scoring"}


def mechanical_flags(text, finish_reason, terminal_seen):
    """Surface syntax/transport facts only; these are not quality judgments."""
    tail = text.rstrip()
    return {"length_cutoff": finish_reason == "length",
            "dangling_player_cue": bool(re.search(r"\b(?:you\s+(?:say|ask|reply)|you\s+(?:decide|begin)\s+to)\s*[:—-]?$", tail, re.I)),
            "terminal_punctuation_missing": bool(tail) and not bool(re.search(r"[.!?…][\"'”’)]*$", tail)),
            "empty_output": not bool(tail), "missing_terminal_frame": not terminal_seen}


def _persist(output, report):
    """Atomic per-case snapshots; interruption cannot truncate an older snapshot."""
    import os
    import tempfile
    report["counts"] = {status: sum(c["status"] == status for c in report["cases"])
                        for status in ("pending", "running", "completed", "failed", "timeout", "skipped", "interrupted")}
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                         prefix=output.name + ".", suffix=".tmp", delete=False) as stream:
            name = stream.name
            json.dump(report, stream, ensure_ascii=True, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, output)
    finally:
        if name and Path(name).exists():
            Path(name).unlink()


def generation_controls(context_tokens=None, batch_tokens=None, temperature=0.7, thinking=None):
    """Validate explicit request-local allocations, never persisted model settings."""
    if context_tokens is not None and (type(context_tokens) is not int or not 512 <= context_tokens <= 131072):
        raise ValueError("Evaluation context must be an integer from512 to131072")
    if batch_tokens is not None and (type(batch_tokens) is not int or not 16 <= batch_tokens <= 2048):
        raise ValueError("Evaluation batch must be an integer from16 to2048")
    if type(temperature) not in (float, int) or not 0 <= temperature <= 2:
        raise ValueError("Evaluation temperature must be between0 and2")
    if thinking is not None and type(thinking) is not bool:
        raise ValueError("Evaluation thinking control must be boolean or omitted")
    return {"context_tokens": context_tokens, "batch_tokens": batch_tokens,
            "temperature": temperature, "thinking": thinking}


async def run_evaluation(cases, *, model, output, url="http://127.0.0.1:11434",
                         request_seconds=60, total_seconds=600, transport=None, external_comparison=None,
                         context_tokens=None, batch_tokens=None, temperature=0.7, thinking=None):
    """Real HTTP protocol, optional httpx mock transport for offline verification.

    No retries, hidden generation, pulls, unloads or context/model-setting writes.
    A total wall-clock timeout covers preflight and each bounded request. Client
    cancellation closes its stream; Ollama server-side GPU cancellation is not
    guaranteed by an HTTP disconnect and must not be claimed as such.
    """
    import asyncio
    import time
    import httpx
    if not 0 < request_seconds <= 120 or not 0 < total_seconds <= 1200:
        raise ValueError("Deadlines exceed allowed bounds")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("An explicit installed model is required")
    controls = generation_controls(context_tokens, batch_tokens, temperature, thinking)
    url = loopback_url(url)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    rows = [{**case, "status": "pending", "raw_output": "", "first_token_seconds": None,
             "total_seconds": None, "provider_finish_reason": None, "output_tokens": None,
             "prompt_tokens": None, "provider_metrics": {}, "error": None,
             "manual_ratings": dict(RATINGS), "mechanical_flags": None, "thinking_characters": 0} for case in cases]
    report = {"schema_version": 1, "mode": "run", "model": model, "ollama_url": url,
              "generation_executed": False, "status": "running", "cases": rows,
              "generation_controls": controls,
              "request_seconds": request_seconds, "total_deadline_seconds": total_seconds,
              "manual_review_required": True, "quality_scores": None,
              "method": "Standalone synthetic prompts, not production engine/context-retrieval verification",
              "external_comparison": external_comparison or load_external_samples(None, cases),
              "limitations": ["first_token_seconds measures first visible text, not tokenizer events",
                              "Mechanical flags do not measure agency/coherence/personality",
                              "Closing a timed-out HTTP stream does not prove server-side inference stopped"]}
    # Reserve exclusively, so a typo cannot overwrite another run or a user file.
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=True)
    started = time.monotonic()
    deadline = started + total_seconds
    _persist(output, report)

    def remaining():
        return max(0.0, deadline - time.monotonic())

    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(min(request_seconds, total_seconds))) as client:
            # Only installed model discovery; this cannot pull or start a model.
            try:
                async with asyncio.timeout(min(request_seconds, remaining())):
                    response = await client.get(url + "/api/tags")
                    response.raise_for_status()
                    names = {m.get("name") for m in response.json().get("models", []) if isinstance(m, dict)}
                    if model not in names:
                        raise ValueError("Exact model is not installed; no model will be downloaded")
            except (httpx.HTTPError, ValueError, TypeError, AttributeError, TimeoutError, RuntimeError) as exc:
                report["status"] = "preflight_failed"
                report["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
                for row in rows:
                    row.update(status="skipped", error="Model preflight failed; generation not attempted")
                return report

            for row in rows:
                if not remaining():
                    report["status"] = "deadline_exceeded"
                    break
                row["status"] = "running"
                _persist(output, report)
                case_started = time.monotonic()
                terminal_seen = False
                payload = {"model": model, "messages": row["messages"], "stream": True,
                           "options": {"num_predict": row["max_tokens"], "temperature": temperature, "top_p": 0.95}}
                # Omitted controls retain the old observational behaviour. Explicit
                # controls apply to this request only; never rewrite model settings.
                if context_tokens is not None:
                    payload["options"]["num_ctx"] = context_tokens
                if batch_tokens is not None:
                    payload["options"]["num_batch"] = batch_tokens
                if thinking is not None:
                    payload["think"] = thinking
                budget = remaining()
                timer = asyncio.timeout(min(request_seconds, budget))
                try:
                    async with timer:
                        report["generation_executed"] = True
                        async with client.stream("POST", url + "/api/chat", json=payload) as response:
                            response.raise_for_status()
                            byte_count = 0
                            buffer = b""
                            async for chunk in response.aiter_bytes():
                                byte_count += len(chunk)
                                if byte_count > 2 * 1024 * 1024:
                                    raise ValueError("Provider response exceeded 2 MiB safety cap")
                                buffer += chunk
                                while b"\n" in buffer:
                                    line, buffer = buffer.split(b"\n", 1)
                                    if line.strip():
                                        frame = json.loads(line)
                                        _consume_frame(frame, row, case_started, time.monotonic)
                                        if frame.get("done") is True:
                                            terminal_seen = True
                                            break
                                if terminal_seen:
                                    break
                            if buffer.strip() and not terminal_seen:
                                frame = json.loads(buffer)
                                _consume_frame(frame, row, case_started, time.monotonic)
                                terminal_seen = frame.get("done") is True
                            if not terminal_seen:
                                raise ValueError("EOF without a terminal provider frame")
                    row["status"] = "completed"
                except (TimeoutError, httpx.TimeoutException) as exc:
                    row.update(status="timeout", error=f"{type(exc).__name__}: request or total deadline reached")
                    # An event-loop timer may fire a clock tick early on Windows.
                    # Classify its own cancellation by the budget that armed it.
                    total_expired = budget <= request_seconds if timer.expired() else not remaining()
                    report["status"] = "deadline_exceeded" if total_expired else "request_timeout"
                    # A disconnected provider may still be working. Do not pile
                    # another generation onto it after an uncertain timeout.
                    break
                except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError, RuntimeError) as exc:
                    row.update(status="failed", error=f"{type(exc).__name__}: {str(exc)[:500]}")
                except asyncio.CancelledError:
                    row.update(status="interrupted", error="Evaluation cancelled; partial output retained")
                    report["status"] = "interrupted"
                    break
                finally:
                    row["total_seconds"] = time.monotonic() - case_started
                    row["mechanical_flags"] = mechanical_flags(row["raw_output"], row["provider_finish_reason"], terminal_seen)
                    _persist(output, report)
            if report["status"] == "running":
                report["status"] = ("deadline_exceeded" if not remaining() else
                                    "completed_with_failures" if any(r["status"] != "completed" for r in rows) else "completed")
    except asyncio.CancelledError:
        report["status"] = "interrupted"
    finally:
        for row in rows:
            if row["status"] == "pending":
                row.update(status="skipped", error="Not attempted: " + report["status"])
        report["elapsed_seconds"] = time.monotonic() - started
        _persist(output, report)
    return report


def _consume_frame(frame, row, started, clock):
    if not isinstance(frame, dict):
        raise ValueError("Provider frame must be an object")
    if "error" in frame:
        raise ValueError("Provider error: " + str(frame["error"])[:500])
    thinking = frame.get("message", {}).get("thinking", "") or ""
    if not isinstance(thinking, str):
        raise ValueError("Provider thinking field must be text")
    row["thinking_characters"] = row.get("thinking_characters", 0) + len(thinking)
    text = frame.get("message", {}).get("content", "")
    if not isinstance(text, str):
        raise ValueError("Provider content must be text")
    if text:
        if row["first_token_seconds"] is None:
            row["first_token_seconds"] = clock() - started
        row["raw_output"] += text
    if frame.get("done") is True:
        row["provider_finish_reason"] = frame.get("done_reason")
        for source, target in (("eval_count", "output_tokens"), ("prompt_eval_count", "prompt_tokens")):
            value = frame.get(source)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                row[target] = value
        for key in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration"):
            value = frame.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                row["provider_metrics"][key] = value  # Ollama nanoseconds; raw, not guessed


def main(argv=None, *, legacy=False):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Offline plan only (also the default)")
    mode.add_argument("--run", action="store_true", help="Explicitly permit bounded loopback inference")
    parser.add_argument("--compare-baseline", action="store_true")
    parser.add_argument("--model", help="Exact installed Ollama model; never auto-selected or downloaded")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--output", type=Path, help="New report path; existing files are never overwritten")
    parser.add_argument("--external-samples", type=Path, help="Owner-supplied manual JSON samples; no external requests or quality scores")
    parser.add_argument("--request-seconds", type=float, default=60)
    parser.add_argument("--total-seconds", type=float, default=600)
    parser.add_argument("--context-tokens", type=int, help="Explicit request-local context allocation; omitted preserves provider default")
    parser.add_argument("--batch-tokens", type=int, help="Explicit request-local prompt batch; no stored setting change")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--thinking", choices=("on", "off"), help="Explicit provider thinking control when supported")
    args = parser.parse_args(argv)
    try:
        url = loopback_url(args.ollama_url)
        controls = generation_controls(args.context_tokens, args.batch_tokens, args.temperature,
                                       None if args.thinking is None else args.thinking == "on")
    except ValueError as exc:
        parser.error(str(exc))
    if not 0 < args.request_seconds <= 120 or not 0 < args.total_seconds <= 1200:
        parser.error("request deadline must be >0 and <=120 seconds; total deadline >0 and <=1200 seconds")
    if args.run and (not args.model or not args.output):
        parser.error("--run requires an explicit --model and new --output path")
    if args.run and args.output.exists():
        parser.error("--output already exists; choose a new report path")
    cases = build_cases((150, 250, 350, 500), args.compare_baseline, ("simple",)) if legacy else build_cases(compare_baseline=args.compare_baseline)
    try:
        comparison = load_external_samples(args.external_samples, cases)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        parser.error("Invalid --external-samples: " + type(exc).__name__)
    plan = {"schema_version": 1, "generation_executed": False, "mode": "dry_run", "cases": cases,
            "method": "Standalone synthetic prompts, not production engine/context-retrieval verification",
            "manual_review_required": True, "quality_scores": None,
            "request_seconds": args.request_seconds, "total_seconds": args.total_seconds,
            "external_comparison": comparison, "generation_controls": controls}
    if not args.run:
        print(json.dumps(plan, ensure_ascii=True, indent=2))
        return 0
    # asyncio may create a local wake-up socket on Windows. Even its import is
    # deferred so the strict socket-denied dry-run path needs none of it.
    import asyncio
    report = asyncio.run(run_evaluation(cases, model=args.model, url=url, output=args.output,
                                        request_seconds=args.request_seconds, total_seconds=args.total_seconds,
                                        external_comparison=comparison, **controls))
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
