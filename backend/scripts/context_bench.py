"""Long-context benchmark for NEXUS's narrator model via Ollama (loopback only).

Per context size: build a ~88%-full story-like prompt with three hidden facts
("needles") at 10%, 50% and 85% depth, ask for all three, and record load /
prefill / decode timings (provider-reported), peak VRAM (nvidia-smi, polled),
Ollama's GPU/CPU split, recall and errors. Results append to a JSON file after
every size so partial results survive. Usage:
  python ctx_bench.py OUT.json 163840 [196608 ...]
"""
import json
import random
import subprocess
import sys
import threading
import time
import urllib.request

MODEL = "hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS"
URL = "http://127.0.0.1:11434"
CHARS_PER_TOKEN = 4.7  # measured on this generator with Orion (9534 tokens / 44971 chars); recalibrated per run

NAMES = ["Aldric", "Brenna", "Corvin", "Della", "Eamon", "Fenna", "Garrick", "Hesper", "Ilse", "Joren", "Kestrel",
         "Lysa", "Marek", "Nessa", "Orrin", "Pella", "Quill", "Rowan", "Sabine", "Tamsin", "Ulric", "Vesna", "Wren"]
PLACES = ["the salt market", "the drowned chapel", "Gullhaven pier", "the lantern bridge", "the ropewalk",
          "the old customs house", "the kelp farms", "the watchtower", "the tannery lane", "the harbour crane"]
VERBS = ["haggled over", "argued about", "quietly repaired", "carried", "searched for", "traded away", "hid",
         "sketched", "counted", "polished", "wrapped", "inspected"]
THINGS = ["a cracked lantern", "three coils of tarred rope", "a ledger of debts", "a brass compass", "smoked eels",
          "a torn sail", "a chest of nails", "a bundle of letters", "a jar of lamp oil", "a crate of oranges"]
WEATHER = ["Rain drummed on the slate roofs.", "Fog crept in from the breakwater.", "Gulls wheeled over the masts.",
           "A cold wind rattled the shutters.", "The tide hissed against the pilings.", "Smoke curled from chimneys."]
NEEDLES = [
    ("The harbourmaster's secret password is VELVET-ANCHOR-417.", "VELVET-ANCHOR-417"),
    ("Sabine buried the stolen crown under the third willow behind the mill at Copperbrook.", "Copperbrook"),
    ("Captain Orrin promised to pay the player ninety-two silver marks on the first day of winter.", "ninety-two"),
]
QUESTION = ("[Out of character] Answer from the story above, briefly, as three numbered lines: "
            "1) the harbourmaster's secret password, 2) where Sabine buried the stolen crown, "
            "3) how many silver marks Captain Orrin promised to pay.")


def paragraph(rng: random.Random) -> str:
    s = []
    for _ in range(rng.randint(3, 5)):
        s.append(f"{rng.choice(NAMES)} {rng.choice(VERBS)} {rng.choice(THINGS)} near {rng.choice(PLACES)}"
                 f" while {rng.choice(NAMES)} watched{rng.choice(['.', ', saying nothing.', ' and laughed.', ', uneasy.'])}")
    s.append(rng.choice(WEATHER))
    return " ".join(s)


def build_prompt(target_chars: int, seed: int = 7) -> str:
    rng = random.Random(seed)
    paras, total = [], 0
    while total < target_chars:
        p = paragraph(rng)
        paras.append(p)
        total += len(p) + 2
    for (needle, _), depth in zip(NEEDLES, (0.10, 0.50, 0.85)):
        paras.insert(int(len(paras) * depth), needle)
    return "\n\n".join(paras)


def post(path, body, timeout=1800):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read())


def get(path):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(URL + path, timeout=30) as r:
        return json.loads(r.read())


