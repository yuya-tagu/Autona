# Autona plugin manifest (`plugin.json`) 1

Every plugin has a `plugin.json` at the top of its folder. It declares who the plugin is, what jobs it has, which forms Autona draws for them, and how the jobs can be started. Autona reads it without ever starting your program.

- JSON Schema of the manifest itself: [plugin.schema.json](plugin.schema.json). It validates the manifest; the form vocabulary (the "field" array below) is Autona's own, not JSON Schema.
- Everything the schema cannot say (key uniqueness, fill rules, id matching the folder, ...) is listed with its code in [contract_1.json](contract_1.json) under `manifest_checks`. `python autona_plugin.py check <folder>` reports all of them.
- A full real example: [examples/webhook.plugin.json](examples/webhook.plugin.json) (the official `taguyan.webhook`).
- The worker side is in [protocol.md](protocol.md). Japanese overview: [README.md](README.md).

Read with `utf-8-sig` (a BOM is tolerated), at most 256 KiB. An unknown top-level key is a warning and is ignored. An unknown field type, hook event or action target makes **that job** unusable (shown with the reason), never the whole plugin (unknown types in `settings` make the plugin unusable).

## 1. Skeleton

```json
{
  "manifest": 1,
  "id": "example.hello",
  "version": "1.0.0",
  "name": {"ja": "こんにちは", "en": "Hello"},
  "author": "example",
  "license": "MIT",
  "min_autona": "2.4.0",
  "protocol": [1],
  "platforms": ["windows-x64"],
  "entry": ["bin/hello.exe"],
  "permissions": {"network": [], "files": "inputs", "spawn": false, "autona_api": "none"},
  "jobs": [
    {"id": "greet", "title": "Greet", "lane": "light", "timeout_seconds": 30, "memory_mb": 128,
     "params": [{"key": "name", "type": "text", "label": "Name", "default": "world"}]}
  ]
}
```

`min_autona` above is only an example: write the Autona version you tested with.

## 2. Top-level keys

| Key | Req. | Rule |
|-----|------|------|
| `manifest` | yes | Integer `1`. |
| `id` | yes | `<author>.<name>`, `^[a-z0-9][a-z0-9-]{0,18}\.[a-z0-9][a-z0-9-]{0,19}$`, 40 chars at most. Equals the folder name once installed. Never change it after release. Neither part may be a Windows device name (`con`, `nul`, `com1`...). `taguyan.` is reserved for the official repository. In the listing, the author part must not be the same as another author's listed id. |
| `version` | yes | `X.Y.Z`. |
| `name` | yes | text, at most 80 chars. Longer breaks the schema and the **whole plugin** is unusable (unlike display-only limits such as a label, which are just truncated). |
| `description` | no | text (500 chars). |
| `author` | yes | String. Shown in the list, the consent sheet and the listing. |
| `homepage`, `funding` | no | `https://` URLs only. Opened in the default browser by Autona; the page never receives them. |
| `icon` | no | A relative `.png` inside the folder, up to 256 KiB. A bad icon is a warning, not a failure. |
| `license` | yes | SPDX identifier, or `"see LICENSE"`. Autona does not validate it. |
| `min_autona` | yes | `X.Y.Z`: the Autona version you tested with. Do not guess an older one. A lower Autona shows the plugin as incompatible. |
| `protocol` | yes | Array of integers; must contain `1`. |
| `platforms` | yes | Must contain `"windows-x64"`; other names beside it are allowed. |
| `entry` | yes | argv (see below). |
| `update` | no | `{"github": "owner/repo"}`. Where to compare a hand-installed zip against the real release. It is **not** proof of origin. |
| `permissions` | yes | Your declaration; not enforced (see below). |
| `settings` | no | Array of fields (no input-source types). |
| `jobs` | yes | At least one job. |

text = a string, or `{"ja": "...", "en": "..."}`.

### `entry`

- Installed plugins: `entry[0]` must be an `.exe` **inside the plugin folder**, as a relative path (no absolute path, no drive, no `..`, not starting with `@`; `@` is reserved). No shell is used. Example: `["bin/webhook.exe"]`.
- **Dev folders** (opened through the developer switch) may use any command on `PATH` as the first word: `["python", "worker.py"]`.
- **How the words are resolved** (dev and installed alike): the job runs with the *job folder* as its working directory, not your plugin folder. Autona turns the first word into an absolute path inside the plugin folder (a dev entry may also name a command on `PATH`), and turns a later word into an absolute path only when it names an existing **file** in the plugin folder (`worker.py` works). Anything else is passed as written, so `["go", "run", "."]` fails (`.` is a directory, so it would mean the job folder). For compiled languages, build the exe first and point `entry` at it, e.g. `["bin/hello.exe"]` (the Go template builds it with `python build.py --dev`). The Python template keeps `["python", "worker.py"]`. The build scripts rewrite `entry` to the exe **only in the folder they stage for release**.
- The installed folder is what `entry` is relative to: the zip's top `<id>/` folder is stripped on install.

### `permissions`

