# NEXUS scenario package (`nexus-aid-package`)

This is a simple way for a scenario creator to share an AI Dungeon–style
scenario for use outside AI Dungeon, such as in NEXUS Dungeon. It only works
if the creator chooses to publish their own work this way. NEXUS never
downloads anything from AI Dungeon.

A package is a `.zip` containing the files below. Only `manifest.json` and
at least one content file are required.

| File | Contents |
|---|---|
| `manifest.json` | Who made it, where it came from, and the permission given (see below) |
| `scenario.json` | The scenario, using AI Dungeon's field names (below) |
| `story_cards.json` | AI Dungeon's own Story Card export (a JSON array) |
| `cover.png` / `.jpg` / `.webp` | Cover art (10 MB max) |
| `LICENSE.txt` | Optional full license text |
| `*.js` | Scripts. **NEXUS never runs scripts.** They are listed so the player knows what won't happen. |

## manifest.json

```json
{
  "format": "nexus-aid-package",
  "version": 1,
  "title": "The Sunken Crown",
  "creator": "WanderingQuill",
  "source_url": "https://play.aidungeon.com/scenario/AbC123/the-sunken-crown",
  "license": "CC BY-NC 4.0",
  "external_use": true,
  "permission_note": "Free to play in any AI storytelling app; please credit me."
}
```

If `external_use` is `true`, the wizard pre-selects "The creator distributed
it for external use". Whatever the manifest says, the player still confirms
this before saving.

## scenario.json

These are the same field names AI Dungeon uses, so most exporter output
fits as-is:

```json
{
  "title": "The Sunken Crown",
  "description": "A drowned kingdom and a crown that whispers.",
  "prompt": "You are ${character.name}, a diver from ${Where are you from?}. ...",
  "memory": "Plot essentials: the crown is cursed ...",
  "authorsNote": "Tone: eerie, slow-burning dread.",
  "instructions": "Narrate in second person, present tense ...",
  "tags": ["fantasy", "horror"],
  "contentRating": "Teen",
  "thirdPerson": false,
  "storyCards": [{"keys": "crown, Sunken Crown", "value": "The crown ...", "type": "item", "title": "The Sunken Crown"}],
  "options": [{"title": "Diver", "prompt": "..."}, {"title": "Priest", "prompt": "..."}]
}
```

- **Placeholders:** `${...}` placeholders are asked for in a form each time
  the scenario is played. `${character.name}` and other name questions
  default to the player character's name.
- **Options:** for a multiple-choice scenario, the player picks one of the
  `options` in the wizard.
- **Story card notes:** the `description` field on story cards is the
  creator's notes. NEXUS shows it but never sends it to the AI, as in AI
  Dungeon.
