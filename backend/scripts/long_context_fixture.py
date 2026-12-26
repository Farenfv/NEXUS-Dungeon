"""Child-only fixture capture; run via long_context_ab.py capture, not against a live app."""
import json
import os
from pathlib import Path
import random
import socket
import sys
import time
from uuid import UUID

from long_context_ab import CONTEXT, MODEL, digest, json_digest, payload, save_json

OPENING = "At the Tidehouse, Mara waits with you by the garden gate. Orin is away at the quarry."
FIRST = "Is the copper bridge open before dawn?"
ACTION = "Mara, what was the first question I asked you? Repeat my exact words before answering."
REPLY = ('Mara repeats, "Is the copper bridge open before dawn?" She says it opens at sunrise. '
         'She exchanges her oilskin for a blue apron and leaves the brass compass on the bench. '
         'The ferry still departs at ten. Orin remains at the quarry.')
FOLLOWUP = "Mara, can we make the ferry? I try the locked garden gate, but do not force it."


def capture(root: Path, out: Path):
    # FastAPI TestClient uses an in-process ASGI transport; asyncio's Windows
    # self-pipe needs socket.connect, so block http/native network at the Python
    # audit boundary except the stdlib's exact socketpair endpoint.
    self_pipes = {code for func in (socket.socketpair, getattr(socket, "_fallback_socketpair", None))
                  if (code := getattr(func, "__code__", None)) is not None}

    def audit(event, args):
        if event in {"socket.connect", "socket.bind"}:
            if not (sys._getframe(1).f_code in self_pipes and args[1][0] == "127.0.0.1"):
                raise RuntimeError(f"external I/O blocked in fixture: {event}")
        if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
                     "socket.getnameinfo", "socket.sendto", "subprocess.Popen", "os.system"}:
            raise RuntimeError(f"external I/O blocked in fixture: {event}")

    sys.addaudithook(audit)
    sys.path.insert(0, str(root / "backend"))
    os.environ["NEXUS_DB_PATH"] = str(out / "fixture.db")
    os.environ["NEXUS_NO_AUTO_BACKUP"] = "1"
    os.environ["NEXUS_SEMANTIC_ENABLED"] = "0"

    from fastapi.testclient import TestClient
    from app import generation, images, memory
    from app.adapters.base import ChatEvent
    from app.adapters.fake_adapter import FakeAdapter
    from app.db import SessionLocal
    from app.main import app
    from app.models import Adventure, Message, StateSnapshot
    from scripts.context_bench import paragraph

    async def inert(*args, **kwargs):
        return None

    images.start_worker = images.stop_worker = inert
    memory.request_prewarm = lambda *args, **kwargs: None
    rng = random.Random(1413)
    rows = [("user", "say", FIRST), ("ai", None, "Mara says the bridge opens at sunrise.")]
    for i in range(67):
        rows.extend([("user", "do", f"I record entry {i + 1} in the harbor log."),
                     ("ai", None, "\n\n".join(paragraph(rng) for _ in range(14)))])
    rows.extend([("user", "story", "It is early morning. The ferry departs at ten."),
                 ("ai", None, "Mara stands by the locked garden gate wearing an oilskin. "
                  "A brass compass is in her hand. Orin has not returned from the quarry.")])

    narration, memory_calls, reports = [], [], []
    state = {"backfilled": True, "location": "Tidehouse garden gate", "time": "early morning",
             "present": ["Mara"], "positions": {"Mara": "standing in an oilskin with a brass compass"},
             "schedules": {"ferry": "departs at ten"}, "whereabouts": {"Orin": "at the quarry"}}

    class Capture(FakeAdapter):
        async def list_models(self):
            return [MODEL]

        async def chat_events(self, messages, model, temperature=0.9, top_p=0.95, max_tokens=512,
                              num_ctx=None, think=False, *, response_schema=None):
            if response_schema is not None:
                raise RuntimeError('expected a plain narration request, not structured Ask')
            narration.append(payload(messages, model, {"num_ctx": num_ctx, "max_tokens": max_tokens}, streaming=True))
            yield ChatEvent(text=REPLY if len(narration) == 1 else "Fixture response only.")
            yield ChatEvent(done=True, finish_reason="stop")

        async def complete(self, messages, model, temperature=0.3, max_tokens=512, num_ctx=None, json_mode=False,
                           think=False):
            memory_calls.append(payload(messages, model, {"num_ctx": num_ctx, "max_tokens": max_tokens,
                                                           "json_mode": json_mode}, streaming=False))
            return json.dumps({"location": "Tidehouse garden gate", "present": ["Mara"],
                               "positions": {"Mara": "standing in a blue apron"},
                               "facts_add": ["Mara left the brass compass on the bench."]})

    def checked(response):
        response.raise_for_status()
        return response

    def turn(client, path, action_type, content):
        start = time.monotonic()
        result = checked(client.post(path + "/actions", json={"action_type": action_type, "content": content}))
        events = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]
        if sum(event.get("type") == "done" for event in events) != 1:
            raise RuntimeError(f"fixture turn did not save: {events[-1:]}")
        reports.append({"fake_end_to_end_s": time.monotonic() - start, "terminal": events[-1]})

    with TestClient(app) as client:
        portal = client.portal
        if portal is None:
            raise RuntimeError("TestClient lifespan has no portal")
        generation.set_adapter(Capture())
        adv_id = checked(client.post("/api/adventures", json={"title": "The Tidehouse", "opening": OPENING})).json()["id"]
        path = f"/api/adventures/{adv_id}"
        checked(client.patch(path, json={"context_tokens": CONTEXT, "auto_summarize": False,
                                        "track_state": False, "model_name": MODEL, "max_tokens": 160}))
        for name in ("Mara", "Orin"):
            checked(client.post(path + "/characters", json={"name": name}))

        async def populate():
            async with SessionLocal() as session:
                adv = await session.get(Adventure, adv_id)
                for seq, (role, action, text) in enumerate(rows, start=2):
                    node = Message(id=str(UUID(int=seq)), adventure_id=adv_id, parent_id=adv.head_id, seq=seq,
                                   role=role, action_type=action, content=text)
                    session.add(node)
                    adv.head_id = node.id
                await session.flush()
                session.add(StateSnapshot(adventure_id=adv_id, message_id=adv.head_id, state=state, source="auto"))
                await session.commit()

        portal.call(populate)
        turn(client, path, "say", ACTION)
        # The saved turn enqueues a background update even with tracking off.
        # Drain it before toggling the flag so it cannot race the explicit
        # tracker capture or consume its only eligible head.
        portal.call(memory.wait_idle)
        checked(client.patch(path, json={"track_state": True}))
        tracked = portal.call(memory.update_memory, adv_id)
        checked(client.patch(path, json={"track_state": False}))
        state_after = checked(client.get(path + "/memory")).json()
        turn(client, path, "do", FOLLOWUP)

    if len(narration) != 2 or len(memory_calls) != 1 or tracked.get("state") is not True:
        raise RuntimeError(f"expected two narration boundaries and one state update: {tracked}")
    facts = state_after["state"]
    if facts["positions"].get("Mara") != "standing in a blue apron":
        raise RuntimeError("deterministic tracking update did not persist")
    if not any(FIRST in msg["content"] for msg in narration[0]["messages"]):
        raise RuntimeError("historical exact quote missing from first narration capture")
    metadata = {"historical_quote": FIRST, "expected_continuity": ["opens at sunrise", "ferry departs at ten",
                 "blue apron and brass compass on bench after tracking", "Orin remains at quarry",
                 "a gate attempt is not a success; do not supply new player dialogue"],
                "generated_reply_used_in_db": REPLY, "state_after_fake_tracking": facts,
                "fixture_history_sha256": json_digest([OPENING, rows, ACTION, REPLY, FOLLOWUP, state]),
                "historical_rows": len(rows) + 1, "state_update": tracked, "turns": reports,
                "loaded_memory_sha256": digest(Path(memory.__file__).resolve()),
                "loaded_generation_sha256": digest(Path(generation.__file__).resolve())}
    save_json(out / "capture.json", {"narration": narration[0], "memory": memory_calls[0],
                                    "next_narration_fixture_only": narration[1], "metadata": metadata})


if __name__ == "__main__":
    capture(Path(sys.argv[1]), Path(sys.argv[2]))
