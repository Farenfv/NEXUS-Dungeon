![NEXUS Dungeon. A lantern on a midnight river.](assets/crossing-header.png)

# NEXUS Dungeon

**AI text adventures that run on your own PC.** Free, private, and playable offline after setup.

Say what you do, and a local AI narrator tells you what happens next. Go back and try a different choice, talk to characters, or write the story yourself. There is no NEXUS account, no subscription and no built-in telemetry.

**[Download for Windows 11](https://github.com/Farenfv/NEXUS-Dungeon/releases/download/v1.1.3-beta.9/NEXUS-Dungeon-Setup.exe)** (beta, about 78 MB plus an AI model) · [Release notes](CHANGELOG.md) · [Ask a question](https://github.com/Farenfv/NEXUS-Dungeon/discussions)

## What would you do?

> “One coin to cross,” the ferryman says.
>
> All you have is a letter addressed to him.
>
> You buried him yesterday.

![Gameplay showing two answers and a switch back to the first branch. Waiting times shortened.](assets/crossing-demo.gif)

[Watch 45 seconds of gameplay](https://farenfv.github.io/NEXUS-Dungeon/#watch) · [Download the playable adventure](https://farenfv.github.io/NEXUS-Dungeon/media/The%20Last%20Crossing.nexus.zip) · [Read the transcript](assets/the-last-crossing.txt)

Use **Import adventure** with the sample ZIP. Try a different move and keep both versions. The demo uses RPBizkit v2 26B locally, with waiting times shortened. The sample includes its own illustration and earlier versions of the two branches. For adults aged 18 and up.

## Why play here

- **Your stories stay with you.** With a local narrator, your adventures are written and saved on your computer. [What stays local and what goes online](docs/PRIVACY.md)
- **Every choice can branch.** Return to an earlier passage and take the story somewhere else without losing the original.
- **No terminal needed.** Setup checks your PC, suggests a model that should fit, and shows the download size before you confirm.
- **Bring what you have.** Reuse models from Ollama, and import supported scenarios and character cards.
- **Take your stories with you.** Export a full archive, or a readable Markdown or HTML copy.

## Start playing

1. [Download Setup](https://github.com/Farenfv/NEXUS-Dungeon/releases/download/v1.1.3-beta.9/NEXUS-Dungeon-Setup.exe) and run it.
2. On the last screen, choose **Set up AI**, then **Install & optimize**.
3. Choose **Play** and start an adventure.

**Windows may warn you** because the installer isn't code-signed. Only download it from this repository. You can compare it with the [SHA-256 checksum](https://github.com/Farenfv/NEXUS-Dungeon/releases/download/v1.1.3-beta.9/NEXUS-Dungeon-Setup.exe.sha256) to check the download. [Full install guide](docs/INSTALL-WINDOWS.md)

## Will it run on my PC?

You need Windows 11 (64-bit). A graphics card helps a lot but isn't required.

| Your PC | What to expect |
| --- | --- |
| No dedicated graphics card | Small models on the CPU. They work, but stories can be less coherent. |
| 8 GB graphics card | Small to mid-size models. |
| 12 GB graphics card | Larger models, with more room for the story so far. |
| 16 GB graphics card | The largest suggested models. These also need about 32 GB of system RAM. |

These are starting points, not promises: the 8 GB, 12 GB and AMD paths haven't been fully tested. Starter models are about 0.4 to 4.7 GB, and the largest suggestions are about 17 GB. If the AI runtime, Ollama, isn't installed yet, it adds about 1.6 GB. [Hardware and download sizes](docs/HARDWARE.md)

[Compare model sizes and see the two recorded turn times](docs/PLAYTEST.md)

## Five ways to play

| Mode | What you do |
| --- | --- |
| **Standard Adventure** | Explore, talk and read in a novel-style view. |
| **Character Roleplay** | Talk with a character you choose. |
| **Story Co-writing** | Edit scenes and chapters, then export them. |
| **RPG Adventure** (experimental) | Follow quests and track stats and resources. |
| **World Simulation** (experimental) | Track factions and timelines as you advance the world. |

Voice and illustrations are optional extras. Illustrations need a supported graphics card and about 20 GB more.

## Is it open source?

**Yes.** The app's source code is in this repository under the [GNU AGPL-3.0](LICENSE). You can read it, change it and share it, and if you distribute a modified version you must share its source too. The docs, file formats, examples and small Python client have [more permissive licenses](LICENSING.md). The version 1 adventure format is [documented](docs/FILE-FORMATS.md); newer saves may use version 2, which is not covered yet.

## Beta status

Story quality and speed depend on your model and PC. In long stories, the first reply can take several minutes. Imported scripts don't run, and automatic AI Dungeon browsing is paused, though file imports work. [Known limitations](CHANGELOG.md#known-limitations)

## Help shape it

Did you get to your first reply? [Tell us which step slowed you down](https://github.com/Farenfv/NEXUS-Dungeon/discussions/23). One sentence helps. Please keep private stories and logs off GitHub.

If you want to find NEXUS again, **star this repository**. If you’re ready to build, pick [one starter task](https://github.com/Farenfv/NEXUS-Dungeon/labels/good%20first%20issue).

- [Report a bug or request a feature](https://github.com/Farenfv/NEXUS-Dungeon/issues/new/choose)
- [Share model speed and setup results](https://github.com/Farenfv/NEXUS-Dungeon/discussions/13)
- [Contribute docs or an original scenario](CONTRIBUTING.md)

[Beta priorities](docs/BETA-PRIORITIES.md) · [Roadmap](docs/ROADMAP.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Security reports](SECURITY.md)

## Community credits

Thanks to [Nrknhackall](https://github.com/Nrknhackall) for Windows checks, frontend cleanup, benchmark improvements and contributor setup fixes. See the [merged contributions](https://github.com/Farenfv/NEXUS-Dungeon/pulls?q=is%3Apr+is%3Amerged) for the work behind each change.
