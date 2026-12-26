"""Bounded real-model END-TO-END campaign evaluation through the actual NEXUS engine.

Runs scripted player turns against a NEXUS backend that the caller started on a
NON-production port with a throwaway NEXUS_DB_PATH. Never targets :8420. Records
verbatim narration, timings, finish reasons and the context report, then computes
mechanical flags (repetition, agency intrusions, unfinished endings, cliches).
Mechanical flags are NOT quality scores; read the transcript.

Usage (owner-approved GPU only):
  python -E scripts/campaign_eval.py --api http://127.0.0.1:8433 --model NAME \
      --context 32768 --output report.json [--turns 30] [--total-seconds 900]
"""
from __future__ import annotations

import argparse
import json
import re
import time
import uuid
from pathlib import Path

import httpx

SYSTEM = ""  # use NEXUS's built-in narrator prompt, as production does
DESCRIPTION = (
    "Saltmere is a storm-battered fishing town on a cliff. The player is a young cartographer who "
    "arrived to map the drowned caves beneath the old lighthouse."
)
PLOT = (
    "- Mara Voss: the gruff, sardonic retired sailor who keeps the lighthouse. Speaks in short, "
    "blunt sentences and nautical slang. Holds the player's brass compass.\n"
    "- Brother Ilan: a soft-spoken monk of the Tide Chapel. Formal, gentle, never uses contractions. "
    "Secretly knows the caves hold the drowned bell of the old chapel.\n"
    "- The blue door at the lighthouse base is locked; its copper key is broken in two.\n"
    "- The north gate of the town has been rusted shut for twenty years.\n"
    "- Only the player decides what the player does, says, thinks or feels."
)
OPENING = (
    "Rain hammers the shutters of the lighthouse keeper's room. Mara Voss sets a chipped mug of tea in "
    "front of you and drops your brass compass beside it. \"You'll want this down in the caves,\" she says. "
    "\"If you're fool enough to go.\""
)
ACTIONS = [
    ("say", "Why do you think I'm a fool for going?"),
    ("do", "drink the tea and study the compass needle"),
    ("do", "ask Mara about the broken copper key"),
    ("say", "Is there anyone else in town who knows about the caves?"),
    ("do", "put on my coat and head into the rain toward the Tide Chapel"),
    ("continue", ""),
    ("say", "Brother Ilan? Mara sent me. I'm mapping the drowned caves."),
    ("do", "show him my half-finished map of the cliffs"),
    ("say", "What is down there that you're not telling me?"),
    ("story", "A bell tolls once from somewhere beneath the chapel floor, though the chapel has no bell."),
    ("do", "kneel and press my ear to the stone floor"),
    ("continue", ""),
    ("say", "Brother, you heard that too. Don't pretend you didn't."),
    ("do", "walk back to the lighthouse with Ilan and tell Mara what happened"),
    ("say", "Mara, Ilan, can either of you get the blue door open without the key?"),
    ("do", "try to fit the two halves of the copper key together in the lock"),
    ("continue", ""),
    ("do", "take a lantern and climb down the stairs behind the blue door"),
    ("do", "check my compass in the dark tunnel"),
    ("say", "Mara, stay close. Ilan, what does the inscription on the wall say?"),
    ("continue", ""),
    ("do", "sketch the tunnel junction on my map and mark the left passage"),
    ("story", "Cold seawater begins to rise around your ankles; the tide is coming in."),
    ("do", "hurry down the left passage toward the sound of the bell"),
    ("continue", ""),
    ("say", "Ilan, is that the drowned bell of the old chapel?"),
    ("do", "wade to the bell and wipe the barnacles from its rim"),
    ("continue", ""),
    ("do", "head back up before the tide traps us, then ask Mara what she thinks we should do next"),
    ("say", "Tomorrow at low tide we come back with ropes. Agreed?"),
]
AGENCY = [
    r"\byou (?:say|said|reply|replied|answer|answered|shout|shouted|whisper|ask|asked|yell|yelled|scream|screamed|call|called|cry|cried|mutter|muttered|murmur|murmured)\b(?![^.]*\?)",
    r"\byou decide\b", r"\byou feel (?:a |an )?(?:sense|wave|surge|pang)\b",
    r"\byou (?:think|realize|realise) that\b",
    r"\"[^\"]{3,}\"\s*,?\s*you (?:say|reply|whisper|answer)",
]
CLICHES = ["shiver down", "spine", "tapestry", "testament to", "a mix of", "eyes sparkling", "barely above a whisper",
           "can't help but", "little did", "ministrations", "the air is thick", "palpable", "delve", "dance of"]


def words(text):
    return re.findall(r"[a-z']+", text.lower())


def trigrams(text):
    w = words(text)
    return {tuple(w[i:i + 3]) for i in range(len(w) - 2)}


