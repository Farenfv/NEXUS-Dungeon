# Hardware and download sizes

Start with **Recommended Setup**. It shows the model, downloads and temporary space before you confirm. Leave optional components off to start playing sooner. All five workspaces use the same installed narrator; you do not install a model per mode.

| Item | Approximate size / requirement |
| --- | --- |
| Windows Setup | About **78 MB**; Windows 11 x64 with WebView2. |
| Managed Ollama runtime on x64 | About **1.62 GB** to download if needed. Extraction also uses temporary space. An existing compatible local instance can be reused. |
| Qwen2.5 starter narrators | About **0.4 GB**, **1 GB**, **1.9 GB**, or **4.7 GB**, depending on the selected model. Larger choices may be offered on capable PCs. |
| [RPBizkit v2 26B](https://huggingface.co/RicardoEstep/RPBizkit-Gemma4-v2-26B-A4B-GGUF) | About 17.6 GB. First suggestion for fiction and character roleplay on compatible 16 GB GPUs. |
| [Kerberos 26B](https://huggingface.co/mradermacher/Kerberos-26B-A4B-GGUF) | About 17.2 GB. Alternative for suspense and dark fantasy on similar hardware. |
| [Epigon Delphinus Gamma 12B](https://huggingface.co/Provider/Gemma-4-12B-Uncensored-Epigon-Delphinus-Gamma-RPG-GameMaster-GGUF) | About 7.4 GB. Roleplay and tabletop narration. Suggested for 12 GB VRAM and up. |
| [Qwen3.5 9B and 4B](https://ollama.com/library/qwen3.5/tags) | About 6.6 GB or 3.3 GB. Suggested for 12 GB or 8 GB VRAM respectively. |
| [Qwen3 4B Heretic](https://huggingface.co/bartowski/p-e-w_Qwen3-4B-Instruct-2507-heretic-GGUF) | About 2.5 GB. CPU option with at least 12 GB RAM and 6 GB currently available. |
| Offline voice | About **363 MB** for downloadable components. Kokoro runs on the CPU. |
| Semantic memory | About **135 MB** of optional model/tokenizer files; the CPU runtime already ships in Setup. |
| ComfyUI and image models | About **20 GB** for a fresh setup. Requires a supported GPU/runtime for the automatic path. |

For a CPU start, try **Qwen2.5 1.5B Instruct** if it fits. This model generated and saved a story in our installed Windows test. That was one CPU test on a capable desktop, not a minimum-spec guarantee. The tiny **0.5B** fallback is experimental; it can echo instructions instead of continuing the story.

Model files, context/KV memory, and software overhead all affect fit. A machine with 16 GB of GPU memory is not guaranteed to fit an arbitrary large model or the longest context. AMD and NVIDIA options are surfaced by detection; detection is not proof of compatibility or speed. Physical Lite/Balanced/AMD performance and the largest contexts are not verified for this release. [Install guide](INSTALL-WINDOWS.md) · [Troubleshooting](TROUBLESHOOTING.md)

## Choosing a 26B narrator

The Windows launcher defaults to 122,880 tokens unless you have already picked a size in **Models → Context**. Allow for GPU and system memory sharing. Both require a detected 16 GB GPU tier, about 32 GB system RAM and at least 8 GiB available RAM for a suggestion. The RPBizkit v2 Q4_K_M tuning in this hotfix targets the desktop RTX 5080.

We used [Caliper Bench](https://caliperbench.com/) to compare creative writing and standard 50-turn roleplay. These are model-level results, not measurements of the exact Q4_K_M files in NEXUS.

| Model and test mode | Creative writing | 50-turn roleplay |
| --- | ---: | ---: |
| [RPBizkit v2](https://caliperbench.com/m/rpbizkit-gemma4-v2-26b-a4b/) | 75.9 | 76.5 |
| [RPBizkit v2 with thinking](https://caliperbench.com/m/rpbizkit-gemma4-v2-26b-a4b-thinking/) | 73.4 | 75.9 |
| [MeroMero Heretic with thinking](https://caliperbench.com/m/g4-meromero-26b-a4b-uncensored-heretic-thinking/) | 73.0 | 76.0 |
| [Kerberos](https://caliperbench.com/m/kerberos-26b-a4b/) | 73.5 | 73.7 |

The two thinking runs are close enough that neither gives a clear advantage. We recommend trying RPBizkit v2 for new stories because of its strong results with thinking off. Keep a narrator that already works well for an ongoing campaign.
