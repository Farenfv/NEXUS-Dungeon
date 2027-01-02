import asyncio
import os
import json
from collections.abc import AsyncGenerator
from contextlib import aclosing

import httpx

from .base import ChatEvent, CompletionResult, ModelAdapter


def render_gemma4_continuation(messages: list[dict]) -> str:
    """Exact Gemma4 turn format with the trailing assistant message left OPEN.

    Ollama attaches its built-in gemma4 renderer to locally created Gemma4
    models; that renderer closes every assistant turn, so a chat "prefill"
    becomes a brand-new reply (glued words, restarted sentences). Raw mode with
    this rendering continues the same sentence (verified on Orion 26B A4B).
    """
    parts = ["<bos>"]
    for m in messages[:-1]:
        role = "model" if m["role"] == "assistant" else m["role"]
        parts.append(f"<|turn>{role}\n{m['content']}<turn|>\n")
    # Non-thinking generation prefix: an empty thought channel.
    parts.append("<|turn>model\n<|channel>thought\n<channel|>" + messages[-1]["content"])
    return "".join(parts)


# Hidden reasoning gets its own allowance, so the visible narration budget is unchanged.
THINK_BUDGET = 2048
NUM_BATCH = 2048


class OllamaAdapter(ModelAdapter):
    name = "ollama"
    supports_think = True
    supports_response_schema = True

    def __init__(self, base_url: str = "http://127.0.0.1:11434"):
        self.base_url = base_url.rstrip("/")
        self._think_supported: dict[str, bool] = {}
        self._used_models: set[str] = set()
        self._renderers: dict[str, str | None] = {}

    async def _renderer(self, client: httpx.AsyncClient, model: str) -> str | None:
        if model not in self._renderers:
            try:
                r = await client.post(f"{self.base_url}/api/show", json={"model": model})
                data = r.json() if r.status_code == 200 else {}
                value = data.get("renderer") if isinstance(data, dict) else None
                self._renderers[model] = value if isinstance(value, str) and value else None
            except (httpx.HTTPError, ValueError):
                return None  # unknown: do not cache, fall back to chat prefill
        return self._renderers[model]

    async def is_available(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
                r = await client.get(f"{self.base_url}/api/tags")
                return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def list_models(self) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                r = await client.get(f"{self.base_url}/api/tags")
                r.raise_for_status()
                data = r.json()
                return [m["name"] for m in data.get("models", []) if isinstance(m, dict) and isinstance(m.get("name"), str) and not m.get("remote_host") and not m.get("remote_model")]
        except httpx.HTTPError:
            return []

    async def loaded_narrators(self) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
                response = await client.get(f"{self.base_url}/api/ps")
                response.raise_for_status()
                rows = response.json().get("models") or []
                return [m.get("name") or m.get("model") for m in rows
                        if isinstance(m, dict) and not m.get("remote_host") and not m.get("remote_model")]
        except (httpx.HTTPError, ValueError, AttributeError, TypeError):
            return []

    async def unload_owned(self) -> list[str]:
        """Image scheduling must not evict unrelated provider clients.

        Ownership here means used by this adapter process; providers do not
        expose cross-client leases for two apps sharing the exact same model.
        """
        def canonical(name):
            return name if ":" in name.rsplit("/", 1)[-1] else name + ":latest"
        owned = {canonical(x) for x in self._used_models}
        if not owned:
            return []
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            async def loaded():
                response = await client.get(f"{self.base_url}/api/ps")
                response.raise_for_status()
                return [m["name"] for m in response.json().get("models", [])]
            targets = [name for name in await loaded() if canonical(name) in owned]
            for name in targets:
                response = await client.post(f"{self.base_url}/api/generate", json={"model": name, "keep_alive": 0})
                response.raise_for_status()
            for _ in range(40):
                if not set(targets).intersection(await loaded()):
                    return targets
                await asyncio.sleep(.5)
            raise RuntimeError("Ollama did not release NEXUS models; image batch not started")

    async def unload_all(self) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
                loaded = [m["name"] for m in (await client.get(f"{self.base_url}/api/ps")).json().get("models", [])]
                for name in loaded:
                    await client.post(f"{self.base_url}/api/generate", json={"model": name, "keep_alive": 0})
                # wait until Ollama reports nothing loaded (VRAM actually released)
                for _ in range(40):
                    if not (await client.get(f"{self.base_url}/api/ps")).json().get("models"):
                        break
                    await asyncio.sleep(0.5)
                return loaded
        except httpx.HTTPError:
            return []

    def _payload(self, messages, model, temperature, top_p, max_tokens, num_ctx, stream, json_mode=False,
                 think=False) -> dict:
        self._used_models.add(model)
        think = bool(think) and self._think_supported.get(model, True)
        options = {"temperature": temperature, "top_p": top_p,
                   "num_predict": max_tokens + THINK_BUDGET if think else max_tokens}
        if num_ctx:
            options["num_ctx"] = num_ctx
        # Measured on MeroMero 26B-A4B, RTX 5080, 75K-token story: prompt processing
        # 31.9 s -> 20.3 s vs Ollama's default 512, decode 47 -> 43 tok/s. Every
        # request uses the same value: a different num_batch reloads the model.
        options["num_batch"] = NUM_BATCH
        # Measured on 16 GB RTX 5080 with the RPBizkit v2 Q4 vision projector.
        # Auto placement leaves too little headroom for long prompt checkpoints.
        if (os.environ.get("NEXUS_RP_5080") == "1" and
                model.casefold() == "hf.co/ricardoestep/rpbizkit-gemma4-v2-26b-a4b-gguf:q4_k_m"):
            # A larger prefill batch speeds up the first read on this card.
            # Keep the extra headroom for longer windows and checkpoints.
            options.update(num_batch=1024 if (num_ctx or 0) <= 131072 else 512,
                           num_gpu=18 if (num_ctx or 0) <= 131072 else 15)
        payload = {"model": model, "messages": messages, "stream": stream, "options": options}
        if self._think_supported.get(model, True):
            # Reasoning is returned in a separate field and never reaches the story.
            payload["think"] = think
        if json_mode:
            payload["format"] = "json"
        return payload

    async def _post(self, client: httpx.AsyncClient, payload: dict):
        """Open a streaming POST, retrying once without `think` for models
        that reject it."""
        req = client.build_request("POST", f"{self.base_url}/api/chat", json=payload)
        resp = await client.send(req, stream=True)
        if resp.status_code >= 400:
            body = (await resp.aread()).decode(errors="replace")
            await resp.aclose()
            if "think" in payload and "think" in body:
                self._think_supported[payload["model"]] = False
                payload = {k: v for k, v in payload.items() if k != "think"}
                options = payload["options"]
                if options.get("num_predict", 0) > THINK_BUDGET:
                    payload["options"] = dict(options, num_predict=options["num_predict"] - THINK_BUDGET)
                return await self._post(client, payload)
            raise RuntimeError(f"Ollama error {resp.status_code}: {body[:300]}")
        return resp

    async def chat_stream(
        self,
        messages: list[dict],
        model: str,
        temperature: float = 0.9,
        top_p: float = 0.95,
        max_tokens: int = 512,
        num_ctx: int | None = None,
    ) -> AsyncGenerator[str, None]:
        async with aclosing(self.chat_events(messages, model, temperature, top_p, max_tokens, num_ctx)) as stream:
            async for event in stream:
                if event.text:
                    yield event.text

    async def chat_events(
        self, messages: list[dict], model: str, temperature: float = 0.9,
        top_p: float = 0.95, max_tokens: int = 512, num_ctx: int | None = None, think: bool = False,
        *, response_schema: dict | None = None,
    ) -> AsyncGenerator[ChatEvent, None]:
        if messages and messages[-1].get("role") == "assistant":
            think = False  # prefilled continuation: always the visible channel
        payload = self._payload(messages, model, temperature, top_p, max_tokens, num_ctx, stream=True, think=think)
        if response_schema is not None:
            payload["format"] = response_schema
        thinking = payload.get("think") is True
        visible = 0
        reasoning_seen = False
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None), trust_env=False) as client:
            try:  # residency is reported by Ollama itself; no guessing
                ps = (await client.get(f"{self.base_url}/api/ps", timeout=3.0)).json().get("models") or []
                resident = any(m.get("name") == model or m.get("model") == model for m in ps)
            except (httpx.HTTPError, ValueError):
                resident = None
            if resident is not None:
                yield ChatEvent(phase="processing" if resident else "loading")
            raw = False
            if response_schema is None and messages and messages[-1].get("role") == "assistant":
                renderer = await self._renderer(client, model)
                raw = bool(renderer and renderer.startswith("gemma4"))
            if raw:
                options = dict(payload["options"], stop=["<turn|>", "<eos>", "<|turn>"])
                req = client.build_request("POST", f"{self.base_url}/api/generate", json={
                    "model": model, "prompt": render_gemma4_continuation(messages), "raw": True,
                    "stream": True, "options": options})
                resp = await client.send(req, stream=True)
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode(errors="replace")
                    await resp.aclose()
                    raise RuntimeError(f"Ollama error {resp.status_code}: {body[:300]}")
            else:
                resp = await self._post(client, payload)
            try:
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise RuntimeError(chunk["error"])
                    text = chunk.get("response", "") if raw else chunk.get("message", {}).get("content", "")
                    if not reasoning_seen and not raw and chunk.get("message", {}).get("thinking"):
                        reasoning_seen = True
                        yield ChatEvent(phase="reasoning")
                    if text:
                        yield ChatEvent(text=text)
                        visible += 1
                        if thinking and visible >= max_tokens and not chunk.get("done"):
                            # The num_predict allowance includes reasoning; enforce the
                            # visible budget here (one streamed chunk is one token).
                            yield ChatEvent(done=True, finish_reason="length", output_tokens=visible)
                            return
                    if chunk.get("done"):
                        yield ChatEvent(done=True, finish_reason=chunk.get("done_reason"),
                                        output_tokens=visible if thinking else chunk.get("eval_count"))
                        return
                # EOF without a terminal frame is not a successful completion.
                yield ChatEvent(done=True, finish_reason="stream_interrupted")
            finally:
                await resp.aclose()

    async def prewarm(self, messages: list[dict], model: str, num_ctx: int | None = None) -> bool:
        # One generated token: the server loads the model and prefills (caches) the prompt.
        await self.complete_with_diagnostics(messages, model, temperature=0.1, max_tokens=1, num_ctx=num_ctx)
        return True

    async def complete(
        self, messages: list[dict], model: str, temperature: float = 0.3,
        max_tokens: int = 512, num_ctx: int | None = None, json_mode: bool = False, think: bool = False,
    ) -> str:
        return (await self.complete_with_diagnostics(
            messages, model, temperature=temperature, max_tokens=max_tokens,
            num_ctx=num_ctx, json_mode=json_mode, think=think)).text

    async def complete_with_diagnostics(
        self,
        messages: list[dict],
        model: str,
        temperature: float = 0.3,
        max_tokens: int = 512,
        num_ctx: int | None = None,
        json_mode: bool = False,
        think: bool = False,
    ) -> CompletionResult:
        payload = self._payload(messages, model, temperature, 0.9, max_tokens, num_ctx, stream=False,
                                json_mode=json_mode, think=think)
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=300.0), trust_env=False) as client:
            resp = await self._post(client, payload)
            try:
                data = json.loads(await resp.aread())
            finally:
                await resp.aclose()
        if "error" in data:
            raise RuntimeError(data["error"])
        metrics = {}
        for key, output in (("total_duration", "provider_total_seconds"), ("load_duration", "load_seconds"),
                            ("prompt_eval_duration", "prompt_eval_seconds"), ("eval_duration", "eval_seconds")):
            value = data.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                metrics[output] = value / 1_000_000_000
        for key in ("prompt_eval_count", "eval_count"):
            value = data.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                metrics[key] = value
        if isinstance(data.get("done_reason"), str):
            metrics["finish_reason"] = data["done_reason"]
        reasoning = data.get("message", {}).get("thinking")
        if isinstance(reasoning, str) and reasoning:
            metrics["thinking_chars"] = len(reasoning)  # measured, never stored or shown as story
        return CompletionResult(data.get("message", {}).get("content", ""), metrics)
