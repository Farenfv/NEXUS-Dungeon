"""Call the backfill prompt once against Ollama to see the raw output (debug)."""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("NEXUS_DB_PATH", os.path.join(os.environ.get("TEMP", "."), "probe-unused.db"))
from app.memory import BACKFILL_PROMPT  # noqa: E402

b = json.load(open(sys.argv[1], encoding="utf-8"))
text = "\n\n".join(m["content"] for m in b["messages"][:6])[:40000]
prompt = BACKFILL_PROMPT.format(part=1, parts=17, prev=json.dumps({"promises": [], "threads": []}), text=text)
body = {"model": "hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS", "messages": [{"role": "user", "content": prompt}],
        "stream": False, "think": False, "format": "json", "keep_alive": -1,
        "options": {"num_ctx": int(sys.argv[2]), "num_predict": int(sys.argv[3]), "temperature": 0.1}}
req = urllib.request.Request("http://127.0.0.1:11434/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
r = json.loads(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=900).read())
out = r["message"]["content"]
print("eval", r.get("eval_count"), "done", r.get("done_reason"), "len", len(out))
print(out[:3000])