A declaration shown on the consent sheet. Autona cannot enforce it.

| Key | Values |
|-----|--------|
| `network` | Array of host names. `[]` = none, `["*"]` = anything. |
| `files` | `inputs` (given inputs and `out_dir`), `data` (+ `data_dir`), `user` (+ files and folders the user picked), `anywhere`. |
| `spawn` | Whether you start other programs (ffmpeg, ...). |
| `autona_api` | `none`, `read`, `write`. With `read` / `write` Autona sets `AUTONA_API_URL`. `write` is shown as "can rewrite the scoreboard". See below. |
| `note` | text. Your own explanation, shown on the consent sheet. |

All four of `network`, `files`, `spawn` and `autona_api` are required.

`autona_api` and authentication: Autona gives the worker only `AUTONA_API_URL` (`http://127.0.0.1:<port>/api/v1`), **no token**. v1 `GET` routes are open (`READ`). From this PC, `POST` / `PATCH` / `PUT` / `DELETE` need no token when the request has no browser headers (`Origin`, `Sec-Fetch-Site`) and a local `Host`; that is how a plugin writes the scoreboard. `THIS_PC` and `SHELL` routes are not for plugins (`SHELL` is the app window only). Routes and access classes: [docs/architecture/External-control-api.md](../architecture/External-control-api.md) (Japanese) and [routes_v1.json](routes_v1.json). Declaring `none` does not stop a plugin from calling it: the declaration is only shown to the user.

## 3. Jobs

A job turns inputs into outputs and ends. One process per run.

| Key | Req. | Rule |
|-----|------|------|
| `id` | yes | `^[a-z][a-z0-9_]{0,31}$`, unique in the plugin. |
| `title` | yes | text. |
| `lane` | yes | `light` or `heavy`. Autona runs one of each at a time. A request to a full lane is refused as `busy` (no queue). |
| `timeout_seconds` | yes | `light`: 1-300. `heavy`: 1-43,200. Enforced. Started by a hook: `min(this, 30)`. |
| `memory_mb` | light: yes | `light`: 64-1024 (512 at most if the job has hooks); enforced as a commit limit on the whole job object (children such as ffmpeg count too). `heavy`: recorded only. |
| `params` | no | Array of fields (value types and input sources). |
| `manual` | no | Default `true`. A job with a context-only field (`match_record`, `archive_export`) must set `false`. |
| `actions` | no | `[{"target": ..., "label": text}]`. |
| `hooks` | no | `[{"on": ..., "label": text}]`. One per `on`. The hook key is `<job id>/<on>`. |

A job with `actions` or `hooks` must be `lane: light`.

## 4. How a job can be started

| Start | Where it appears | Fills (input-source type) |
|-------|------------------|---------------------------|
| manual | the "Plugins" page form | the user picks `match_log`, `result_image`, `thumbnail_image`; `state` is not picked (the state at the press is passed) |
| action `result_image` | Result page, "Plugins" menu | `result_image` |
| action `thumbnail_image` | Thumbnail page | `thumbnail_image` |
| action `archive_export` | Archive page, a finished export | `archive_export` |
| hook `match_decided` | automatic (user-enabled) | `match_record` |
| hook `result_image_saved` | automatic (user-enabled) | `result_image` |

Checks:

