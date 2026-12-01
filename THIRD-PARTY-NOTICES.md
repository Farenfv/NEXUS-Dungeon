# Third-party notices

This repository does not redistribute third-party software, media or weights. The Python reference client uses the standard library; no Python package install is needed. The links in these documents do not relicense the projects or assets they point to.

The Windows beta installer includes the following third-party components. Read the notices shipped with the installer for exact terms and attributions.

| Packaging role | Component and notice location in the installer payload |
| --- | --- |
| App runtimes | CPython and Tcl/Tk (`runtime/python` and `notices/Tcl.txt`), installed Python wheel notices/metadata, and Node.js (`runtime/node/LICENSE`). |
| Reader | Microsoft WebView2 SDK (`notices/WebView2-SDK.txt`) and unmodified Evergreen bootstrapper; frontend dependency notices (`notices/Frontend-npm.txt`). |
| Local mechanics | QuickJS WASM packages and their dependencies (`notices/Mechanics-npm.txt` and original package notices). |
| Voice runtime | sherpa-onnx and CPU ONNX Runtime (wheel metadata and `notices/ONNXRuntime-*.txt`). |
| Semantic recall runtime | CPU ONNX Runtime, Hugging Face Tokenizers, NumPy and supporting packages (wheel metadata and original notices). |
| Windows package | Inno Setup (`notices/Inno-Setup.txt`). |

Ollama, the narration and image weights, ComfyUI and its optional components, Kokoro weights, eSpeak NG and optional semantic-recall assets are separate from Setup and remain subject to their own terms. The launcher offers upstream downloads; this release does not mirror them or relicense the model files. Check the license for the exact model and quantization you choose. See the upstream [Ollama license](https://github.com/ollama/ollama/blob/main/LICENSE), [Qwen model cards](https://huggingface.co/Qwen), [ComfyUI license](https://github.com/Comfy-Org/ComfyUI), [eSpeak NG license](https://github.com/espeak-ng/espeak-ng), and [WebView2 distribution guidance](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution). Do not treat a notice or the [component licenses](LICENSING.md) as distribution permission for an unrelated asset.
