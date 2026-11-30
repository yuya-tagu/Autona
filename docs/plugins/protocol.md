# Autona Worker Protocol 1

This is the contract between Autona (the host) and a plugin's worker program. It is the source of truth for authors, in English. Japanese readers: see [README.md](README.md) for an overview.

- Machine-readable source: [contract_1.json](contract_1.json) (events, field types, limits, environment, end table). If this page and the JSON disagree, the JSON and Autona's code win; please open an issue.
- The manifest (`plugin.json`) is described in [manifest.md](manifest.md); packaging and release in [distribution.md](distribution.md).
- Design background: [ADR-009](../decisions/ADR-009-worker-plugins.md) (Japanese).
- The official SDK [`sdk/autona_plugin.py`](../../sdk/autona_plugin.py) (MIT, one file, standard library only) speaks this protocol for you and contains a fake host to test against.

> **Preview.** Protocol 1, manifest 1 and the input formats stay "preview" until the first third-party plugin is listed. A breaking change in that period is announced in Autona's release notes ([yuya-tagu/Autona-releases](https://github.com/yuya-tagu/Autona-releases)). After that, the previous version is spoken for at least one year.

## 1. The model

A plugin is a program that Autona starts **once per job**. It reads a request file, writes JSON Lines events to stdout, and exits. There is no daemon, no socket, no JSON-RPC.

A headless Autona (no window) never runs plugin jobs: every route that starts one needs the desktop window.

Autona does **not** sandbox the program. It runs with the user's own rights. Protection is limited to "not started before consent", "not started when blocked" and resource limits meant for accidents (see [README.md](README.md), section on safety).

## 2. Starting the worker

```
<entry...> describe
<entry...> run <absolute path of request.json>
```

