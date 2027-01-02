# NEXUS Dungeon for Windows

## v1.1.3-beta.9

Windows build **1.1.3.13** fixes multipart AI Dungeon imports and improves memory updates in long adventures.

- **Complete imports.** The importer reads numbered adventure files in order, including when you add the story cards JSON after a large ZIP. If an earlier import stopped after part one, import the original ZIP and cards again as a separate adventure. Keep the existing save for turns you played after that import.
- **Play while memory catches up.** NEXUS tracks the current scene first. Older chapters are processed in batches that can resume after you take a turn. The Memory panel distinguishes saved passages from the text in the next prompt. Older details may still be missed while the first pass is running.
- **Character Roleplay.** The cast distinguishes people in the scene, people who have left, and people whose location is unknown. Tracking uses recent narration and character names on the current branch.
- **Connect to mobile.** In the Windows reader, open **Settings → Mobile → Connect to mobile**. If you already have the NEXUS Android app, choose **Play from PC** on the same trusted home network. Keep the pairing code private. This download includes the Windows side of Phone Link.
- The default context remains **120K (122,880 tokens)**. You can still adjust it in Models.

Close NEXUS and run Setup over your existing installation. The Windows installer is unsigned. Compare its SHA-256 with the attached checksum before running it.

## v1.1.3-beta.8

Windows build **1.1.3.12** can tell you when a new version is out.

- The launcher asks once whether to check GitHub daily for new versions. If you say yes, the home screen shows a notice with a link to the download page. NEXUS never downloads or installs an update by itself.
- Change your answer or check right away in **Advanced settings → Updates**. The check only looks up the latest version number on GitHub. [Privacy](docs/PRIVACY.md)
- Your adventures, narrators and settings are unchanged. Setup can update earlier betas, and shortcuts pinned to the taskbar keep working.
- Behind the scenes: [@Nrknhackall](https://github.com/Nrknhackall) contributed automatic tests on GitHub, tidier World Simulation code, safer benchmark folders and more complete source downloads. Thank you!

Beta 7 can't check for updates, so install this version yourself. Close NEXUS, then run the Windows installer over your existing installation. The installer is unsigned. Compare its SHA-256 with the attached checksum before running it.

## v1.1.3-beta.7

Windows build **1.1.3.11** improves long-story narration and memory.

- NEXUS gives recent events more weight when older tracking information conflicts with the latest passage. Pinned character notes stay in the prompt as tracked memories accumulate.
- Long prompts reuse cached story text more consistently. The reader shows elapsed time while preparing a reply. First reads can still take several minutes.
- RPBizkit v2 Q4_K_M uses tuned CPU and GPU settings on the desktop RTX 5080.
- **Models → Context** controls the memory window for each narrator across adventures. The default is **120K (122,880 tokens)**. You can choose a smaller or larger size. Existing manual selections are preserved.
- The reader reuses unchanged passages and keeps streaming while it refreshes the story.

Close NEXUS before upgrading. Run the Windows installer over your existing installation. The installer is unsigned. Compare its SHA-256 with the attached checksum before running it.

## v1.1.3-beta.6

Windows build **1.1.3.10** updates the Models tab and narrator selection.

- Adventures with a missing narrator can use an already loaded local model or another installed narrator. Saved model choices stay intact.
- Choose a smaller or larger context during setup or from **Models → Context**. The suggested size remains visible. Changes apply to new adventures on the next Play with that default narrator.
- **Uninstall** is available for installed narrators, including the default. The launcher asks before removing a model from the shared Ollama library.

## v1.1.3-beta.5

Windows build **1.1.3.9** adds RPBizkit v2 and Kerberos to **Models** and first-run setup on compatible 16 GB GPUs. Both support **Install & optimize**. RPBizkit v2 is the first suggestion on eligible PCs. All earlier choices remain available on compatible hardware. Existing adventures and selected narrators are unchanged. [Model comparison](docs/HARDWARE.md#choosing-a-26b-narrator)

## v1.1.3-beta.4

Windows build **1.1.3.8** adds Epigon Delphinus Gamma 12B, Qwen3.5 9B and 4B, and Qwen3 4B Heretic to compatible PCs.

- Choose **Install & optimize** to download a narrator and set its starting context for new adventures.
- Enable optional daily narrator checks in **Models**. The launcher keeps a local copy for offline use. It only downloads model weights when you confirm.
- Updated the estimated download size for Orion 26B.

## v1.1.3-beta.3

Windows build **1.1.3.7** fixes missing download buttons in **Models** when Ollama is stopped and a local library is already present.

- **Download & optimize** starts or installs Ollama as needed and selects the downloaded narrator for new adventures.
- The starting context follows the chosen narrator across launches, even with multiple models installed.

## v1.1.3-beta.2

Windows build **1.1.3.6** adds **Set up AI** to the last screen of the installer. The launcher checks your PC and opens the setup review automatically.

- On a fresh setup, choose a compatible narrator and see the estimated download size and starting context for new stories.
- Select **Install & optimize** to run all selected steps together. Illustrations remain optional. Existing adventures keep their settings.

## First Windows public beta

**v1.1.3-beta.1** · Windows build **1.1.3.5** · Free to use; no NEXUS account required for local play.

- A Windows launcher with Recommended Setup, hardware guidance, independent optional downloads, and reuse of compatible local Ollama installations.
- Five workspaces: Standard Adventure, Character Roleplay, RPG Adventure, Story Co-writing and World Simulation.
- Branching stories, exact passage bookmarks, optional local semantic recall, and Ask Narrator without advancing the story.
- Optional CPU voice and local ComfyUI illustrations. Import supported scenarios and cards, and export adventures for backup or transfer.

## Known limitations

- RPG Adventure and World Simulation mechanics are **experimental**. Not every imported rule, stat or script runs, and the World workspace does not advance in the background. Unsupported scripts are not executed on import.
- Narrative quality, input speed, context fit and first-run time depend on the model and PC. This beta does not promise that all listed GPU tiers or AMD devices deliver the same experience.
- Illustrations need a separate setup. GPU rendering and image quality can vary; consider them optional and experimental. Automatic AI Dungeon browsing is paused; file import and saved links remain available.
- Setup is unsigned. Download and verify it from the official release instead of using a mirror. [Install guide](docs/INSTALL-WINDOWS.md) · [Privacy](docs/PRIVACY.md) · [Feedback](BETA-FEEDBACK.md)
