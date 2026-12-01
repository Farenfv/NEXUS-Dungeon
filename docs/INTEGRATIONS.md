# Local integrations — version 1 pilot

This version number identifies this documentation profile, not a server negotiation path. These routes are part of the local application API. Expect additive fields; test against the exact app version. No route discovery, authentication, remote access, write API, browser bridge, provider settings, private database schema or extension runtime is part of this profile.

| Request | What to expect |
| --- | --- |
| `GET /api/health` | HTTP 200 and `{"status":"ok"}`: service liveness, not model readiness. |
| `GET /api/scenarios` | JSON array of built-in and custom scenarios. Entries include `id`, `title`, `builtin` and scenario authoring fields. |
| `GET /api/scenarios/{scenario_id}` | One scenario object; 404 if missing. |
| `GET /api/adventures/{adventure_id}/status` | Selected-branch status snapshot: `head_id`, `as_of_id`, `approach` (`none`, `narrative`, `scripted`, `hybrid`), `narrative` and `scripted`. Optional `message_id` selects a passage on the selected branch, otherwise 404. Unknown adventures also return 404. |

Scenario fields and status blocks can contain private authored text. Use only a user-selected instance on your PC and treat all responses as private. No endpoints are exposed to the public internet by these examples. For imports, exports and scenario creation, use the desktop app; mutations have separate semantics and are deliberately not in this pilot. See [file formats](FILE-FORMATS.md).

## Python reference client

Requires Python 3.10+ and no third-party packages. In the repository root, set the explicit origin to the active NEXUS API port for your own instance. Installed Windows sessions choose ports dynamically, so no example port is presumed. Do not use the Ollama or ComfyUI port. If you do not know the active local origin, do not scan ports or guess; use the offline examples instead.

```powershell
$origin = Read-Host 'Active NEXUS API origin (http://127.0.0.1:PORT)'
python clients/python/nexus_local.py --origin $origin health
python clients/python/nexus_local.py --origin $origin scenarios
```

Use `scenario <id>` for a scenario from the listing, or `status <adventure-id> [--message-id <id>]` for a known adventure. The CLI accepts only explicit numeric IPv4 loopback (`127.0.0.1`) origins, sends GET only, ignores environment proxies, rejects redirects and caps response reads at 8 MiB. Successful responses are written to your terminal (or wherever you redirect stdout). Do not paste them into Issues. Exit 1 is a request or response failure; exit 2 is an argument error. For the standalone loopback fixture test, run `python -B -m unittest discover -s clients/python -v`.

## Narrative tags

Use matching standalone tags in saved AI prose or a player **Story** passage, not inline or inside a fenced code example. One compact example:

```text
<status>
Kites repaired: 1/3
Forecast: unknown
</status>
```

Other recognized names include `stats`, `character_sheet`, `resources`, `inventory`, `equipment`, `skills`, `abilities`, `quests`, `objectives`, `progression`, `combat`, `achievements`, `notifications` and `effects`. Prefer small labelled rows; certain sections also support lists and blocks can carry JSON objects. Ordinary prose, Do/Say text, and ambiguous tags are not a reliable status input. Keep tags paired and do not nest them.

`narrative.fields` reflect the selected ancestry, with source passage IDs and a `visibility` marker (`known`, `unknown`, `hidden`). A visibility marker is a display convention, not redaction; status can include raw text. Progress such as `1/3` may have a parsed ratio. `narrative.history` can be truncated; block ranges use UTF-16 code units. Narrative status is a projection, not a write to the separate scripted ledger and not verification of an outcome.