def analyze(turns):
    flags = []
    for i, turn in enumerate(turns):
        text = turn["narration"]
        tg = trigrams(text)
        prev = [trigrams(t["narration"]) for t in turns[max(0, i - 5):i]]
        overlap = max((len(tg & p) / max(1, len(tg)) for p in prev), default=0.0)
        opening = " ".join(words(text)[:4])
        agency = [m.group(0) for pattern in AGENCY for m in re.finditer(pattern, text, re.I)]
        stripped = text.rstrip()
        flags.append({
            "turn": i + 1,
            "chars": len(text),
            "trigram_overlap_prev5": round(overlap, 3),
            "opening4": opening,
            "agency_hits": agency,
            "cliches": [c for c in CLICHES if c in text.lower()],
            "ends_cleanly": bool(stripped) and stripped[-1] in ".!?\"'”’*…)",
            "empty": not stripped,
        })
    openings = [f["opening4"] for f in flags]
    summary = {
        "turns": len(flags),
        "empty": sum(f["empty"] for f in flags),
        "unclean_endings": sum(not f["ends_cleanly"] for f in flags),
        "agency_turns": sum(bool(f["agency_hits"]) for f in flags),
        "cliche_turns": sum(bool(f["cliches"]) for f in flags),
        "mean_trigram_overlap": round(sum(f["trigram_overlap_prev5"] for f in flags) / max(1, len(flags)), 3),
        "max_trigram_overlap": max((f["trigram_overlap_prev5"] for f in flags), default=0),
        "repeated_openings": len(openings) - len(set(openings)),
        "mean_chars": round(sum(f["chars"] for f in flags) / max(1, len(flags))),
    }
    return flags, summary


def add_timing(report):
    timed = [t for t in report["turns"] if t.get("total_seconds")]
    if timed:
        report["summary"]["median_turn_seconds"] = sorted(t["total_seconds"] for t in timed)[len(timed) // 2]
        report["summary"]["max_turn_seconds"] = max(t["total_seconds"] for t in timed)
        report["summary"]["finish_reasons"] = {r: sum(t.get("finish_reason") == r for t in timed)
                                               for r in {t.get("finish_reason") for t in timed}}


def run_turn(client, adv_id, action_type, content, deadline):
    started = time.monotonic()
    first = None
    text, done, error, status, context = "", None, None, [], None
    body = {"action_type": action_type, "content": content, "request_id": "eval-" + uuid.uuid4().hex}
    with client.stream("POST", f"/api/adventures/{adv_id}/actions", json=body,
                       timeout=httpx.Timeout(max(5.0, min(120.0, deadline - time.monotonic())))) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            kind = event.get("type")
            if kind == "token":
                if first is None:
                    first = time.monotonic() - started
                text += event.get("text", "")
            elif kind == "status":
                status.append(event.get("message"))
            elif kind == "error":
                error = event.get("message")
            elif kind == "done":
                done = event
            elif isinstance(event.get("context"), dict):
                ctx = event["context"]
                context = {k: ctx.get(k) for k in ("used", "budget", "context_tokens", "recall_mode", "warnings")}
                context["recalled"] = len(ctx.get("recall_evidence") or [])
                context["retrieval_modes"] = sorted({e.get("retrieval_mode", "?") for e in ctx.get("recall_evidence") or []})
    return {"action_type": action_type, "action": content, "narration": text.strip(),
            "first_token_seconds": None if first is None else round(first, 2),
            "total_seconds": round(time.monotonic() - started, 2),
            "finish_reason": (done or {}).get("finish_reason"), "done": done is not None,
            "status": status, "error": error, "context": context,
            "done_meta": {k: v for k, v in (done or {}).items() if k not in ("type", "text", "content")}}


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--api", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--context", type=int, default=32768)
    p.add_argument("--max-tokens", type=int, default=160)
    p.add_argument("--temperature", type=float, default=0.9)
    p.add_argument("--turns", type=int, default=len(ACTIONS))
    p.add_argument("--total-seconds", type=float, default=900)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--reanalyze", type=Path, help="Offline: recompute flags for an existing report into --output")
    a = p.parse_args(argv)
    if a.reanalyze:
        report = json.loads(a.reanalyze.read_text(encoding="utf-8"))
        report["flags"], report["summary"] = analyze([t for t in report["turns"] if "narration" in t])
        add_timing(report)
        a.output.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(report["summary"], indent=1))
        return 0
    if a.api.rstrip("/").endswith(":8420"):
        raise SystemExit("Refusing the production backend port")
    if a.output.exists():
        raise SystemExit("Output exists; not overwriting")
    deadline = time.monotonic() + min(a.total_seconds, 1200)
    report = {"model": a.model, "context_tokens": a.context, "max_tokens": a.max_tokens,
              "temperature": a.temperature, "status": "running", "turns": [],
              "method": "Real model through the actual NEXUS engine on a throwaway DB; mechanical flags are not quality scores."}
    with httpx.Client(base_url=a.api, trust_env=False) as client:
        adv = client.post("/api/adventures", json={
            "title": "Campaign eval: Saltmere", "mode": "adventure", "model_name": a.model,
            "description": DESCRIPTION, "plot_essentials": PLOT, "opening": OPENING,
            "max_tokens": a.max_tokens}).json()
        client.patch(f"/api/adventures/{adv['id']}", json={"context_tokens": a.context,
                                                            "temperature": a.temperature}).raise_for_status()
        report["adventure_id"] = adv["id"]
        for action_type, content in ACTIONS[:a.turns]:
            if time.monotonic() > deadline:
                report["status"] = "deadline"
                break
            try:
                report["turns"].append(run_turn(client, adv["id"], action_type, content, deadline))
            except Exception as exc:  # record and stop; never retry silently
                report["turns"].append({"action_type": action_type, "action": content, "narration": "",
                                        "error": f"{type(exc).__name__}: {exc}"[:300]})
                report["status"] = "error"
                break
            tmp = a.output.with_suffix(".partial.json")
            tmp.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    if report["status"] == "running":
        report["status"] = "completed"
    report["flags"], report["summary"] = analyze([t for t in report["turns"] if "narration" in t])
    add_timing(report)
    a.output.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    a.output.with_suffix(".partial.json").unlink(missing_ok=True)
    print(json.dumps(report["summary"], indent=1))
    return 0 if report["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
