# Roadmap

This document describes what NEXUS Dungeon is building toward. It is a plan,
not a promise: dates and scope move as the work demands. NEXUS Dungeon is
open source; see [LICENSING.md](../LICENSING.md) for how the project is
licensed and [CONTRIBUTING.md](../CONTRIBUTING.md) for how to take part.

## Where the project stands

NEXUS Dungeon is open source. The source is available for anyone to read,
build, and contribute to under the terms in [LICENSING.md](../LICENSING.md).

## Public alpha: what is here

- Desktop beta (`.exe` installer) for Windows x64
- Local backend with no cloud dependency for text generation
- Desktop client built with React + Tauri
- Android companion client (Kotlin + Jetpack Compose) served over the local network
- SQLite-based memory store with vector search
- `.ndpack` export/import and `.ndcard` character files
- Optional cloud image providers (OpenRouter, fal.ai, Replicate, Stability AI,
  Google Gemini)

## What is next

Roughly in priority order:

1. **Stability of the alpha.** Crashes, first-run failures, and upgrade paths
   are the most valuable things to fix right now.
2. **Documentation.** Install and troubleshooting guides that work for people
   who did not build the project.
3. **Character and world creation.** Smoother flows for making characters and
   worlds, and for sharing them as `.ndcard` / `.ndpack` files.
4. **Memory quality.** Better recall, summarisation, and long-campaign coherence.
5. **Local model support.** More local runtimes and hardware configurations,
   documented and tested.
6. **Accessibility.** Keyboard navigation, screen-reader support, and readable
   defaults in both clients.

## How to help

- Try the alpha and report what breaks: see [BETA-FEEDBACK.md](../BETA-FEEDBACK.md)
- Pick up a `good first issue` or `help wanted` issue
- Improve the docs in `docs/`
- See [CONTRIBUTING.md](../CONTRIBUTING.md) for setup and pull-request expectations
