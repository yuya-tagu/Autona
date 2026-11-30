# Packaging and releasing a plugin

How a plugin reaches users: the release zip, the release descriptor `autona-plugin.json`, and the listing. The templates' CI does all of this on a tag push; read this when you build by hand or when an install is refused. Japanese overview: [README.md](README.md). Related: [manifest.md](manifest.md), [protocol.md](protocol.md).

## 1. The release

- One public GitHub repository per plugin. Tag names are free (`vX.Y.Z` recommended).
- Autona reads the repository's **latest release**: the newest non-draft, non-prerelease release (GitHub's "latest"). Do not mark the real release as a prerelease.
- The release carries two assets: the zip and `autona-plugin.json`.

## 2. `autona-plugin.json` (the release descriptor)

```json
{"autona_plugin": 1, "id": "example.webhook-post", "version": "1.0.0", "tag": "v1.0.0",
 "protocol": [1], "min_autona": "2.4.0",
 "zip": {"name": "example.webhook-post-1.0.0-windows-x64.zip", "size": 48213993, "sha256": "<64 lowercase hex digits>"}}
```

Autona refuses the plugin (`descriptor_invalid`) unless **all** of these hold (checked by `PluginInstaller.CheckDescriptor`):

| Key | Rule |
|-----|------|
| file | UTF-8 JSON object, at most 64 KiB |
| `autona_plugin` | the integer `1` |
| `id` | a valid plugin id (see manifest.md) |
| `version` | `X.Y.Z` |
| `tag` | the release's tag. A string of 1-200 characters with none of `/` `\` `%` `?` `#`, no `..`, no white space, no control character (it is put into a URL) |
| `protocol` | non-empty array of integers |
| `min_autona` | `X.Y.Z` (required) |
| `zip.name` | the asset's file name, same character rules and length as `tag` |
| `zip.size` | integer, greater than 0 and at most 2 GiB: the zip's size in bytes |
| `zip.sha256` | 64 **lowercase** hex digits: the SHA-256 of the whole zip file |

After download Autona also checks that the zip's real size and SHA-256 match, and that the `id` and `version` in `plugin.json` equal the descriptor's. Get the numbers with `os.path.getsize` and `hashlib.sha256`.

## 3. The zip

```
example.webhook-post-1.0.0-windows-x64.zip
└─ example.webhook-post/          <- stripped on install
   ├─ plugin.json                 -> plugins\example.webhook-post\plugin.json
   ├─ LICENSE
   ├─ icon.png
   └─ bin/webhook.exe  (+ _internal/ ...)   -> entry: ["bin/webhook.exe"]
```

- The zip holds **one** top folder named exactly the plugin `id`, with `plugin.json` directly in it. The folder is stripped on install; `entry` is relative to `plugins\<id>\`.
- Checked at install: entry names are ASCII only and use `/` (a zip with `\` is normalized, but do not rely on it); no links (symlinks), no duplicate names, no encrypted entries, no reserved names or paths that escape the folder; at most 2 GiB zipped, 4 GiB expanded and 50,000 entries; the longest installed absolute path must be at most 259 characters (else the user is told to put Autona in a shallower folder); `entry[0]` must be a file in the zip.
- Build it with Python's `zipfile` or 7-Zip. **Do not use `Compress-Archive`** (it writes `\` separators).
- Python workers: PyInstaller **onedir** (`pyinstaller --onedir --name webhook worker.py`), copy the output folder to `bin/`. **No `--noconsole` / `--windowed`** (stdout must exist; Autona starts the worker without a window anyway). Avoid onefile (slow start, antivirus). Go and other compiled languages: a single exe is fine.
- Licensing of bundled things (ffmpeg and the like) is your responsibility. Large duplicated binaries are accepted; the installed size is shown to the user.
- Check the unpacked `<id>/` folder with `python autona_plugin.py check <folder>` (without `--dev`) before you publish.

## 4. Listing (the "Find" tab)

Open a PR on [Autona-releases](https://github.com/yuya-tagu/Autona-releases) adding one row to `plugins.json` under `listed`:

```json
{"kind": "plugin", "id": "example.webhook-post", "repo": "example/autona-webhook-post", "repo_id": 812345678,
 "author": "example", "summary": {"ja": "画像を Webhook に送る", "en": "Post images to a webhook"}, "listed_at": "2026-12-10"}
```

- `repo_id` is the repository's numeric id: `gh api repos/<owner>/<repo> --jq .id`. Autona pins the update source to it (a rename is followed; another repository taking the old name is not).
- Only mechanical conditions are checked, once per plugin: the repository is public and `repo_id` matches, the latest release has a valid `autona-plugin.json` and a downloadable zip, a LICENSE exists, and the `id` is not taken (the author part of an id must not already belong to another author's listing). There is no review of the contents and no review per version. A listing is not a safety guarantee.
- `taguyan.` ids are reserved for the official repository.
- Installing the same id from a different source counts as a **new install**: the user's secrets are cleared, hooks are disabled and consent is asked again.
- Malicious or dangerous plugins are reported through [SECURITY.md](../../SECURITY.md) and stopped with the blocklist (`blocked` in the same `plugins.json`).
