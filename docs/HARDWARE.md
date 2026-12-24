# Hardware and download sizes

Start with **Recommended Setup**. It shows the model, downloads and temporary space before you confirm. Leave optional components off to start playing sooner. All five workspaces use the same installed narrator; you do not install a model per mode.

| Item | Approximate size / requirement |
| --- | --- |
| Windows Setup | About **78 MB**; Windows 11 x64 with WebView2. |
| Managed Ollama runtime on x64 | About **1.62 GB** to download if needed. Extraction also uses temporary space. An existing compatible local instance can be reused. |
| Qwen2.5 starter narrators | About **0.4 GB**, **1 GB**, **1.9 GB**, or **4.7 GB**, depending on the selected model. Larger choices may be offered on capable PCs. |
| [Epigon Delphinus Gamma 12B](https://huggingface.co/Provider/Gemma-4-12B-Uncensored-Epigon-Delphinus-Gamma-RPG-GameMaster-GGUF) | About 7.4 GB. Roleplay and tabletop narration. Suggested for 12 GB VRAM and up. |
| [Qwen3.5 9B and 4B](https://ollama.com/library/qwen3.5/tags) | About 6.6 GB or 3.3 GB. Suggested for 12 GB or 8 GB VRAM respectively. |
| [Qwen3 4B Heretic](https://huggingface.co/bartowski/p-e-w_Qwen3-4B-Instruct-2507-heretic-GGUF) | About 2.5 GB. CPU option with at least 12 GB RAM and 6 GB currently available. |
| Offline voice | About **363 MB** for downloadable components. Kokoro runs on the CPU. |
| Semantic memory | About **135 MB** of optional model/tokenizer files; the CPU runtime already ships in Setup. |
| ComfyUI and image models | About **20 GB** for a fresh setup. Requires a supported GPU/runtime for the automatic path. |

For a CPU start, try **Qwen2.5 1.5B Instruct** if it fits. This model generated and saved a story in our installed Windows test. That was one CPU test on a capable desktop, not a minimum-spec guarantee. The tiny **0.5B** fallback is experimental; it can echo instructions instead of continuing the story.

Model files, context/KV memory, and software overhead all affect fit. A machine with 16 GB of GPU memory is not guaranteed to fit an arbitrary large model or the longest context. AMD and NVIDIA options are surfaced by detection; detection is not proof of compatibility or speed. Physical Lite/Balanced/AMD performance and the largest contexts are not verified for this release. [Install guide](INSTALL-WINDOWS.md) · [Troubleshooting](TROUBLESHOOTING.md)
