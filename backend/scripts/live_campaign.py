"""Longer LIVE campaign through the real NEXUS engine (real Orion + ComfyUI).

Multiple characters (an imported card + narrator-introduced NPCs), location
changes, unresolved plotlines, two branch points and illustrations at several
points so character consistency can be reviewed. Throwaway backend only:
  NEXUS_DB_PATH=<scratch>/campaign.db python -E -m uvicorn app.main:app --port 8433
  python -E scripts/live_campaign.py --api http://127.0.0.1:8433 --model NAME --out report.json
Mechanical checks only (stale scenes, duplicate promises, agency phrases); the
transcript and images are the evidence.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.live_v6_eval import AGENCY, CARD, last_ai, sse_turn, wait_images, wait_memory  # noqa: E402
from app.memory import _revises  # noqa: E402

OPENING = ("Fog rolls over the Gullhaven docks at dusk. Seren Vale leans against a barrel of salt, watching you with "
           "sea-green eyes. Behind her, an old ferryman in a patched brown coat is coiling rope beside his "
           "flat-bottomed boat, humming to himself. You came here to find your sister Lina, who stopped writing a "
           "month ago.")
# (action, content, illustrate_after)
TURNS = [
    ("say", "Seren, my sister Lina came through here a month ago. Have you seen her?", False),
    ("do", "walk over to the ferryman and ask his name and whether he takes passengers to the Isle of Teeth", False),
    ("say", "If you take me across tonight, will you swear to wait for me at the island until dawn?", False),
    ("do", "agree to the ferryman's terms, pay him, and ask Seren to come with us", False),
    ("continue", "", True),  # scene 1: docks / departure
    ("do", "keep watch over the side of the boat as we cross the Shoals", False),
    ("say", "Seren, what exactly is on the Isle of Teeth?", False),
    ("do", "step off the boat onto the island's black shingle beach", False),
    ("do", "follow the path uphill toward the ruined abbey with Seren", True),  # scene 2: island / abbey
    ("do", "search the abbey courtyard for any sign of Lina", False),
    ("say", "Who's there? Show yourself.", False),
    ("say", "I'm looking for my sister, Lina. Do you know her?", False),
    ("do", "ask the stranger what happened to the people who lived in the abbey", False),
    ("do", "go down into the abbey crypt with a lantern", True),  # scene 3: crypt, new characters present
    ("do", "read the names carved into the crypt wall", False),
    ("say", "Seren, you knew about this place, didn't you? Tell me the truth.", False),
    ("do", "take Lina's silver hairpin from the altar and put it in my pocket", False),
    ("do", "climb back up and hurry to the beach before dawn", False),
    ("say", "Ferryman, you kept your word. Take us back to Gullhaven.", True),  # scene 4: return crossing
    ("do", "walk into the Drowned Lantern tavern in Gullhaven and find a quiet table", False),
    ("say", "Seren, what do I owe you now? And what do we still not know about Lina?", False),
]
BRANCH_FROM_TURN = 9  # alternative path taken after this turn index is undone
BRANCH_TURNS = [
    ("do", "leave the abbey alone and walk to the island's lighthouse instead", False),
    ("say", "Hello? Is anyone keeping this light?", False),
    ("do", "climb to the top of the lighthouse and look back toward Gullhaven", False),
]


def duplicate_pairs(items: list[str]) -> list[tuple[str, str]]:
    return [(a, b) for i, a in enumerate(items) for b in items[i + 1:] if _revises(a, b) or _revises(b, a)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--context", type=int, default=262144)
    ap.add_argument("--max-turns", type=int, default=len(TURNS))
    ap.add_argument("--no-images", action="store_true", help="no scene illustrations (auto portraits still run)")
    ap.add_argument("--no-branch", action="store_true")
    a = ap.parse_args()
    assert not a.api.rstrip("/").endswith(":8420"), "never the production backend"
    out = Path(a.out)
    folder = out.parent / "campaign_images"
    folder.mkdir(exist_ok=True)
    report = {"model": a.model, "context": a.context, "turns": [], "branch": [], "started": time.strftime("%H:%M:%S")}

    def save():
        out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")

    def play(c, adv, action, content, illustrate, rows, prev_scene):
        r = sse_turn(c, adv, action, content)
        m = wait_memory(c, adv)
        text = last_ai(c, adv)
        state = m.get("state") or {}
        row = {"action": action, "content": content, "narration": text, "turn_seconds": r["seconds"],
               "memory_wait_seconds": m["_wait"], "finish": (r["done"] or {}).get("finish_reason"),
               "agency_flags": [p for p in AGENCY if re.search(p, text, re.I)], "state": state,
               "scene_stale": bool(prev_scene) and state.get("scene") == prev_scene,
               "duplicate_promises": duplicate_pairs(state.get("promises") or []),
               "duplicate_threads": duplicate_pairs(state.get("threads") or []),
               "characters": [{k: ch.get(k) for k in ("name", "auto_created", "appearance", "story_role", "portrait_id")}
                              for ch in c.get(f"/api/adventures/{adv}/characters").json()]}
        if illustrate:
            job = c.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
            row["scene_image"] = job["id"]
        rows.append(row)
        save()
        print(f"[{len(rows)}] {action}: {r['seconds']}s + mem {m['_wait']}s stale={row['scene_stale']} "
              f"dupP={len(row['duplicate_promises'])} :: {text[:110]!r}", flush=True)
        return state.get("scene")

    with httpx.Client(base_url=a.api.rstrip("/") + "/", timeout=120, trust_env=False) as c:
        adv = c.post("/api/adventures", json={"title": "Live campaign", "mode": "adventure", "model_name": a.model,
                                               "opening": OPENING, "max_tokens": 200}).json()["id"]
        c.patch(f"/api/adventures/{adv}", json={"context_tokens": a.context, "track_state": True, "auto_summarize": True})
        report["adventure_id"] = adv
        c.post(f"/api/adventures/{adv}/characters/import",
               files={"file": ("seren.json", json.dumps(CARD).encode(), "application/json")})
        scene = None
        branch_parent = None
        for i, (action, content, illustrate) in enumerate(TURNS[:a.max_turns]):
            scene = play(c, adv, action, content, illustrate and not a.no_images, report["turns"], scene)
            if i == BRANCH_FROM_TURN - 1:
                branch_parent = c.get(f"/api/adventures/{adv}/story").json()["path"][-1]["id"]
        report["main_final_prompt_reference"] = wait_memory(c, adv)["prompt"][-1]["content"][:8000]
        save()
        if a.no_branch:
            report["finished"] = time.strftime("%H:%M:%S")
            save()
            print("done", flush=True)
            return
        # Branch: return to the moment before turn BRANCH_FROM_TURN and take another path.
        path = c.get(f"/api/adventures/{adv}/story").json()["path"]
        ids = [n["id"] for n in path]
        undo = sum(1 for n in path[ids.index(branch_parent) + 1:] if n["role"] == "user")
        for _ in range(undo):
            c.post(f"/api/adventures/{adv}/undo")
        report["branch_undo"] = undo
        scene = None
        for action, content, illustrate in BRANCH_TURNS:
            scene = play(c, adv, action, content, illustrate, report["branch"], scene)
        report["branch_prompt_reference"] = wait_memory(c, adv)["prompt"][-1]["content"][:6000]
        save()
        jobs = wait_images(c, adv, limit=1500)
        for j in jobs:
            if j["status"] == "done":
                (folder / f"{j['kind']}-{j['id'][:8]}.png").write_bytes(c.get(f"/api/images/{j['id']}/file").content)
        report["images"] = jobs
        report["characters_final"] = c.get(f"/api/adventures/{adv}/characters").json()
        report["finished"] = time.strftime("%H:%M:%S")
        save()
        print("done", flush=True)


if __name__ == "__main__":
    main()
