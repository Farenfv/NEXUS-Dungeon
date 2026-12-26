"""Generate a long REAL-narration story fixture with Orion (for 120K-vs-256K play).

Chapters are written by the narrator model itself from an outline, so the long
history reads like an actual campaign. Early chapters plant details that are
never repeated later (an oath, a betrayal, a scar's origin, a ship's name); the
comparison then plays the same turns at 120K and 256K.
Writes a NEXUS adventure bundle (JSON) after every chapter.
  python -E scripts/long_fixture.py OUT.json --target-tokens 150000
"""
import argparse
import json
import random
import time
import urllib.request
import uuid

MODEL = "hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS"
URL = "http://127.0.0.1:11434"
BIBLE = """Setting: the storm coast of Varrow — the harbour city of Gullhaven, the salt marshes, the Kelder mountain pass,
the river town of Ashford, the ruined Abbey of the Tide Bell, the fishing villages of the Shoals.
The protagonist ("you") is Kit Arden, a young cartographer searching for their missing sister Lina.
Recurring characters: Brother Aldous (old monk of the Tide Bell, gentle, formal, never uses contractions);
Mira Quell (sharp-tongued smuggler with a gold tooth and a green scarf); Captain Hale (harbour watch captain,
tired, honest); Wren (orphan boy who runs errands, quick and cheeky); Oona (innkeeper of the Drowned Lantern)."""
CHECKS = [  # each planted chapter must actually contain these (regex, case-insensitive)
    [r"wolf", r"scar", r"Tobias"],
    [r"swear|swore|sworn|oath", r"Graywater", r"ledger", r"tower"],
    [r"Widow.s Hymn", r"black sail"],
    [r"Mira", r"map", r"stole|stolen|took|taken", r"guild|sold"],
]
PLANTED = [
    "Kit crosses the Kelder pass in a blizzard. A grey wolf attacks; Kit kills it with a boat-hook but is left with "
    "three long scars down the left forearm. A shepherd named Tobias stitches the wound.",
    "In the Abbey of the Tide Bell, Brother Aldous swears on the cracked Tide Bell that he will return Kit's dead "
    "father's sword, Graywater, once Kit brings him the abbess's lost ledger. Kit does NOT have the sword: Aldous "
    "keeps it hidden in the bell tower, and says so.",
    "At night on the Gullhaven quay Kit sees a ship with black sails and a figurehead of a weeping woman slip out "
    "of the harbour without lights. A dockhand whispers its name: the Widow's Hymn. Nobody will say more.",
    "Mira Quell guides Kit through the salt marshes, then betrays them: while Kit sleeps she steals Kit's only map "
    "of the drowned caves and sells it to the harbour guild. Kit wakes alone and swears never to trust her again.",
]
PLACES = ["the Gullhaven fish market", "the Drowned Lantern inn", "the salt marshes", "the river town of Ashford",
          "a Shoals fishing village", "the cliff road", "the harbour watch-house", "the old lighthouse",
          "the ropewalk", "a hill farm above Ashford", "the archive of the harbour guild", "a storm-wrecked chapel"]
EVENTS = ["helps a stranger with an ordinary problem", "maps an unfamiliar stretch of coast", "waits out a storm",
          "bargains for supplies", "follows a false rumour about Lina", "repairs equipment and talks with locals",
          "attends a small festival", "is caught in a minor dispute", "spends a quiet evening writing letters",
          "tracks an old trail that leads nowhere", "learns a local legend", "travels with a merchant caravan"]
PEOPLE = ["Captain Hale", "Wren", "Oona", "a weaver named Petra", "a ferryman named Bram", "a scholar named Ivo",
          "a fishwife named Greta", "twin farmhands Ash and Elm", "a priest named Corvin", "a cartwright named Dunstan"]


