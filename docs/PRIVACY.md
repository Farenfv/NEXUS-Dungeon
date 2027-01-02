# Privacy and offline play

NEXUS does not require a NEXUS account or subscription. With a locally running narrator and optional local components already installed, the Windows app can generate and save stories without a hosted storytelling service. The regular app’s launcher, reader and API use the computer’s loopback interface; they are not a remote-access service.

| Activity | What stays local or goes online |
| --- | --- |
| Reading, writing, chatting, saved branches, characters and images | The library and image files live in the app’s data directory. The app sends narration context to the **configured provider**. With local Ollama, that means a local process; an external provider you configure follows its own rules. |
| Optional Phone Link | Opening **Settings → Mobile → Connect to mobile** starts a local network listener on the selected network. A paired phone can use the PC reader and access the library. Use a trusted home network, keep the pairing code private and close Phone Link to disconnect. |
| Memory and voice | Lexical recall reads the local library, optional semantic recall uses a local CPU model, and optional Kokoro speech is synthesized on the CPU. Initial asset downloads require internet access. |
| Image generation | A configured local ComfyUI receives the selected scene prompt and any selected references. Results are saved locally. If you deliberately use a nonlocal/custom provider, data sent there is subject to that provider’s policies. |
| Discovery and downloads | Online Discover is opt-in. Searches and explicit fetches contact the selected catalog; turning it off prevents normal remote catalog browsing. Downloading models, dependencies or an installer contacts the relevant upstream service. Opening external links uses your browser. |
| Narrator suggestions | Optional and off by default. When enabled, Models fetches a public JSON file from raw.githubusercontent.com. GitHub receives ordinary network request information such as your IP address. The request includes no stories, hardware details or model inventory. Filtering happens locally. |
| New version checks | Optional. The launcher asks before the first check. When enabled, it fetches a public JSON file from raw.githubusercontent.com at most once a day, or when you select **Check now**. GitHub receives ordinary network request information such as your IP address. The request includes no stories, hardware details or installed version. NEXUS never downloads or installs an update by itself. |
| Updates, Windows and support | Windows and WebView2 may make their own network requests independently of NEXUS. Bug reports and files shared with a maintainer go to the service you choose. Review redacted diagnostics and remove sensitive details before posting. |

The normal Windows data directory is `%LOCALAPPDATA%\NEXUSDungeon\UserData`; Local Test is separate. Files are not encrypted by NEXUS. Windows permissions, backups, sync software, and anyone with local access affect who can read them. Uninstall preserves the library. You can export stories or remove local data yourself; first verify any backup you intend to keep.

We don’t ask you to send conversation logs, and the app has no built-in telemetry or conversation-upload service for local play. This is not a promise that Windows, WebView2, upstream download clients or software you configure will make no network requests. [Support](../SUPPORT.md) · [Security reporting](../SECURITY.md)