- `entry` is the argv array in `plugin.json`. Nothing else is ever passed: the user's input is in `request.json`, secrets are in environment variables.
- No shell is used. The process is created without a console window (`CREATE_NO_WINDOW`), so do **not** build with `--noconsole` / `--windowed`: stdout must exist.
- Installed plugins: `entry[0]` is an `.exe` inside the plugin folder (relative path, no `..`, no drive, no leading `@`). Dev folders (see README) may use any command on `PATH`, e.g. `["python", "worker.py"]`.
- Working directory: for `run`, the job folder (`<run_id>\`); for `describe`, the plugin folder. Do not rely on the cwd: build paths from `AUTONA_PLUGIN_DIR` and `request.json`.
- Process priority is BELOW_NORMAL; the worker and every descendant are in one Windows job object and end with the job.

Exit codes:

| Code | Meaning |
|------|---------|
| 0 | success |
| 2 | a failure the user can fix (with an `error` event) |
| 130 | cancelled |
| anything else | abnormal (crash) |

## 3. `describe`

```json
{"type": "describe", "protocol": [1], "id": "example.webhook-post", "version": "1.0.0"}
```

- stdin is closed (NUL) and stderr is discarded; stdout carries the answer; exit 0. Priority is NORMAL (BELOW_NORMAL is for `run` only). During an install, the cwd and `AUTONA_PLUGIN_DIR` point at the staging folder `<id>.new`. Time limit 60 seconds (a cold, unsigned onedir exe can be slow under antivirus scanning). Do not import heavy libraries here.
- Autona uses it only as a probe: "does it start, and which protocol does it speak". It is called at install, update and the dev folder's "reload", **after** consent. The result is not cached and it is not called when a page opens.
- The first stdout line that is a JSON object with `"type": "describe"` is the answer; other lines are ignored.
- The plugin is marked unusable (with a reason) when: no such line, no common protocol, `id` or `version` differs from `plugin.json`, non-zero exit, timeout, or it cannot be launched.
- The SDK builds the answer from `plugin.json` (under `AUTONA_PLUGIN_DIR`), so you never type the id and version twice.

## 4. `request.json`

Written by Autona before the start (UTF-8, no BOM). The plugin only reads it.

```json
{
  "protocol": 1,
  "plugin": "taguyan.webhook",
  "job": "post_image",
  "run_id": "20261126-213000-a1b2",
  "trigger": {"kind": "action", "target": "result_image"},
  "locale": "ja",
  "params": {"message": "TOP8 is decided"},
  "settings": {"mention": "none"},
  "inputs": {
    "image": {"kind": "result_image", "format": 1,
              "path": "C:\\...\\20261126-213000-a1b2\\inputs\\image.png",
              "sha256": "9b1c... (64 hex digits)"}
  },
  "out_dir": "C:\\...\\20261126-213000-a1b2\\out",
  "data_dir": "C:\\...\\user_data\\plugins\\taguyan.webhook\\data",
  "host": {"name": "Autona", "version": "2.6.0"}
}
```

| Key | Meaning |
|-----|---------|
| `protocol` | The protocol version in use (an integer). |
| `plugin`, `job` | The plugin id and the job id from `plugin.json`. |
| `run_id` | `YYYYMMDD-HHMMSS-xxxx` (local time). Also the job folder's name. |
| `trigger` | `{"kind": "manual"}`; `{"kind": "action", "target": "result_image" \| "thumbnail_image" \| "archive_export"}`; `{"kind": "hook", "event": "match_decided" \| "result_image_saved", "hook": "<job id>/<event>"}`. |
| `locale` | `ja` or `en`: Autona's display language. |
| `params` | **Every** value-field key of the job (a form value; for a hook, the values the user saved when enabling it). An unfilled optional field is its `default`, else `null`. `{}` when the job has no value fields. A `file` / `folder` field is an absolute path. |
| `settings` | Every non-secret setting key, same rules. Secrets are never here. |
| `inputs` | One entry per input-source field of the job: `{kind, format, path}` (+ `sha256` for images). `path` is absolute, inside the job folder's `inputs\`. An optional source that was not filled is `null`. `{}` when the job has none. File name is `<field key>.<extension>` (a `.jpeg` is written as `.jpg`). The contents are in [manifest.md](manifest.md#input-sources). |
| `out_dir` | Absolute; created by Autona. Write your outputs and temporary files here. |
| `data_dir` | Absolute; a small state folder of your own (e.g. an OAuth refresh token). **Not encrypted.** Two jobs of one plugin can run at once (one per lane), so avoid fighting over files. |
| `host` | `{"name": "Autona", "version": "X.Y.Z"}`. |

All paths in the file are absolute. Unknown keys may be added in future: ignore them.

## 5. Events on stdout

One JSON object per line, UTF-8, flush after every line. Every object has a `type`.

| `type` | Fields | Host behaviour |
|--------|--------|----------------|
| `stage` | `stage` (id), `label` (text), `index`, `count` (integers, 1 or more) | Starts a new stage. The id is not interpreted. |
| `progress` | `stage`, `fraction`, `overall` (0..1), `eta` (seconds) | Numbers only. |
| `log` | `message` (text) | Shows the latest line. |
| `warning` | `message` (text) | Kept on the job (up to 200). |
| `done` | `summary` (text, 500 chars), `artifacts` (up to 50) | Terminal. |
| `error` | `code` (`^[a-z0-9_]{1,64}$`, your own names), `message` (text), `hint` (text) | Terminal. A failure the user can fix. |
| `cancelled` | none | Terminal. |

- **text** is a string or `{"ja": "...", "en": "..."}`. Autona shows the current language, then `en`, then `ja`, then the first value. Long values are truncated for display (message 2,000 chars, hint 1,000, label 200).
- The **last** terminal line wins.
- A line that is not JSON, an unknown `type`, a line over 1 MiB, and everything on stderr go to `worker.log` (10 MiB per job, then dropped). Unknown keys are ignored. The key `id` is reserved for a future two-way protocol and is ignored. An invalid field is dropped but the event is still taken (an `error` whose `code` does not match the pattern becomes `"error"`).
- Write stdout as UTF-8. Autona reads with `errors="replace"`, so mis-encoded text is silently damaged. (Python: `sys.stdout.reconfigure(encoding="utf-8")`; the SDK does it.)
- Use stderr for diagnostics. Users can read `worker.log` from the plugin page.

### Never put secrets in events or stderr

`message`, `hint`, `log`, `summary` and stderr are shown to the user and kept in logs. The SDK replaces the **exact** value of every `AUTONA_SECRET_*` variable of **8 characters or more** with `***` in events and in the traceback it prints. It does **not** mask parts of a secret (for example a URL containing the secret, a token sliced out of it, a Base64 copy), and it does not mask values shorter than 8 characters. Do not print a secret, or any string made from it, to events or stderr.

### Artifacts

```json
{"type": "done", "summary": {"ja": "送った", "en": "Posted"},
 "artifacts": [{"path": "message.txt", "kind": "text", "label": {"ja": "送った本文", "en": "Message"}}]}
```

- `path` is relative to `out_dir`. Autona drops (and adds a warning for) anything outside `out_dir`, symlinks and junctions, hard links, missing files, and files over the limit below. It checks at `done` and again when serving.
- `kind`:

| kind | Limit | Shown as |
|------|-------|----------|
| `text` | 64 KiB | full text with a copy button (never HTML) |
| `image` | 20 MiB, `png` / `jpg` / `jpeg` / `webp` | scaled preview |
| `file`, `json` | none | "open folder" |

- A hook's job folder is deleted when the job ends (except the last failed one), so artifacts of hook runs are not kept; the history keeps `summary`.

## 6. stdin and cancelling

- Autona keeps stdin **open until the job ends**. It writes only `cancel\n` and then closes stdin, when the user cancels, the time limit passes, or Autona shuts down. (On shutdown the grace period is 5 seconds, not 10, before everything still running is killed.) If Autona dies, stdin closes too.
- On a `cancel` line **or** EOF, stop at the next safe point, write `cancelled`, exit 130. Ignore other lines. Read stdin on a separate thread so a cancel is noticed during heavy work (the SDK does this: `check_cancel()` / `wait_cancel()`).
- Cancel is a **request**. If something that cannot be undone (a post) has already started, finish it, write `done` and exit 0. Autona shows it as done with "it had finished before the cancel".
- Before sending the cancel Autona raises the priority back to NORMAL. If the process is still alive after **10 seconds**, the whole job object is killed. Keep network waits to about 8 seconds if you want a final send to complete.
- A time limit (`timeout_seconds` in `plugin.json`) is enforced the same way: `cancel`, then 10 seconds, then kill. A job that ends after the limit is `failed` even if it wrote `done` and exited 0. If the user's cancel came first, the limit no longer applies from then on (only the 10-second grace does), so a send that cannot be taken back may still end `done`.

## 7. How the end is decided

First, two checks:

1. The process could not be launched (e.g. the exe is missing; antivirus may have quarantined it) -> `failed`.
2. Autona's time-limit mark is set -> `failed` (reason `timed_out`), whatever else happened.

Otherwise, from the last terminal line and the exit code:

| Terminal line / exit | 0 | 2 | 130 | other (1, crash) |
|----------------------|---|---|-----|------------------|
| `done` | **done** | failed | cancelled | failed |
| `error` | failed | **error** | cancelled | failed |
| `cancelled` | cancelled | cancelled | **cancelled** | cancelled |
| none | failed* | failed* | cancelled | failed* |

\* `cancelled` instead if a cancel had been requested.

`error` shows `code`, `message` and `hint`. `failed` shows the tail of `worker.log`. A light-lane job whose peak memory reached `memory_mb` is reported as "memory limit".

Rule of thumb: exit 0 + `done`; exit 2 + `error` for things the user can fix (bad settings, bad input); exit 130 + `cancelled`; let anything else crash.

## 8. Environment variables

Autona starts from its own environment and:

- **removes** every variable beginning with `AUTONA_` (including other plugins' `AUTONA_SECRET_*`) and `QT_API`;
- **adds**:

| Variable | Value | When |
|----------|-------|------|
| `PYTHONIOENCODING` | `utf-8` | describe, run |
| `PYINSTALLER_RESET_ENVIRONMENT` | `1` | describe, run |
| `AUTONA_PLUGIN_DIR` | the plugin's folder (absolute) | describe, run |
| `AUTONA_PROTOCOL` | the protocol version used | run |
| `AUTONA_SECRET_<KEY>` | each `secret` setting that is set; `KEY` is the field key in upper case | run |
| `AUTONA_API_URL` | `http://127.0.0.1:<port>/api/v1` | run, only when `permissions.autona_api` is `read` or `write` |

This only keeps values from leaking by accident. It is not a boundary (a plugin can read the user's files and registry). Child processes you start (ffmpeg, ...) inherit these variables, secrets included.

## 9. Job folder

```
<work>\plugins\<id>\<run_id>\       <work> = the archive work folder (default %USERPROFILE%\Videos\Autona)
  request.json  job.json  worker.log
  inputs\    placed by Autona; deleted when the job ends (kept for dev folders)
  out\       your outputs
```

Autona keeps the newest 20 manual / action jobs per plugin. A job still `running` when Autona starts is marked `failed` ("Autona exited"): there is no resume.

## 10. Hooks: what an author should know

A hook starts a job when something happens, without a button press. The full rules are in ADR-009 appendix D; the parts that matter when writing a worker:

- **Off by default.** The user enables each hook (desktop shell only) and confirms its form values; the job runs with those saved values. A headless Autona never runs hooks (or any other plugin job).
- **Events**: `match_decided` (fills a `match_record` input) and `result_image_saved` (fills a `result_image` input).
  - `match_decided` fires for board 1, 1-vs-1, when a score reaches the majority of `best_of` (`best_of // 2 + 1`), after at least one counted game, and stays so for 5 seconds. Once per match record. It needs `best_of` (the board's `score.1.best_of`) to be set. On the desktop it fires when the operator publishes (the "apply" action), not while typing.
  - `result_image_saved` fires once for each saved result image.
- **Light lane only**, with a time limit of `min(timeout_seconds, 30)` seconds, and `memory_mb` at most 512 for a job that has hooks.
- **Rate and failures**: at most 6 starts in 60 seconds (extra ones are skipped); more than 60 in an hour, or 5 failures in a row, disables the hook automatically. `error` and `failed` count as failures; `done` resets the count; `cancelled` does not, and neither does a `failed` caused by "Autona exited". A missing required setting does not start the job and does not count.
- **One pending per hook.** If the light lane is busy, the newest trigger waits (older pending is overwritten, dropped after 10 minutes).
- **Do not trust the input.** Anyone who can write the scoreboard (LAN clients, local tools, overlays) can cause `match_decided` and choose player names. A player name may contain `@everyone`. Neutralize mentions and markup before posting.
- Job folders of hook runs are deleted when they end; the last failed one is kept so the user (and you) can read `request.json` and `worker.log`.
- Dev folders get "try with a sample input" on the hook row, using the files in [inputs/](inputs/).

## 11. Testing without Autona

```
python autona_plugin.py check [--dev] <folder>
python autona_plugin.py run <folder> <job> [--params p.json] [--input key=path] [--setting k=v]
                         [--secret k=v] [--trigger action:<target>|hook:<event>]
                         [--cancel-after N] [--timeout N] [--locale ja|en] [--host-version X.Y.Z] [--work DIR] [--json]

python autona_plugin.py check [--dev] [--source manual] [--host-version X.Y.Z] [--json] <folder>
```

`check --source manual` checks the folder as a hand-installed zip (a `taguyan.` id is refused there); `--host-version` judges `min_autona` against that Autona version; `--work` sets where job folders go; `--json` prints machine-readable output. `check` validates the manifest the way Autona does, runs `describe`, and tries it from a folder with a non-ASCII name. `run` writes a `request.json`, starts your worker like Autona does (environment subtraction, open stdin, job object), reads events with Autona's rules and prints the end state from the table above. Samples are in [inputs/](inputs/) for `match_log`, `match_record`, `state` and `result_image`; there is no sample file for `thumbnail_image` and `archive_export` (see their shapes in [manifest.md](manifest.md#input-sources)). The fake host does not do lanes, blocklist, consent, installing or hook scheduling.
