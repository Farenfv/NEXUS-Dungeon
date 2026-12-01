# Local architecture

The Windows launcher starts a desktop WebView2 reader and its local services. The reader talks to the local API on the same PC. The API reads and writes the user's library, stores branch history and exports portable files. The installed app picks loopback ports at session startup; they are not stable discovery endpoints.

| Layer | Responsibility |
| --- | --- |
| Reader | Story, scenario library, cast/world, settings and optional art/audio playback. |
| Local API | Library operations, format import/export and the read-only [integration subset](INTEGRATIONS.md). |
| Library storage | SQLite for stories, branches and related metadata; files for generated assets, exports and backup copies. The installed data folder is separate from program files. |
| Narration and retrieval | Ollama receives prompts for generation; local search and optional local CPU semantic retrieval find story material. Read/edit does not require a narrator. |
| Optional output | ComfyUI receives art prompts and optional references; CPU voice generates local audio once installed. |
| Optional online content | Discover and companion flows talk to third parties when used. They are not required for ordinary local play. |

Neither a loopback listener nor the browser boundary provides an app login. The integration subset is for tools running with the user's permission on the same PC, not a plugin host, hosted API, distributed service or remote control surface. See [privacy](PRIVACY.md) for the data that crosses each boundary.
