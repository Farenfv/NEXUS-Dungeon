"""Deterministic stand-in model for automated browser tests
(enabled with NEXUS_FAKE_MODEL=1). Never used in normal runs."""

import asyncio
import json
import os

from .base import ModelAdapter

_LINES = [
    "The lantern gutters as you move. Somewhere below, water drips onto stone.",
    "A cold draft carries the smell of salt and old rope. The corridor bends left.",
    "Something glints between the floorboards: a small brass key, green with age.",
    "Footsteps echo above you, then stop. Whoever it is, they are listening too.",
]


class FakeAdapter(ModelAdapter):
    name = "fake"

    def __init__(self):
        self.counter = 0
        # Slow enough that a test can press Stop mid-reply.
        self.delay = float(os.environ.get("NEXUS_FAKE_DELAY", "0.03"))

    async def is_available(self) -> bool:
        return True

    async def list_models(self) -> list[str]:
        return ["fake-model"]

    async def chat_stream(self, messages, model, temperature=0.9, top_p=0.95, max_tokens=512, num_ctx=None):
        self.counter += 1
        text = f"[Reply {self.counter}] " + " ".join(_LINES[(self.counter + i) % len(_LINES)] for i in range(3))
        for word in text.split(" "):
            await asyncio.sleep(self.delay)
            yield word + " "

    async def complete(self, messages, model, temperature=0.3, max_tokens=512, num_ctx=None, json_mode=False):
        if json_mode:
            return json.dumps({"location": "The Sunken Lantern", "inventory": ["lantern"], "npcs": [], "facts": []})
        return "Summary: the player explored the flooded tavern."
