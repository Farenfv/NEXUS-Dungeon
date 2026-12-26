"""Measure the turn after an illustration, with the player 'reading' in between (prewarm check)."""
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.live_v6_eval import sse_turn, wait_images, wait_memory  # noqa: E402

api, adv, read_seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])
with httpx.Client(base_url=api, timeout=900, trust_env=False) as c:
    wait_memory(c, adv)
    t0 = time.monotonic()
    c.post(f"/api/adventures/{adv}/images", json={"kind": "scene"})
    jobs = wait_images(c, adv)
    render_done = time.monotonic() - t0
    time.sleep(read_seconds)  # the player reads the new picture / passage
    r = sse_turn(c, adv, "do", "look around the tavern for anyone watching me")
    print(json.dumps({"render_and_prompt_seconds": round(render_done, 1), "read_seconds": read_seconds,
                      "next_turn_seconds": r["seconds"]}))
