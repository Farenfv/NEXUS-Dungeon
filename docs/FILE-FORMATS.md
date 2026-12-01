# Scenario authoring and adventure archives

The v1 schemas here describe a **conservative authoring and interchange subset**, not all formats the app will import or a guarantee of acceptance. They validate JSON structure, not ZIP membership, branch graph integrity, rights, image contents or model behavior. Unknown fields may appear: preserve them in a tool that rewrites a file, and do not interpret them without an explicit contract.

## Creator scenario package: `nexus-aid-package`, version 1

Put [`manifest.json`](../examples/v1/kite-station/manifest.json) and [`scenario.json`](../examples/v1/kite-station/scenario.json) at the ZIP root. Use UTF-8. These are original fixtures you can use to try the import wizard. [Manifest schema](../schemas/v1/scenario-manifest.schema.json) · [Scenario schema](../schemas/v1/scenario.schema.json).

The manifest identifies the format and author. Record your actual license and permission for external use; `external_use: true` is a declaration, not proof of rights. A scenario is reusable setup, not a saved playthrough. The scenario file uses AI Dungeon-style names: `prompt` is the opening, `memory` is plot essentials, `authorsNote` is a tone/instruction note. `${...}` can prompt for player-supplied values. A package needs actual usable content; a manifest and cover alone are not a playable scenario. Optional author-provided material can include a Story Card array (`story_cards.json`), a supported cover (`.png`, `.jpg`/`.jpeg`, or `.webp`, up to 10 MiB) or `LICENSE.txt`.

In **Discover → From files**, use the scenario import flow. Review the playable text, placeholders, imported cards and diagnostics before saving. Imports vary by format and feature: unsupported scripts or modules do not become executable NEXUS mechanics. Do not download or redistribute another creator's materials without permission.

## Native adventure: `nexus-adventure`, format version 1

A full `.nexus.zip` includes `adventure.json` at the ZIP root and optional image members under `images/`. The native JSON form lacks the image bytes. Markdown and HTML are readable exports, not equivalent round-trip archives. [Envelope and branch schema](../schemas/v1/adventure.schema.json) · [Synthetic example](../examples/v1/adventure.json).

- `adventure` carries settings and an optional `head_id`. `messages` use `id` and nullable `parent_id`; IDs should be unique within the file and parent references should be acyclic and resolve locally. Follow the head's ancestry and reverse it to read the selected branch. Other entries can be sibling branches. Import can remap IDs; do not use them as cross-library identifiers.
- `characters`, `world_entries`, `summaries`, `state_snapshots` and `images` can also appear. This pilot does not promise their complete inner schemas. Image records can refer to `images/<image-id>.png` or have null file links. Use a `.png` member name for this profile; app archives may preserve supported PNG, JPEG or WebP bytes under that name. Check the actual type, not just the suffix.
- Choose **Export → Full archive** for an importable saved adventure with referenced images. Never upload an archive for a generic bug report: it can contain private passages, art, prompts and settings. Read unfamiliar ZIPs with member and expanded-size limits, without executing or blindly extracting their contents.

Newer saves can use native archive format v2 for portable RPG/World branch state. The app can read older v1 archives. The public v1 schemas do not validate v2 and tools must not coerce v2 to v1, which can discard state. Neither format authorizes running an imported script.

See [integrations](INTEGRATIONS.md) for the separate read-only HTTP profile and narrative status tags.
