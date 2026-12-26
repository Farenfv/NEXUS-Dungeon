"""Inspect what recall would put in the prompt for a given user turn (offline, copy of a DB)."""
import asyncio
import os
import sys

os.environ["NEXUS_DB_PATH"] = sys.argv[1]
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy import select  # noqa: E402

from app import memory  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Adventure, Character, Message, WorldEntry  # noqa: E402
from app.story import StoryTree  # noqa: E402


async def main():
    needle = sys.argv[2]
    async with SessionLocal() as s:
        for adv in (await s.execute(select(Adventure))).scalars():
            msgs = (await s.execute(select(Message).where(Message.adventure_id == adv.id))).scalars().all()
            target = next((m for m in msgs if m.role == "user" and needle in m.content), None)
            if target is None:
                continue
            path = StoryTree(list(msgs)).path_to(target.id)
            chars = list((await s.execute(select(Character).where(Character.adventure_id == adv.id))).scalars())
            world = list((await s.execute(select(WorldEntry).where(WorldEntry.adventure_id == adv.id))).scalars())
            ctx = await memory.build_context(s, adv, path, chars, world)
            final = ctx.messages[-1]["content"]
            i = final.find("## Relevant earlier moments")
            print(adv.context_tokens, "recent", ctx.report.recent_messages, "/", ctx.report.total_messages)
            print(final[i:i + 3500] if i >= 0 else "NO RECALL SECTION")
            rep = ctx.report.model_dump()
            print("used", rep.get("used"), "budget", rep.get("budget"), "fits", rep.get("fits"))
            print("recall evidence", [(e.get("message_id", "")[:8], e.get("score")) for e in rep.get("recall_evidence") or []])
            print("adjustments", [a for a in (rep.get("adjustments") or []) if "recall" in str(a)][:5])
            print("warnings", [w[:300] for w in rep.get("warnings") or []])
            print("----")


asyncio.run(main())
