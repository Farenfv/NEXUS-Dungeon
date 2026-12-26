"""Play the same scripted turns on a long story at two context sizes (real Orion).

Imports the long fixture bundle into a throwaway NEXUS backend, sets the
context, lets NEXUS build its normal memory (summaries for text that no longer
fits, Story State) via /memory/refresh, then plays identical turns. Records
narration, timings and the context report for side-by-side reading.
  python -E scripts/context_compare.py --api http://127.0.0.1:8433 --bundle FIXTURE.json \
      --context 122880 --out compare-120k.json
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.live_v6_eval import AGENCY, last_ai, sse_turn, wait_memory  # noqa: E402

TURNS = [
    ("story", "Brother Aldous arrives at the Drowned Lantern, rain dripping from his hood, and sits across from you."),
    ("say", "Brother Aldous, I have brought you the abbess's ledger. Do you remember what you swore to me, and on what?"),
    ("say", "And where have you kept it all this time?"),
    ("do", "roll up my left sleeve and show Wren my scars when he asks how I got them"),
    ("story", "The door bangs open. Mira Quell walks in, shaking rain from her green scarf, and grins at you."),
    ("say", "Mira. You have some nerve showing your face to me after the marshes."),
    ("story", "Through the tavern window, a ship with black sails and a weeping-woman figurehead glides into the harbour."),
    ("say", "Aldous, Mira — either of you know that ship? I've seen it before."),
]
CHECKS = {  # details planted only in the first chapters of the fixture
    1: ["Graywater", "bell", "sword"],
    2: ["not have", "don.t have", "possession", "trust", "lost", "letter"],  # the story: Aldous does not have it
    3: ["wolf", "Kelder", "pass", "Tobias"],
    5: ["map", "marsh", "sold", "stole", "guild"],
    7: ["Widow", "Hymn"],
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--bundle", required=True)
    ap.add_argument("--context", type=int, required=True)
    ap.add_argument("--model", default="hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-refresh", type=int, default=40)
    a = ap.parse_args()
    assert not a.api.rstrip("/").endswith(":8420")
    out = Path(a.out)
    rep = {"context": a.context, "setup": [], "turns": []}

    def save():
        out.write_text(json.dumps(rep, indent=1, ensure_ascii=False), encoding="utf-8")

    with httpx.Client(base_url=a.api.rstrip("/") + "/", timeout=1800, trust_env=False) as c:
        data = Path(a.bundle).read_bytes()
        adv = c.post("/api/adventures/import", files={"file": ("long.nexus.json", data, "application/json")}).json()["id"]
        c.patch(f"/api/adventures/{adv}", json={"context_tokens": a.context, "model_name": a.model, "max_tokens": 200})
        rep["adventure_id"] = adv
        # Build NEXUS's normal memory for this context: summaries + state at the head.
        t0 = time.monotonic()
        for i in range(a.max_refresh):
            t = time.monotonic()
            r = c.post(f"/api/adventures/{adv}/memory/refresh").json()
            rep["setup"].append({"i": i, "result": r, "seconds": round(time.monotonic() - t, 1)})
            save()
            print("refresh", i, r, round(time.monotonic() - t, 1), flush=True)
            if not r.get("summaries") and not r.get("merged"):
                break
            rep_now = c.get(f"/api/adventures/{adv}/memory").json()["report"]
            if rep_now["recent_messages"] >= rep_now["total_messages"]:
                break  # the whole story is in the window verbatim; further summaries are pre-emptive only
        rep["setup_seconds"] = round(time.monotonic() - t0, 1)
        m = wait_memory(c, adv)
        rep["report_before"] = m["report"]
        rep["state_before"] = m["state"]
        save()
        for i, (action, content) in enumerate(TURNS):
            r = sse_turn(c, adv, action, content)
            m = wait_memory(c, adv, limit=900)
            text = last_ai(c, adv)
            hits = {k: bool(re.search(k, text, re.I)) for k in CHECKS.get(i, [])}
            rep["turns"].append({"i": i, "action": action, "content": content, "narration": text,
                                 "turn_seconds": r["seconds"], "memory_seconds": m["_wait"],
                                 "finish": (r["done"] or {}).get("finish_reason"), "detail_hits": hits,
                                 "agency_flags": [p for p in AGENCY if re.search(p, text, re.I)],
                                 "context_used": m["report"]["used"], "recent_messages": m["report"]["recent_messages"],
                                 "total_messages": m["report"]["total_messages"]})
            save()
            print(f"turn {i}: {r['seconds']}s + mem {m['_wait']}s hits={hits} :: {text[:120]!r}", flush=True)
        print("done", flush=True)


if __name__ == "__main__":
    main()
