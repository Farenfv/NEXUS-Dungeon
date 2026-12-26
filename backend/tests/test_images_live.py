"""Opt-in sequential image benchmark; never reads the user's adventure DB.

Run ONLY after reserving the GPU with the other workers:
  NEXUS_IMAGE_BENCHMARK=1 venv/Scripts/python.exe -m pytest tests/test_images_live.py -q -s

Requires already-running Ollama and ComfyUI. Does not launch either service.
Artifacts (report.json + PNGs) are saved under pytest's isolated tmp_path.
"""
import json
import os
import time

import httpx
import pytest

from app import generation
from app.adapters.ollama_adapter import OllamaAdapter
from tests.test_images import wait_job
from tests.test_story import new_adv


@pytest.mark.skipif(os.environ.get("NEXUS_IMAGE_BENCHMARK") != "1",
                    reason="GPU reservation required: explicitly set NEXUS_IMAGE_BENCHMARK=1")
def test_real_image_benchmarks(client, tmp_path):
    base = os.environ.get("NEXUS_BENCH_OLLAMA_URL", "http://127.0.0.1:11434")
    comfy = os.environ.get("NEXUS_BENCH_COMFY_URL", "http://127.0.0.1:8188")
    with httpx.Client(timeout=5, trust_env=False) as c:
        tags = c.get(base + "/api/tags")
        tags.raise_for_status()
        models = [m["name"] for m in tags.json()["models"]]
        model = os.environ.get("NEXUS_BENCH_MODEL") or next((m for m in models if "orion" in m.lower()), None)
        assert model in models, f"No installed Orion model: {models}"
        queue = c.get(comfy + "/queue")
        queue.raise_for_status()
        assert not any(queue.json().get(k) for k in ("queue_running", "queue_pending")), "ComfyUI is busy"
    # client fixture uses a throwaway DB; no production settings/history touched.
    generation.set_adapter(OllamaAdapter(base))
    client.put("/api/settings", json={"default_model": model, "comfy_url": comfy})
    scene = "An adult cartographer in a blue coat holds a brass compass on a harbor pier at sunrise."
    long_history = ("The expedition followed quiet roads through the hills. " * 4000)[:160000] + "\n" + scene
    cases = [("short", scene, "scene"), ("40k-history", long_history, "scene"),
             ("direct", scene, "custom"), ("portrait", long_history, "portrait")]
    report = {"model": model, "context_estimator": "characters / 4", "cases": []}
    print(f"IMAGE_BENCHMARK_ARTIFACTS={tmp_path}", flush=True)
    for name, opening, kind in cases:
        adv = new_adv(client, opening=opening)
        client.patch(f"/api/adventures/{adv}", json={"content_rating": "standard", "track_state": False, "auto_summarize": False})
        body = {"kind": kind}
        if kind == "custom":
            body["prompt"] = scene
        if kind == "portrait":
            ch = client.post(f"/api/adventures/{adv}/characters", json={
                "name": "Mara", "description": "An adult cartographer, age 35, brown eyes, short dark hair, blue coat, brass compass."}).json()
            body["character_id"] = ch["id"]
        t0 = time.monotonic()
        response = client.post(f"/api/adventures/{adv}/images", json=body)
        response.raise_for_status()
        job = response.json()
        done = wait_job(client, adv, job["id"], timeout=1200)
        diagnostic = client.get(f"/api/images/{job['id']}/diagnostics").json()
        row = {"case": name, "source_chars": len(opening), "elapsed_seconds": round(time.monotonic() - t0, 3),
               "status": done["status"], "error": done["error"], "diagnostics": diagnostic}
        report["cases"].append(row)
        (tmp_path / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(row), flush=True)
        assert done["status"] == "done", done["error"]
        png = client.get(f"/api/images/{job['id']}/file").content
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        (tmp_path / f"{name}.png").write_bytes(png)
        if kind != "custom":
            assert diagnostic["metrics"]["input_tokens_approx"] <= 3072
        else:
            assert diagnostic["metrics"]["prompt_source"] == "direct"
