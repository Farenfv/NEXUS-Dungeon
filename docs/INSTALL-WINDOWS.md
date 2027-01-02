# Install on Windows

1. Download **NEXUS-Dungeon-Setup.exe** and its `.sha256` file from the [official GitHub release](https://github.com/Farenfv/NEXUS-Dungeon/releases/tag/v1.1.3-beta.9).
2. Check the checksum before running Setup. In PowerShell, `Get-FileHash .\NEXUS-Dungeon-Setup.exe -Algorithm SHA256` should match the first value in the `.sha256` file. This check is optional for ordinary setup, but useful if Windows warns or a download was interrupted. The installer is unsigned; a checksum checks the download, not the publisher. Do not disable SmartScreen or antivirus, and don't run an unofficial copy.
3. Run **Setup** and select **Set up AI** on the last screen. To come back later, open the launcher and select **Install Recommended Setup**. If the computer lacks Microsoft's WebView2 Runtime, its setup may require internet access. No separate Python installation or command line is needed.
4. On a fresh setup, keep the recommended narrator or choose another compatible model from the list. Check the starting story context, download size and free space, then select **Install & optimize**. If you already have an Ollama library, the launcher prioritizes reuse. Open **Models** to manage it. Leave optional illustrations, voice, and semantic memory unselected if you want the smallest setup.
5. Choose **Play**, start an adventure, and select the recommended narrator if prompted. After the local components are installed, you can play offline.

## Hardware profiles

**Windows 11 x64** is the beta target. The launcher uses available RAM, detected dedicated GPU memory and disk space to make a recommendation. Profiles are suggestions, not minimum specs or performance promises. Switching profiles will not change existing adventures or their context windows.

| Choice | Intended use |
| --- | --- |
| **Low-end (CPU-capable)** | A small narrator; no discrete graphics card required for the CPU path. Smaller models may be less coherent. Skip illustrations at first. |
| **Lite (8 GB)** | Modest GPU memory; start with the suggested model and context. |
| **Balanced (12 GB)** | More room for models and their working memory. |
| **Ultra (16 GB)** | Larger model candidates, including hybrid GPU/RAM configurations where appropriate. |

**Automatic** can pick any of these paths. A physical cross-vendor or cross-tier performance matrix has not been verified for this beta. See [hardware and downloads](HARDWARE.md).

## Already have models?

With the reader closed, open **Models** and choose **Install & optimize** under an available narrator. Check the download size and starting context, then confirm. NEXUS starts local Ollama if needed and can install it if missing. The selected narrator becomes the default for new adventures on the next Play. Existing adventures keep their narrator selections. Choose **Download only** to keep your current default.

Under **Models**, select **Context** beside an installed narrator or choose a token count during installation. The default is **120K (122,880 tokens)**. On the next Play, every adventure using that narrator shares the selected window. For a lighter workload, try **64K (65,536 tokens)** or a smaller window. Larger windows can slow replies or exceed available memory or model limits. Changing the window leaves the saved story text intact.

Use **Uninstall** to remove one narrator from the selected local Ollama library. Other apps sharing that library also lose access. NEXUS asks for confirmation and keeps your adventures. If a saved narrator is missing, NEXUS looks for a loaded local narrator, then the installed default, then another available narrator. Reinstalling the original restores the saved choice.

If you selected a specific server address, start that server and refresh the list. Automatic and folder sources can offer downloads while Ollama is stopped.

Open **Models** to choose the correct local Ollama server or managed library. If a server is stopped, complete files detected locally are not offered as another download. Manual/offline options are in **Models** and **Components**. Use **Models → Set up ComfyUI…** to reuse a compatible portable folder or review what needs downloading. Illustrations are not required for narration.

## Keep narrator suggestions current

In **Models**, enable **Check GitHub daily for narrator suggestions**. This optional setting checks immediately, then when you open Models after 24 hours. With it enabled, **Refresh** checks again on demand. When offline, NEXUS uses the last valid list or its bundled choices.

The [NEXUS catalog](../narrators-v2.json) contains reviewed additions. New releases from model publishers appear after project review. The launcher filters suggestions on your PC using memory, GPU, storage and profile information. A list update never installs model weights or changes the selected narrator. First-run Setup uses models verified against hashes bundled with the installer. New Hugging Face repositories need installer support. Upgrade to beta 5 for RPBizkit v2 and Kerberos.

## Get told about new versions

From beta 8, the launcher asks whether to check GitHub daily for new versions. You can change this in **Advanced settings → Updates**. NEXUS shows a link to the download page and never installs an update by itself.

## Upgrade, move, or uninstall

Close NEXUS before upgrading. Keep a backup or export of any irreplaceable library. Standard Setup uses the regular NEXUS library; it does not merge the separate Local Test library. Uninstall removes app files, not your adventures. Model and data folders are separate; only delete them deliberately after checking your backup. [Troubleshooting](TROUBLESHOOTING.md) · [Privacy and storage](PRIVACY.md)
