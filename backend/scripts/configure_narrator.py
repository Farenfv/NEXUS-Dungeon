"""Create a text-only Gemma4 narrator alias from existing local Ollama weights.

Default is an offline plan. --apply explicitly creates a NEW alias and reads it
back; it does not overwrite source models, download weights, start inference,
change NEXUS settings, or open/migrate stories.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

# Gemma4's non-thinking generation prefix is an EMPTY thought channel, not just
# a model turn. Keeping the flag visible also lets Ollama honor explicit think.
# A trailing assistant message stays OPEN (no <turn|>) so NEXUS's sentence
# finisher can prefill/continue it mid-sentence instead of starting a new reply.
GEMMA4_TEXT_TEMPLATE = """<bos>{{ range $i, $m := .Messages }}{{ $last := eq (len (slice $.Messages $i)) 1 }}{{ if and $last (eq $m.Role "assistant") }}<|turn>model
<|channel>thought
<channel|>{{ $m.Content }}{{ else }}<|turn>{{ if eq $m.Role "assistant" }}model{{ else }}{{ $m.Role }}{{ end }}
{{ $m.Content }}<turn|>
{{ if $last }}<|turn>model
{{ if and $.IsThinkSet $.Think }}<|channel>thought
{{ else }}<|channel>thought
<channel|>{{ end }}{{ end }}{{ end }}{{ end }}"""


def local_alias(model: str) -> str:
    if not isinstance(model, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}(?::[a-z0-9][a-z0-9._-]{0,63})?", model):
        raise ValueError("Destination alias must be a literal local model name")
    tag = model.split(":", 1)[-1] if ":" in model else "latest"
    if "cloud" in tag:
        raise ValueError("Destination alias must use a local (not cloud) tag")
    return model if ":" in model else model + ":latest"


def build_plan(manifest: dict, model: str) -> dict:
    local_alias(model)
    layers = [layer for layer in manifest.get("layers", []) if layer.get("mediaType") == "application/vnd.ollama.image.model"]
    if len(layers) != 1:
        raise ValueError("Expected exactly one existing GGUF model layer")
    digest = layers[0].get("digest")
    return gguf_plan(digest, model, gemma4=True)


def gguf_plan(digest: str, model: str, *, gemma4: bool) -> dict:
    """Use a local blob only; retain provider-derived capabilities for other models."""
    local_alias(model)
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Invalid source digest; no value will be repaired")
    plan = {"model": model, "files": {"narrator.gguf": digest}, "stream": False}
    if gemma4:
        plan.update(
            template=GEMMA4_TEXT_TEMPLATE,
            # Standalone Ollama defaults only. NEXUS sends each story's exact context,
            # temperature, response budget and thinking mode for every request.
            parameters={"num_ctx": 8192, "num_predict": 160, "temperature": 0.9,
                        "top_p": 0.95, "stop": ["<turn|>", "<eos>"]},
            capabilities=["thinking"],
        )
    return plan


def model_weight_digest(shown: dict) -> str | None:
    # Ollama lists the main GGUF as its first generated FROM; later FROM lines
    # may be projectors. Never open any path reported by the provider.
    first = next((line[5:] for line in (shown.get("modelfile") or "").splitlines() if line.startswith("FROM ")), "")
    name = first.strip().strip("\"'").replace("\\", "/").rsplit("/", 1)[-1]
    return f"sha256:{name[7:]}" if re.fullmatch(r"sha256-[0-9a-f]{64}", name) else None


def verify_gguf_readback(shown: dict, plan: dict) -> None:
    digest, = plan["files"].values()
    details = shown.get("details") or {}
    capabilities = shown.get("capabilities") or []
    if (model_weight_digest(shown) != digest or "completion" not in capabilities
            or details.get("format") != "gguf" or shown.get("remote_host") or shown.get("remote_model")):
        raise RuntimeError("Model readback did not confirm the exact GGUF weights and text completion. It was not selected.")
    if "template" in plan:
        # Ollama emits one row per value, including one per stop sequence.
        expected = {(key, json.dumps(value)) for key, values in plan["parameters"].items()
                    for value in (values if isinstance(values, list) else [values])}
        parameters = {tuple(line.split(maxsplit=1)) for line in (shown.get("parameters") or "").splitlines()}
        if (details.get("family") != "gemma4" or shown.get("template") != plan["template"]
                or "thinking" not in capabilities or "vision" in capabilities or shown.get("system")
                or shown.get("messages") or not expected <= parameters):
            raise RuntimeError("Model readback did not confirm the exact NEXUS Gemma 4 configuration. It was not selected.")


def apply_plan(client, plan: dict) -> dict:
    canonical = local_alias(plan["model"])
    response = client.get("/api/tags")
    response.raise_for_status()
    names = {(m.get("name") or m.get("model") or "").casefold() for m in response.json().get("models", [])}
    if canonical.casefold() in names or plan["model"].casefold() in names:
        raise ValueError("Destination alias already exists; it will not be overwritten")
    response = client.post("/api/create", json=plan)
    response.raise_for_status()
    created = response.json()
    if created.get("error") or created.get("status") != "success":
        raise RuntimeError("Provider did not confirm alias creation")
    response = client.post("/api/show", json={"model": canonical})
    response.raise_for_status()
    shown = response.json()
    verify_gguf_readback(shown, plan)
    digest = next(iter(plan["files"].values()))
    return {"status": "created_and_verified", "model": canonical,
            "source_digest": digest, "weights_downloaded": False,
            "template_sha256": hashlib.sha256(plan["template"].encode()).hexdigest(),
            "capabilities": shown.get("capabilities", []), "thinking": shown.get("thinking"),
            "nexus_settings_changed": False}


def manifest_path(source: str, base: Path) -> Path:
    if not re.fullmatch(r"hf\.co/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+:[A-Za-z0-9._-]+", source):
        raise ValueError("Source must be an exact installed hf.co/author/repository:quant identifier")
    repo, tag = source.rsplit(":", 1)
    parts = repo.split("/") + [tag]
    if any(part in (".", "..") for part in parts):
        raise ValueError("Invalid source path component")
    return base / "manifests" / Path(*parts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS")
    parser.add_argument("--model", default="nexus-orion-story")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        # Import-only evaluator validation is standalone and app/database-free.
        from evaluate_narration import loopback_url
        url = loopback_url(args.ollama_url)
        base = Path(os.environ.get("OLLAMA_MODELS", Path.home() / ".ollama/models"))
        path = manifest_path(args.source, base)
        raw = path.read_bytes()
        if len(raw) > 1024 * 1024:
            raise ValueError("Installed manifest exceeds1MiB")
        plan = build_plan(json.loads(raw), args.model)
        digest = next(iter(plan["files"].values()))
        blob = base / "blobs" / digest.replace(":", "-")
        with blob.open("rb") as stream:
            if stream.read(4) != b"GGUF":
                raise ValueError("Source layer is not GGUF")
        if not args.apply:
            print(json.dumps({"mode": "offline_plan", "source": args.source,
                "manifest_sha256": hashlib.sha256(raw).hexdigest(), "plan": plan}, indent=2))
            return 0
        import httpx
        with httpx.Client(base_url=url, timeout=60, trust_env=False, follow_redirects=False) as client:
            source = client.post("/api/show", json={"model": args.source})
            source.raise_for_status()
            if source.json().get("details", {}).get("family") != "gemma4":
                raise ValueError("This template is for Gemma4 only")
            result = apply_plan(client, plan)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
