"""Opt-in bounded QuickJS WASM mechanics. Guest code never receives host bindings."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

from sqlalchemy import JSON, Boolean, ForeignKey, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

WORLD_ECONOMY_CARRY = "world_economy_v1"


class MechanicsScript(Base):
    __tablename__ = "mechanics_scripts"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"), index=True)
    # Key survives a fork, but script configuration is independently editable.
    key: Mapped[str] = mapped_column(String, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String)
    phase: Mapped[str] = mapped_column(String)
    source: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class MechanicsCarry(Base):
    """Immutable branch snapshots for local mechanics events and fork carries."""
    __tablename__ = "mechanics_carries"
    message_id: Mapped[str] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    adventure_id: Mapped[str] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"), index=True)
    data: Mapped[dict] = mapped_column(JSON)


def script_public(script):
    return {name: getattr(script, name) for name in ("id", "key", "name", "phase", "source", "enabled")}


async def scripts_for(session, adventure_id):
    return list((await session.execute(select(MechanicsScript).where(
        MechanicsScript.adventure_id == adventure_id).order_by(MechanicsScript.id))).scalars())


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _branch_snapshots(session, adventure_id, head_id, *, tree=None):
    """Resolve only valid snapshots on this exact ancestry, never latest globally.

    Turn.result and its AI message are already committed in one turns.finalize
    transaction, so no second state write or replay-sensitive callback is needed.
    """
    from .models import Turn
    from .story import load_tree
    from .turns import anchor
    if tree is None:
        tree = await load_tree(session, adventure_id)
    path = tree.path_to(head_id)
    rows = (await session.execute(select(Turn).where(
        Turn.adventure_id == adventure_id, Turn.status == "completed"))).scalars()
    snapshots = {row.message_id: row.data for row in (await session.execute(select(MechanicsCarry).where(
        MechanicsCarry.adventure_id == adventure_id))).scalars()}
    snapshots.update({row.message_id: (row.result or {}).get("mechanics") for row in rows})
    valid = []
    for msg in path:
        data = snapshots.get(msg.id)
        if data and WORLD_ECONOMY_CARRY in data and msg.role == "user" and msg.action_type == "continue":
            # The player configured these numbers directly, not from passage
            # prose. A prose/canon edit does not rewrite the simulation ledger.
            valid.append((msg.id, data))
            continue
        if not data or data.get("canon_hash") != text_hash(msg.content):
            continue
        # Recall pins affect a dispatch lease, not committed script provenance.
        if any(item != anchor(tree.by_id[item["id"]], include_remember=False) if item["id"] in tree.by_id else True
               for item in data.get("anchors", [])):
            continue
        valid.append((msg.id, data))
    return valid


async def branch_view(session, adventure_id, head_id):
    valid = [(mid, data) for mid, data in await _branch_snapshots(session, adventure_id, head_id)
             if "state" in data]
    return {"state": valid[-1][1]["state"] if valid else {},
            "rolls": [roll for _, data in valid for roll in data.get("rolls", [])][-200:],
            "notifications": [note for _, data in valid for note in data.get("notifications", [])][-200:],
            "snapshot_message_id": valid[-1][0] if valid else None}


async def rpg_branch(session, adventure, tree):
    """Read the fallback resource, never interpreting prose as a state update."""
    valid = await _branch_snapshots(session, adventure.id, adventure.head_id, tree=tree)
    has_scripted = any("state" in data for _, data in valid)
    for _, data in reversed(valid):
        resource = data.get("rpg_resource")
        if resource is not None:
            source = resource["source"]
            if source["kind"] == "passage" or source["quote"] in (getattr(adventure, source["field"]) or ""):
                return resource, has_scripted
    return None, has_scripted


def save_rpg_resource(session, adventure_id, path, message, resource):
    from .turns import anchor
    session.add(MechanicsCarry(adventure_id=adventure_id, message_id=message.id, data={
        "rpg_resource": resource,
        "anchors": [anchor(node, include_remember=False) for node in path],
        "canon_hash": text_hash(message.content),
    }))


async def copy_adventure(session, source_id, target_id, message_map):
    """Parent fork integration: call before its existing transaction commits.

    Carries every valid mapped snapshot, not just the head, so undo within the
    fork also restores its own previous state. No JavaScript runs while copying.
    """
    from .models import Adventure
    from .story import load_tree
    from .turns import anchor
    source = await session.get(Adventure, source_id)
    target_tree = await load_tree(session, target_id)
    for script in await scripts_for(session, source_id):
        session.add(MechanicsScript(adventure_id=target_id, key=script.key, name=script.name,
                                    phase=script.phase, source=script.source, enabled=script.enabled))
    for source_message, data in await _branch_snapshots(session, source_id, source.head_id):
        target_message = message_map.get(source_message)
        if not target_message:
            continue
        cloned = json.loads(_json(data))
        if WORLD_ECONOMY_CARRY not in cloned:
            cloned["anchors"] = [anchor(msg, include_remember=False) for msg in target_tree.path_to(target_message)[:-1]]
        if resource := cloned.get("rpg_resource"):
            for field in ("initialized_message_id", "updated_message_id"):
                resource[field] = message_map[resource[field]]
            if resource["source"]["kind"] == "passage":
                resource["source"]["message_id"] = message_map[resource["source"]["message_id"]]
        session.add(MechanicsCarry(adventure_id=target_id, message_id=target_message, data=cloned))


class TurnMechanics:
    """Staged state only; publish this object in Turn.result on success."""
    def __init__(self, turn, scripts, view, anchors):
        self.turn = turn
        self.scripts = scripts
        self.state = json.loads(_json(view["state"]))
        self.anchors = anchors
        self.rolls = []
        self.notifications = []
        self.executed = []
        self.visible = None

    @property
    def buffers_output(self):
        return any(script.phase == "output" for script in self.scripts)

    async def run(self, phase, text):
        for script in self.scripts:
            if script.phase != phase:
                continue
            result = await execute(script.source, phase=phase, text=text,
                                   state=self.state.get(script.key, {}), seed=f"{self.turn.id}:{phase}:{script.key}",
                                   info={"turnId": self.turn.id, "actionCount": self.turn.parent_seq + 1,
                                         "maxChars": MAX_TEXT})
            self.state[script.key] = result["state"]
            if len(_json(self.state)) > MAX_STATE:
                raise MechanicsError("Combined script state exceeds 64KiB")
            self.rolls.extend({**roll, "script_key": script.key, "phase": phase} for roll in result["rolls"])
            self.notifications.extend({"text": note, "script_key": script.key, "phase": phase} for note in result["notifications"])
            self.executed.append({"id": script.id, "key": script.key, "phase": phase,
                                  "source_sha256": text_hash(script.source)})
            text = result["text"]
        return text

    async def prompt(self, messages):
        """Input operates on a transient action copy; context can edit every
        role-bound message but must retain our boundary markers and role order.
        These markers never reach the model or stored prose.
        """
        from . import memory
        from .db import SessionLocal
        from .models import Adventure, Character, Message, WorldEntry
        from .story import load_tree
        if any(script.phase == "input" for script in self.scripts):
            async with SessionLocal() as session:
                tree = await load_tree(session, self.turn.adventure_id)
                path = tree.path_to(self.turn.parent_id)
                user = path[-1] if path and path[-1].role == "user" else None
                self.raw_input_text = user.content if user else ""
            transformed = await self.run("input", self.raw_input_text)
            if transformed != self.raw_input_text:
                async with SessionLocal() as session:
                    adv = await session.get(Adventure, self.turn.adventure_id)
                    if adv is None:
                        raise MechanicsError("Adventure deleted while running input hook")
                    if user:
                        transient = Message(**{field: getattr(user, field) for field in
                                              ("id", "adventure_id", "parent_id", "role", "action_type", "seq", "created_at")},
                                            content=transformed)
                        path = path[:-1] + [transient]
                    else:
                        path = path + [Message(id=str(uuid.uuid4()), adventure_id=adv.id,
                                               role="user", action_type="story", content=transformed,
                                               parent_id=self.turn.parent_id, seq=self.turn.parent_seq + 1)]
                    chars = list((await session.execute(select(Character).where(Character.adventure_id == adv.id))).scalars())
                    world = list((await session.execute(select(WorldEntry).where(WorldEntry.adventure_id == adv.id))).scalars())
                    messages = (await memory.build_context(session, adv, path, chars, world)).messages
        if any(script.phase == "context" for script in self.scripts):
            markers = [f"\\n[NEXUS:{self.turn.id}:{index}:{item['role']}]\\n" for index, item in enumerate(messages)]
            original = ''.join(marker + item['content'] for marker, item in zip(markers, messages))
            transformed = await self.run("context", original)
            # No silent flattening of system/user roles or automatic recovery edits.
            if any(transformed.count(marker) != 1 for marker in markers):
                raise MechanicsError("Context modifier must retain NEXUS message boundary markers")
            positions = [transformed.index(marker) for marker in markers]
            if positions != sorted(positions):
                raise MechanicsError("Context modifier must retain message role order")
            updated = []
            for index, item in enumerate(messages):
                start = positions[index] + len(markers[index])
                end = positions[index + 1] if index + 1 < len(markers) else len(transformed)
                content = transformed[start:end]
                if index == 0:
                    content = transformed[:positions[0]] + content
                updated.append({**item, "content": content})
            messages = updated
        return messages

    def result(self, visible):
        return {"state": self.state, "rolls": self.rolls, "notifications": self.notifications,
                "executed": self.executed, "anchors": self.anchors, "canon_hash": text_hash(visible)}


async def prepare_turn(turn_id):
    from .db import SessionLocal
    from .models import Turn
    from .story import load_tree
    from .turns import anchor
    if not turn_id:
        return None
    async with SessionLocal() as session:
        turn = await session.get(Turn, turn_id)
        if turn is None or turn.status != "active":
            return None
        scripts = [script for script in await scripts_for(session, turn.adventure_id) if script.enabled]
        if not scripts:
            return None
        view = await branch_view(session, turn.adventure_id, turn.parent_id)
        tree = await load_tree(session, turn.adventure_id)
        return TurnMechanics(turn, scripts, view, [anchor(m, include_remember=False) for m in tree.path_to(turn.parent_id)])

RUNTIME_DIR = Path(__file__).resolve().parent.parent / "scripts" / "script-runtime"
MAX_SOURCE = 32768
MAX_TEXT = 131072
MAX_STATE = 65536
MAX_WIRE = 524288


class MechanicsError(ValueError):
    """Recoverable script failure; callers retain the original input/output."""


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError, RecursionError) as exc:
        raise MechanicsError("Mechanics data must be bounded JSON") from exc


async def execute(source: str, *, phase: str, text: str, state: dict, seed: str, info: dict | None = None) -> dict:
    """Run one synchronous modifier in a fresh WASM context and subprocess.

    CPU: 100ms QuickJS interrupt / 2s process deadline. Guest heap:16MiB;
    stack:256KiB. Source:32KiB, text:128KiB, state:64KiB, result:256KiB.
    The child is killed and reaped on timeout or coroutine cancellation.
    """
    if phase not in {"input", "context", "output"}:
        raise MechanicsError("Unsupported hook phase")
    if len(source.encode("utf-8")) > MAX_SOURCE or len(text.encode("utf-8")) > MAX_TEXT:
        raise MechanicsError("Script source or text limit exceeded")
    if not isinstance(state, dict) or len(_json(state)) > MAX_STATE:
        raise MechanicsError("State limit exceeded (64KiB JSON object)")
    node = shutil.which("node")
    if not node or not (RUNTIME_DIR / "node_modules" / "quickjs-emscripten").is_dir():
        raise MechanicsError("Mechanics runtime unavailable: install Node and run npm ci --ignore-scripts in backend/scripts/script-runtime")
    request = _json({"source": source, "text": text, "state": state,
                     "info": {**(info or {}), "phase": phase},
                     "seed": int.from_bytes(hashlib.sha256(seed.encode()).digest()[:4], "big")}).encode()
    if len(request) > MAX_WIRE:
        raise MechanicsError("Runtime input limit exceeded")
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "TMPDIR"}}
    process = await asyncio.create_subprocess_exec(
        node, "--max-old-space-size=96", "--stack-size=512", "--permission",
        f"--allow-fs-read={RUNTIME_DIR}", str(RUNTIME_DIR / "worker.mjs"),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=str(RUNTIME_DIR), env=env, limit=MAX_WIRE,
    )
    try:
        async with asyncio.timeout(2):
            output, stderr = await process.communicate(request)
        if len(output) > MAX_WIRE or len(stderr) > 8192:
            raise MechanicsError("Runtime wire limit exceeded")
        if process.returncode:
            raise MechanicsError("Mechanics worker failed: " + stderr.decode(errors="replace")[:512])
        response = json.loads(output)
        if not response.get("ok"):
            raise MechanicsError("Mechanics " + phase + " hook: " + response.get("error", "unknown error"))
        result = response["result"]
        if (not isinstance(result, dict) or not isinstance(result.get("text"), str)
                or not isinstance(result.get("state"), dict)
                or len(_json(result["state"])) > MAX_STATE
                or len(result["text"].encode()) > MAX_TEXT
                or not isinstance(result.get("rolls"), list) or len(result["rolls"]) > 64
                or not isinstance(result.get("notifications"), list) or len(result["notifications"]) > 64):
            raise MechanicsError("Invalid or oversized modifier result")
        return result
    except TimeoutError as exc:
        raise MechanicsError("Mechanics process timeout (2s)") from exc
    except (json.JSONDecodeError, KeyError, RecursionError) as exc:
        raise MechanicsError("Invalid mechanics worker response") from exc
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()
