"""ComfyUI client for a configured local install.

This workflow expects a compatible Qwen-Image 2.1 pipeline:
UnetLoaderGGUF(qwen-image-2.1-UC-Q8_0) + CLIPLoader(qwen3vl_8b, qwen_image)
+ Qwen-Image 2.1 VAE, 25 steps, cfg 1.0, euler/simple. If ComfyUI isn't
running, it can be started from the configured portable installation
(loopback only, API nodes off, only the GGUF custom node) — NEXUS never
edits anything under the ComfyUI folder."""

import asyncio
import hashlib
import os
import random
import subprocess
import time
from pathlib import Path

import httpx

from .db import STORE_DIR
from .cards import image_mime
from .comfy_workflow import QWEN_FILES, REFERENCE_RESOLUTION as REFERENCE_RESOLUTION, workflow as workflow

DEFAULTS = {
    "comfy_url": "http://127.0.0.1:8188",
    "comfy_dir": "",
    **QWEN_FILES,
    "image_steps": 25,
}

SIZES = {"landscape": (1216, 832), "portrait": (832, 1216), "square": (1024, 1024)}

LOG_DIR = STORE_DIR / "logs"


class ComfyError(RuntimeError):
    pass


class Comfy:
    def __init__(self, cfg: dict):
        self.cfg = {**DEFAULTS, **{k: v for k, v in cfg.items() if v not in (None, "")}}
        self.url = self.cfg["comfy_url"].rstrip("/")

    async def is_up(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2.0, trust_env=False) as c:
                return (await c.get(f"{self.url}/system_stats")).status_code == 200
        except httpx.HTTPError:
            return False

    def _launch(self) -> None:
        d = Path(self.cfg["comfy_dir"])
        py, main = d / "python_embeded" / "python.exe", d / "ComfyUI" / "main.py"
        if not py.exists() or not main.exists():
            raise ComfyError(f"ComfyUI not found under {d} (expected python_embeded\\python.exe and ComfyUI\\main.py).")
        port = self.url.rsplit(":", 1)[-1].split("/")[0]
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "comfy.log").open("ab") as out:
            subprocess.Popen(
                [str(py), "-s", str(main), "--listen", "127.0.0.1", "--port", port, "--disable-auto-launch",
                 "--disable-api-nodes", "--disable-all-custom-nodes", "--whitelist-custom-nodes", "ComfyUI-GGUF",
                 "--reserve-vram", "1.5"],
                cwd=str(d), env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
            )

    async def ensure_running(self, timeout: float = 120) -> None:
        if await self.is_up():
            return
        self._launch()
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            await asyncio.sleep(1.5)
            if await self.is_up():
                return
        raise ComfyError(f"Started ComfyUI but it didn't answer on {self.url} within {timeout:.0f}s — see the ComfyUI log in the user-data logs folder.")

    async def check_models(self) -> list[str]:
        """Return the names of required model files ComfyUI can't see."""
        missing = []
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as c:
            for node, field, want in (("UnetLoaderGGUF", "unet_name", self.cfg["image_unet"]),
                                      ("CLIPLoader", "clip_name", self.cfg["image_clip"]),
                                      ("VAELoader", "vae_name", self.cfg["image_vae"])):
                r = await c.get(f"{self.url}/object_info/{node}")
                if r.status_code != 200 or node not in r.json():
                    missing.append(f"node {node}")
                    continue
                options = r.json()[node]["input"]["required"][field][0]
                if want not in options:
                    missing.append(want)
        return missing

    async def upload_reference(self, client: httpx.AsyncClient, image: bytes) -> str:
        """Upload a reference portrait to ComfyUI's temp folder (cleared on
        restart, like the PreviewImage output) and return its annotated name."""
        mime = image_mime(image) or "image/png"
        extension = {"image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}.get(mime, "png")
        name = f"nexus_ref_{hashlib.sha256(image).hexdigest()[:24]}.{extension}"
        r = await client.post(f"{self.url}/upload/image", files={"image": (name, image, mime)},
                              data={"type": "temp", "subfolder": "nexus", "overwrite": "true"})
        if r.status_code != 200:
            raise ComfyError(f"ComfyUI rejected a reference image: {r.text[:300]}")
        info = r.json()
        sub = info.get("subfolder") or ""
        return f"{sub + '/' if sub else ''}{info.get('name') or name} [temp]"

    async def render(self, prompt: str, width: int, height: int, seed: int | None = None, steps: int | None = None,
                     *, cancel_event: asyncio.Event | None = None, progress=None, poll_interval: float = 1.0,
                     references: list[bytes] | tuple = ()) -> tuple[bytes, int]:
        """Cancel only this prompt ID. Comfy's /interrupt is global, so an
        already-running job must drain (without downloading/saving its image).
        Callers retain the GPU lease until this method returns/raises.
        """
        cancel_event = cancel_event if cancel_event is not None else asyncio.Event()
        if cancel_event.is_set():
            raise ComfyError("Cancelled before ComfyUI submission")
        seed = seed if seed is not None else random.randint(1, 2**31 - 1)
        steps = int(steps or self.cfg["image_steps"])
        def report(**values):
            if progress is not None:
                progress(**values)
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as c:
            names = []
            for image in references:
                if cancel_event.is_set():
                    raise ComfyError("Cancelled before ComfyUI submission")
                names.append(await self.upload_reference(c, image))
            if cancel_event.is_set():
                raise ComfyError("Cancelled before ComfyUI submission")
            wf = workflow(self.cfg, prompt, width, height, seed, steps, references=names)
            # Do not abandon an in-flight submission: obtain its ID even if
            # cancellation arrives while the server acknowledges acceptance.
            r = await c.post(f"{self.url}/prompt", json={"prompt": wf, "client_id": "nexus-dungeon"})
            if r.status_code != 200:
                raise ComfyError(f"ComfyUI rejected the workflow: {r.text[:500]}")
            pid = r.json()["prompt_id"]
            report(remote_prompt_id=pid, remote_phase="submitted")
            t0 = time.monotonic()
            timed_out = False
            while True:
                elapsed = time.monotonic() - t0
                timed_out = timed_out or elapsed >= 900
                stopping = cancel_event.is_set() or timed_out
                q = await c.get(f"{self.url}/queue")
                q.raise_for_status()
                queue = q.json()
                running = {x[1] for x in queue.get("queue_running", []) if len(x) > 1}
                pending = {x[1] for x in queue.get("queue_pending", []) if len(x) > 1}
                report(remote_phase="running" if pid in running else "queued" if pid in pending else "finishing",
                       remote_elapsed_seconds=round(elapsed, 3), remote_queue_pending=len(pending),
                       cancellation_draining=stopping and pid in running)
                if stopping and pid in pending:
                    deleted = await c.post(f"{self.url}/queue", json={"delete": [pid]})
                    deleted.raise_for_status()
                    # Deletion may race the pending->running transition.
                    verify = await c.get(f"{self.url}/queue")
                    verify.raise_for_status()
                    after = verify.json()
                    remaining = [x[1] for key in ("queue_running", "queue_pending") for x in after.get(key, []) if len(x) > 1]
                    if pid not in remaining:
                        raise ComfyError("Cancelled queued ComfyUI prompt" if not timed_out else "ComfyUI prompt timed out in queue")
                h = await c.get(f"{self.url}/history/{pid}")
                h.raise_for_status()
                history = h.json()
                if pid in history:
                    entry = history[pid]
                    status = entry.get("status", {})
                    images = [im for o in entry.get("outputs", {}).values() for im in o.get("images", [])]
                    terminal = status.get("completed") or status.get("status_str") in ("success", "error") or bool(images)
                    if stopping and terminal:
                        report(cancellation_draining=False, cancellation_drained=True)
                        raise ComfyError("Cancelled after owned ComfyUI prompt drained" if not timed_out else "ComfyUI prompt exceeded 15 minutes; drained safely")
                    if status.get("status_str") == "error":
                        msgs = [m for m in status.get("messages", []) if m and m[0] == "execution_error"]
                        detail = msgs[0][1].get("exception_message", "") if msgs else ""
                        raise ComfyError(f"ComfyUI error: {detail or status}")
                    if images:
                        im = images[0]
                        v = await c.get(f"{self.url}/view", params={k: im[k] for k in ("filename", "subfolder", "type")})
                        v.raise_for_status()
                        return v.content, seed
                if stopping and pid not in running and pid not in pending and pid not in history:
                    # A different client may remove the queued prompt/history.
                    # Queue readback proves our prompt is no longer executing.
                    report(cancellation_draining=False, cancellation_drained=True)
                    raise ComfyError("Cancelled: owned ComfyUI prompt is no longer queued or running" if not timed_out else "ComfyUI prompt timed out and is no longer active")
                # No /interrupt, queue clear, history delete, or other client's
                # cancellation. A running timed-out prompt also drains safely.
                await asyncio.sleep(poll_interval)

    async def free(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=30.0, trust_env=False) as c:
                response = await c.get(f"{self.url}/queue")
                response.raise_for_status()
                queue = response.json()
                if queue.get("queue_running") or queue.get("queue_pending"):
                    return  # unrelated clients may be using ComfyUI too
                await c.post(f"{self.url}/free", json={"unload_models": True, "free_memory": True})
        except httpx.HTTPError:
            pass