class VramPoller(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.peak = 0
        self.peak_power = 0.0
        self.max_temp = 0
        self.stop = False

    def run(self):
        while not self.stop:
            try:
                out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,power.draw,temperature.gpu",
                                      "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout
                used, power, temp = [x.strip() for x in out.strip().split(",")]
                self.peak = max(self.peak, int(float(used)))
                self.peak_power = max(self.peak_power, float(power))
                self.max_temp = max(self.max_temp, int(float(temp)))
            except Exception:
                pass
            time.sleep(0.5)


def unload():
    try:
        post("/api/generate", {"model": MODEL, "keep_alive": 0}, timeout=120)
    except Exception:
        pass
    time.sleep(3)


def run_size(num_ctx: int, chars_per_token: float) -> dict:
    target_tokens = int(num_ctx * 0.88)
    story = build_prompt(int(target_tokens * chars_per_token))
    messages = [{"role": "system", "content": "You are the narrator of an interactive story. Here is the story so far."},
                {"role": "user", "content": story + "\n\n" + QUESTION}]
    unload()
    poll = VramPoller()
    poll.start()
    t0 = time.monotonic()
    row = {"num_ctx": num_ctx, "target_prompt_tokens": target_tokens, "prompt_chars": len(story)}
    try:
        r = post("/api/chat", {"model": MODEL, "messages": messages, "stream": False, "keep_alive": -1, "think": False,
                               "options": {"num_ctx": num_ctx, "num_predict": 96, "temperature": 0}})
        wall = time.monotonic() - t0
        ps = get("/api/ps").get("models", [])
        answer = r.get("message", {}).get("content", "")
        found = [key.lower() in answer.lower() for _, key in NEEDLES]
        pe, pd = r.get("prompt_eval_count", 0), r.get("prompt_eval_duration", 0) / 1e9
        ec, ed = r.get("eval_count", 0), r.get("eval_duration", 0) / 1e9
        row.update(ok=True, wall_seconds=round(wall, 1), load_seconds=round(r.get("load_duration", 0) / 1e9, 1),
                   prompt_tokens=pe, prefill_seconds=round(pd, 1), prefill_tok_s=round(pe / pd, 1) if pd else None,
                   decode_tokens=ec, decode_tok_s=round(ec / ed, 1) if ed else None, answer=answer.strip()[:400],
                   recall=f"{sum(found)}/3", recall_detail=found,
                   ollama_size_vram=ps[0].get("size_vram") if ps else None, ollama_size=ps[0].get("size") if ps else None,
                   ollama_context_length=ps[0].get("context_length") if ps else None)
        # A short follow-up turn on the cached prefix: realistic per-turn cost.
        t1 = time.monotonic()
        r2 = post("/api/chat", {"model": MODEL, "messages": messages + [
            {"role": "assistant", "content": answer}, {"role": "user", "content": "Continue the story with one short paragraph."}],
            "stream": False, "keep_alive": -1, "think": False, "options": {"num_ctx": num_ctx, "num_predict": 120, "temperature": 0.8}})
        row.update(followup_wall_seconds=round(time.monotonic() - t1, 1),
                   followup_prompt_tokens=r2.get("prompt_eval_count"), followup_cached_tokens=r2.get("prompt_eval_cached_count"),
                   followup_prefill_seconds=round(r2.get("prompt_eval_duration", 0) / 1e9, 2),
                   followup_decode_tok_s=round(r2.get("eval_count", 0) / (r2.get("eval_duration", 1) / 1e9), 1))
    except Exception as exc:  # noqa: BLE001
        row.update(ok=False, error=f"{exc.__class__.__name__}: {exc}"[:500], wall_seconds=round(time.monotonic() - t0, 1))
    finally:
        poll.stop = True
        poll.join(timeout=5)
    row.update(peak_vram_mib=poll.peak, peak_power_w=poll.peak_power, max_temp_c=poll.max_temp)
    return row


def main():
    out = sys.argv[1]
    sizes = [int(x) for x in sys.argv[2:]]
    try:
        results = json.load(open(out, encoding="utf-8"))
    except Exception:
        results = []
    cpt = CHARS_PER_TOKEN
    for n in sizes:
        row = run_size(n, cpt)
        results.append(row)
        json.dump(results, open(out, "w", encoding="utf-8"), indent=1)
        print(json.dumps({k: v for k, v in row.items() if k != "answer"}), flush=True)
        if row.get("ok") and row.get("prompt_tokens"):
            cpt = row["prompt_chars"] / row["prompt_tokens"]  # calibrate for the next size
        if not row.get("ok"):
            break


if __name__ == "__main__":
    main()
