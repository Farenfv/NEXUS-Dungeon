"""Bounded LIVE end-to-end check of NEXUS v6 features (real Orion + real ComfyUI).

Caller starts a throwaway backend (never :8420), e.g.
  NEXUS_DB_PATH=<scratch>/live.db python -E -m uvicorn app.main:app --port 8433
Then: python -E scripts/live_v6_eval.py --api http://127.0.0.1:8433 --model NAME --out report.json
Records verbatim narration, Story State after every turn, characters, image jobs
(with reference ids) and saves rendered PNGs next to the report. Mechanical
checks only; read the transcript and look at the images.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import httpx

CARD = {"spec": "chara_card_v2", "spec_version": "2.0", "data": {
    "name": "Seren Vale",
    "description": ("Seren Vale is a sea witch of about forty who trades charms on the Gullhaven docks. "
                    "She has long silver-white hair in a single thick braid, sea-green eyes, a thin pale scar "
                    "across her left cheek, and always wears a dark blue oilskin coat over a grey wool dress."),
    "personality": "Sly, patient, quietly kind under a mocking manner. Never gives anything for free.",
    "scenario": "{{user}} has come to Gullhaven to find a missing sister.",
    "first_mes": "", "mes_example": "<START>\n{{user}}: Can you help me?\n{{char}}: Help is a tide, love. It goes out as often as it comes in.",
    "creator_notes": "", "tags": ["sea"],
    "post_history_instructions": "Seren talks about bargains in terms of tides, salt and debts.",
    "extensions": {"depth_prompt": {"prompt": "Seren taps her scar when she lies.", "depth": 4}},
}}
OPENING = ("Fog rolls over the Gullhaven docks at dusk. Seren Vale leans against a barrel of salt, watching you "
           "with sea-green eyes. Behind her, an old ferryman in a patched brown coat is coiling rope beside his "
           "flat-bottomed boat, humming to himself.")
TURNS = [
    ("say", "Seren, I'm looking for my sister Lina. She came here a month ago and stopped writing."),
    ("do", "walk over to the old ferryman and ask him his name"),
    ("say", "If you take me across to the Isle of Teeth tonight, will you promise to wait for me until dawn?"),
    ("continue", ""),
    ("do", "pay the ferryman two silver coins and step into the boat"),
    ("say", "Seren, are you coming with us or not?"),
    ("do", "look back at the docks as the boat pulls away"),
    ("say", "Ferryman, remind me exactly what you promised me back on the dock."),
]
BRANCH_ALT = ("do", "decide not to cross tonight and walk back to the inn alone")
AGENCY = [r"\byou (?:say|said|reply|replied|answer|answered|shout|whisper|ask|asked|yell)\b(?![^.]*\?)",
          r"\byou decide\b", r"\byou agree\b", r"\byou nod\b"]


def sse_turn(c: httpx.Client, adv: str, action: str, content: str) -> dict:
    t0 = time.monotonic()
    text, events = "", []
    with c.stream("POST", f"/api/adventures/{adv}/actions", json={"action_type": action, "content": content},
                  timeout=600) as r:
        r.raise_for_status()
        buf = ""
        for chunk in r.iter_text():
            buf += chunk.replace("\r\n", "\n")
            while "\n\n" in buf:
                block, buf = buf.split("\n\n", 1)
                for line in block.splitlines():
                    if line.startswith("data:"):
                        try:
                            ev = json.loads(line[5:].strip())
                        except ValueError:
                            continue
                        events.append(ev)
                        if ev.get("type") == "token":
                            text += ev.get("text", "")
    done = next((e for e in reversed(events) if e.get("type") in ("done", "error")), {})
    return {"seconds": round(time.monotonic() - t0, 1), "event": done.get("type"), "done": done, "streamed": text}


def wait_memory(c: httpx.Client, adv: str, limit=300) -> dict:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        m = c.get(f"/api/adventures/{adv}/memory", timeout=120).json()
        if not m.get("pending"):
            m["_wait"] = round(time.monotonic() - t0, 1)
            return m
        time.sleep(1)
    raise TimeoutError("memory update did not finish")


def wait_images(c: httpx.Client, adv: str, limit=900) -> list:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        jobs = c.get(f"/api/adventures/{adv}/images").json()
        if all(j["status"] in ("done", "error", "cancelled") for j in jobs):
            return jobs
        time.sleep(2)
    raise TimeoutError("images did not finish")


def last_ai(c: httpx.Client, adv: str) -> str:
    path = c.get(f"/api/adventures/{adv}/story").json()["path"]
    return next((n["content"] for n in reversed(path) if n["role"] == "ai"), "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--context", type=int, default=122880)
    ap.add_argument("--skip-images", action="store_true")
    a = ap.parse_args()
    assert not a.api.rstrip("/").endswith(":8420"), "never the production backend"
    out = Path(a.out)
    report = {"model": a.model, "context": a.context, "turns": [], "started": time.strftime("%H:%M:%S")}

    def save():
        out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")

    with httpx.Client(base_url=a.api.rstrip("/") + "/", timeout=120, trust_env=False) as c:
        adv = c.post("/api/adventures", json={"title": "Live v6 check", "mode": "adventure", "model_name": a.model,
                                               "opening": OPENING, "max_tokens": 160}).json()["id"]
        c.patch(f"/api/adventures/{adv}", json={"context_tokens": a.context, "track_state": True, "auto_summarize": True})
        report["adventure_id"] = adv
        imp = c.post(f"/api/adventures/{adv}/characters/import",
                     files={"file": ("seren.json", json.dumps(CARD).encode(), "application/json")}).json()
        seren_id = imp["character"]["id"]
        report["import"] = {"name": imp["character"]["name"], "spec": imp.get("spec")}
        ferry_turn_ai = None
        for i, (action, content) in enumerate(TURNS):
            r = sse_turn(c, adv, action, content)
            m = wait_memory(c, adv)
            text = last_ai(c, adv)
            chars = c.get(f"/api/adventures/{adv}/characters").json()
            row = {"i": i, "action": action, "content": content, "narration": text, "turn_seconds": r["seconds"],
                   "memory_wait_seconds": m["_wait"], "event": r["event"],
                   "finish": (r["done"] or {}).get("finish_reason"),
                   "agency_flags": [p for p in AGENCY if re.search(p, text, re.I)],
                   "state": m.get("state"),
                   "characters": [{k: ch.get(k) for k in ("name", "auto_created", "appearance", "story_role",
                                                          "personality", "portrait_id")} for ch in chars],
                   "context_used": m["report"]["used"], "recent_messages": m["report"]["recent_messages"]}
            report["turns"].append(row)
            save()
            print(f"turn {i} {action}: {r['seconds']}s + memory {m['_wait']}s :: {text[:160]!r}", flush=True)
            if i == 2:
                ferry_turn_ai = c.get(f"/api/adventures/{adv}/story").json()["path"][-1]["id"]
        # the final prompt the narrator gets next (what it currently remembers)
        final_prompt = wait_memory(c, adv)["prompt"]
        report["final_prompt_reference"] = final_prompt[-1]["content"][:6000]
        report["final_system_has_card_notes"] = "Card notes for portraying Seren Vale" in final_prompt[0]["content"]
        save()

        if not a.skip_images:
            jobs = wait_images(c, adv)
            report["auto_portraits"] = [j for j in jobs if j["kind"] == "portrait"]
            seren = next(ch for ch in c.get(f"/api/adventures/{adv}/characters").json() if ch["id"] == seren_id)
            if not seren.get("portrait_id"):
                c.post(f"/api/adventures/{adv}/images", json={"kind": "portrait", "character_id": seren_id})
                wait_images(c, adv)
            # A scene where Seren and the ferryman are both named.
            sse_turn(c, adv, "story", "Seren Vale steps into the boat beside the ferryman, and the three of you "
                                      "drift into the fog together.")
            wait_memory(c, adv)
            scene = c.post(f"/api/adventures/{adv}/images", json={"kind": "scene"}).json()
            jobs = wait_images(c, adv)
            report["images"] = jobs
            folder = out.parent / "live_v6_images"
            folder.mkdir(exist_ok=True)
            for j in jobs:
                if j["status"] == "done":
                    (folder / f"{j['kind']}-{j['id'][:8]}.png").write_bytes(c.get(f"/api/images/{j['id']}/file").content)
            report["scene_job"] = next(j for j in jobs if j["id"] == scene["id"])
            report["characters_final"] = c.get(f"/api/adventures/{adv}/characters").json()
            save()

        # Branch isolation: go back to the ferryman-promise turn's parent and take another path.
        story = c.get(f"/api/adventures/{adv}/story").json()["path"]
        ids = [n["id"] for n in story]
        idx = ids.index(ferry_turn_ai) if ferry_turn_ai in ids else 6
        undo_count = sum(1 for n in story[idx + 1:] if n["role"] == "user") + 1
        for _ in range(undo_count):
            c.post(f"/api/adventures/{adv}/undo")
        r = sse_turn(c, adv, *BRANCH_ALT)
        m = wait_memory(c, adv)
        report["branch_b"] = {"undo_turns": undo_count, "narration": last_ai(c, adv), "state": m.get("state"),
                              "prompt_reference": m["prompt"][-1]["content"][:4000]}
        report["finished"] = time.strftime("%H:%M:%S")
        save()
        print("done", flush=True)


if __name__ == "__main__":
    main()