- A job with an action or hook has **exactly one** field of the type that start fills.
- **Every** way of starting the job must be able to fill **every** context-only field (`match_record`, `archive_export`) of the job. So a `result_image` action and a `match_decided` hook cannot share one job: split them (see the official plugin's `post_image` / `post_match`).
- In an action or hook, other source fields are filled with the state at that moment (`state`, `match_log`). A required `result_image` / `thumbnail_image` field that the start does not fill makes that start invalid.
- A job with hooks needs a `default` on every required value field that is not an input source (it is the initial value when the user enables the hook).
- If a required setting (secret too) is missing, nothing starts and Autona says "settings needed" (not counted as a hook failure).

## 5. Fields

Common keys: `key` (`^[a-z][a-z0-9_]{0,31}$`, unique within a job's `params` and within `settings`), `type`, `label` (text), `required` (default `false`), `default`, `help` (text, optional).

### Value types (`params` and `settings`)

| `type` | UI | Value and extra keys |
|--------|----|----------------------|
| `text` / `textarea` | input / multi-line | string. `max_length` (default 200 / 4000, at most 20,000). |
| `number` | number | number. `min`, `max`, `step` (`1` for integers). |
| `bool` | checkbox | boolean. |
| `select` | select | `options: [{"value": string, "label": text}]`, 1-100 entries. The value is the option's `value`. |
| `file` | file picker | absolute path (no UNC). `extensions: ["png","jpg"]` (lower case, no dot) is required. Only the file name is shown after saving. |
| `folder` | folder picker | absolute path (no UNC). |
| `secret` | masked, `settings` only | 1-4,096 chars, no control characters. Stored with Windows DPAPI (CurrentUser) in `secrets.bin`; given to the worker **only** as `AUTONA_SECRET_<KEY upper-cased>`; never in `request.json`, `job.json` or logs. The UI shows "set" only. DPAPI protects against other users, not against other programs of the same user. |

A `select` default must be one of the options. A `default` of the wrong type is rejected.

### Input sources

Placed by Autona in the job's `inputs\` folder and referenced in `request.json` as `{kind, format, path}`. Only in a job's `params`. Names and shapes below; golden samples are in [inputs/](inputs/) (`match_log.jsonl`, `match_record.json`, `state.json`, `result_image.png`) and are checked by Autona's tests. There is no sample file for `thumbnail_image` and `archive_export`.

| `type` | `format` | File | Content | Context-only | Desktop only |
|--------|----------|------|---------|--------------|--------------|
| `match_log` | 1 | `<key>.jsonl` | Match log lines (JSON Lines), a day or a day's tournament. | no | no |
| `match_record` | 1 | `<key>.json` | One match record. | **yes** | no |
| `state` | 1 | `<key>.json` | A copy of the published state (same shape as `out/program_state.json`) at the press or trigger. | no | no |
| `result_image` | 1 | `<key>.png` / `.jpg` | One result image, plus `sha256`. | no | yes |
| `thumbnail_image` | 1 | `<key>.png` / `.jpg` | One match thumbnail, plus `sha256`. | no | yes |
| `archive_export` | 1 | `<key>.json` | A finished archive export's clip list. | **yes** | no |

The inputs can contain player names (the state also has real names and X accounts). The consent sheet tells the user so. New fields may be added within the same `format`: ignore the ones you do not know.

**`match_record` / `match_log` line** (one JSON object per line; for `match_log`, the **last** line with a given `id` is that match's record):

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string | `YYYYMMDD-HHMMSS-N-XXXX`. Same match, same id. |
| `board` | integer | Always `1`. |
| `started_at`, `updated_at` | string | ISO 8601 with offset. |
| `closed` | boolean | Whether the record is closed. `false` for a `match_record` (taken when the match was decided). |
| `tournament` | string | Tournament display name (may be empty). |
| `set_id` | string or null | The loaded set's id; `null` if the match was typed by hand. |
| `phase`, `round` | string | e.g. `Top 8`, `Winners Semi-Final` (may be empty; language is the operator's). |
| `p1`, `p2` | string | Player names (tags). `p1` is always the same person in a record. |
| `game` | string or null | Loaded game's codename. |
| `c1`, `c2` | string | Current character codenames. |
| `score` | `[int, int]` | `[p1, p2]`. Decide the winner from this. |
| `games` | array | `{"c1", "c2", "at"}` for each game **counted in this record** (no winner per game). Scores that were already on a loaded set are not counted, so `len(games)` can be less than the score total. |

```json
{"id": "20261126-215230-1-a3f9", "board": 1,
 "started_at": "2026-11-26T21:52:30+09:00", "updated_at": "2026-11-26T21:58:40+09:00",
 "closed": false, "tournament": "Example Weekly #12", "set_id": "78901234",
 "phase": "Top 8", "round": "Winners Semi-Final", "p1": "PlayerA", "p2": "PlayerB",
 "game": "<codename>", "c1": "<codename>", "c2": "<codename>", "score": [3, 1],
 "games": [{"c1": "<codename>", "c2": "<codename>", "at": "2026-11-26T21:52:30+09:00"}]}
```

**`state`** is the published state. Common paths: `score.1.team.{1,2}.player.1.name`, `score.1.team.{1,2}.score`, `score.1.best_of`, `score.1.phase`, `score.1.match`, `tournamentInfo.displayTournamentName`, `game.codename`. Board 2 and later are `score.2`, ... Keys are not removed while `format` is 1.

**`archive_export`**: `{"job": ..., "clips_dir": ..., "clips": [{"no", "path", "file", "title", "start", "end"}]}` (`start` / `end` in seconds). This is the least shape; fields may be added during the preview.

## 6. Versions and compatibility

| What | Version key | Raised when |
|------|-------------|-------------|
| Worker Protocol | `protocol` (integer array in the manifest) | a removal, a change of meaning, a new required item (not for added events or optional items) |
| Manifest | `manifest` | same (not for new field types or hook events) |
| Input source | `format` per type | same (not for added fields) |

Autona keeps speaking the previous version for at least a year (counted from the first listed third-party plugin). Unknown keys and unknown events are ignored on both sides.

Packaging, the release descriptor `autona-plugin.json` and listing: [distribution.md](distribution.md).

## 7. Where Autona keeps things

Your plugin's folder is `plugins\<id>\` next to `Autona.exe`. (Dev folders: settings, secrets and `data_dir` are under `user_data\plugins\_dev\<id>\`.) Non-secret settings: `user_data\plugins\<id>\config.json`. Secrets: `secrets.bin` (DPAPI). Hook values and history: `hooks.json`. Your own small state: `data_dir`. When the user deletes the plugin, Autona stops its running jobs and removes the plugin folder, `user_data\plugins\<id>\` (settings, consent, hooks) and `secrets.bin` (always). `data_dir` and the job folders are removed only after asking.