def chat(messages, num_predict, num_ctx=8192):
    body = {"model": MODEL, "messages": messages, "stream": False, "think": False, "keep_alive": -1,
            "options": {"num_ctx": num_ctx, "num_predict": num_predict, "temperature": 0.9}}
    req = urllib.request.Request(URL + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=900) as r:
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--target-tokens", type=int, default=150000)
    ap.add_argument("--max-minutes", type=float, default=32)
    ap.add_argument("--replant", action="store_true",
                    help="rewrite only the planted opening chapters of an existing fixture, verified, keep the rest")
    a = ap.parse_args()
    if a.replant:
        return replant(a.out)
    rng = random.Random(11)
    t0 = time.monotonic()
    chapters, total, prev_tail = [], 0, ""
    n = 0
    while total < a.target_tokens and time.monotonic() - t0 < a.max_minutes * 60:
        if n < len(PLANTED):
            beat = PLANTED[n]
        else:
            beat = (f"Kit is at {rng.choice(PLACES)} and {rng.choice(EVENTS)}, alongside {rng.choice(PEOPLE)}. "
                    "Lina is still missing. Do NOT mention the Widow's Hymn, Graywater, the Tide Bell oath, the wolf "
                    "scars or the stolen map — those threads stay untouched in this chapter.")
        msgs = [{"role": "system", "content": "You write chapters of a long, serialized second-person fantasy "
                 "adventure in rich, concrete prose with dialogue. Each chapter continues from the previous one.\n\n"
                 + BIBLE},
                {"role": "user", "content": (f"End of the previous chapter:\n{prev_tail}\n\n" if prev_tail else "")
                 + f"Write chapter {n + 1} (about 1100 words). What happens: {beat} Output only the chapter text."}]
        r = chat(msgs, 1500)
        text = r["message"]["content"].strip()
        tokens = r.get("eval_count", 0)
        chapters.append(text)
        total += tokens
        prev_tail = text[-1500:]
        n += 1
        print(f"chapter {n}: {tokens} tokens, total {total}, {round(time.monotonic() - t0)} s", flush=True)
        write_bundle(a.out, chapters)
    print("done", n, total, flush=True)


def replant(path):
    import re
    bundle = json.load(open(path, encoding="utf-8"))
    chapters = [m["content"] for m in bundle["messages"]]
    prev_tail = ""
    for n, beat in enumerate(PLANTED):
        for attempt in range(4):
            msgs = [{"role": "system", "content": "You write chapters of a long, serialized second-person fantasy "
                     "adventure in rich, concrete prose with dialogue. Each chapter continues from the previous one.\n\n"
                     + BIBLE},
                    {"role": "user", "content": (f"End of the previous chapter:\n{prev_tail}\n\n" if prev_tail else "")
                     + f"Write chapter {n + 1} (about 1000 words, complete, with an ending). What happens — all of it "
                       f"must happen on the page, explicitly: {beat} Output only the chapter text."}]
            text = chat(msgs, 1900)["message"]["content"].strip()
            missing = [c for c in CHECKS[n] if not re.search(c, text, re.I)]
            print(f"chapter {n + 1} attempt {attempt + 1}: missing {missing}", flush=True)
            if not missing:
                break
        else:
            raise SystemExit(f"chapter {n + 1} never contained {missing}")
        chapters[n] = text
        prev_tail = text[-1500:]
    write_bundle(path, chapters)
    print("replanted", flush=True)


def write_bundle(path, chapters):
    msgs, parent = [], None
    for i, text in enumerate(chapters):  # NEXUS stores Continue as an AI node directly after the previous one
        aid = str(uuid.uuid4())
        msgs.append({"id": aid, "parent_id": parent, "role": "ai", "action_type": "opening" if not i else "continue",
                     "content": text, "seq": len(msgs)})
        parent = aid
    bundle = {"format": "nexus-adventure", "format_version": 1, "adventure": {
        "title": "Varrow long campaign", "mode": "adventure", "description": BIBLE, "head_id": parent,
        "max_tokens": 200, "context_tokens": 122880, "track_state": True, "auto_summarize": True},
        "messages": msgs, "characters": [], "world_entries": [], "summaries": [], "state_snapshots": [], "images": []}
    json.dump(bundle, open(path, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()
