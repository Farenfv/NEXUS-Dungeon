"""Pure graph builders for installed Qwen and offline FLUX 3 comparison."""

QWEN_FILES = {
    "image_unet": "qwen-image-2.1-UC-Q8_0.gguf",
    "image_clip": "qwen3vl_8b_int8_convrot.safetensors",
    "image_vae": "qwen_image_2.1_vae_bf16.safetensors",
}
REFERENCE_RESOLUTION = 640
FLUX3_FILES = {
    "diffusion_models": "flux3-image-klein-int8-convrot.safetensors",
    "text_encoders": "qwen3vl_4b_int8_convrot.safetensors",
    "vae": "flux2-vae.safetensors",
}


def workflow(cfg: dict, prompt: str, width: int, height: int, seed: int, steps: int, prefix: str = "NEXUS",
             references: list[str] | tuple = ()) -> dict:
    """References are annotated ComfyUI image names in identity priority order."""
    wf = _base_workflow(cfg, prompt, width, height, seed, steps)
    if references:
        encode = wf["4"]["inputs"]
        encode["vae"] = ["3", 0]
        encode["resolution"] = REFERENCE_RESOLUTION
        for i, name in enumerate(references, start=1):
            node = str(19 + i)
            wf[node] = {"class_type": "LoadImage", "inputs": {"image": name}}
            encode[f"images.image_{i}"] = [node, 0]
    return wf


def _base_workflow(cfg: dict, prompt: str, width: int, height: int, seed: int, steps: int) -> dict:
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": cfg["image_unet"]}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": cfg["image_clip"], "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": cfg["image_vae"]}},
        "4": {"class_type": "TextEncodeQwenImage21",
              "inputs": {"clip": ["2", 0], "prompt": prompt, "negative_prompt": "", "resolution": 1024}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "6": {"class_type": "QwenImage21Cache", "inputs": {"model": ["1", 0], "device": "auto", "dtype": "default"}},
        "7": {"class_type": "KSampler",
              "inputs": {"model": ["6", 0], "positive": ["4", 0], "negative": ["4", 1], "latent_image": ["5", 0],
                         "seed": seed, "steps": steps, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple",
                         "denoise": 1.0}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        # NEXUS retains its own copy and does not clutter ComfyUI's output directory.
        "9": {"class_type": "PreviewImage", "inputs": {"images": ["8", 0]}},
    }


def flux3_comparison_workflow(prompt: str, width: int, height: int, seed: int, steps: int,
                              references: list[str] | tuple = ()) -> dict:
    """Distilled Comfy template paths with optional prompt upsampler bypassed.

    Use the requested output canvas for both arms. The edit template normally
    derives its canvas from the first reference, but keeps an explicit latent
    option. NEXUS also bounds reference inputs to its nominal 0.39 MP area.
    """
    if not 4 <= steps <= 16 or len(references) > 10:
        raise ValueError("FLUX 3 Klein Distilled: 4–16 steps and at most 10 references")
    graph = {}

    def add(kind, **inputs):
        node = str(len(graph) + 1)
        graph[node] = {"class_type": kind, "inputs": inputs}
        return [node, 0]

    model = add("UNETLoader", unet_name=FLUX3_FILES["diffusion_models"], weight_dtype="default")
    clip = add("CLIPLoader", clip_name=FLUX3_FILES["text_encoders"], type="flux3", device="cpu")
    vae = add("VAELoader", vae_name=FLUX3_FILES["vae"])
    pos = add("CLIPTextEncode", clip=clip, text=prompt)
    if references:
        neg = add("ConditioningZeroOut", conditioning=pos)
        images = {f"images.image{i}": add("LoadImage", image=name) for i, name in enumerate(references)}
        pos = add("ReferenceMultiLatent", positive=pos, negative=neg, vae=vae, resolution="resize",
                  **{"resolution.megapixels": 0.39, **images})
        neg = [pos[0], 1]
    else:
        neg = add("CLIPTextEncode", clip=clip, text="")
    latent = add("EmptyFlux2LatentImage", width=width, height=height, batch_size=1)
    result = add("KSampler", model=model, positive=pos, negative=neg, latent_image=latent,
                 seed=seed, steps=steps, cfg=1.0, sampler_name="euler" if references else "er_sde",
                 scheduler="simple", denoise=1.0)
    add("PreviewImage", images=add("VAEDecode", samples=result, vae=vae))
    return graph
