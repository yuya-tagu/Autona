# リリース実行手順書（Runbook）

「新バージョンをリリースして」と依頼されたときに **上から順になぞる** 実行手順。
ビルド方式・アップデーター仕様などの背景知識は [rules/build-and-release.md](rules/build-and-release.md)、
Git 詳細は [git-workflow.md](git-workflow.md)、マシン固有の認証手順・絶対パスは `CLAUDE.local.md`（gitignore 済み）を参照。

## 大原則: 作業ディレクトリ（CWD）の取り扱い

**PowerShell / Bash ツールは呼び出し間で作業ディレクトリが持続する。**
過去のリリースで「`cd web` したまま次のステップを実行 → spec が見つからずビルド失敗」が発生した。

- **各ステップのコマンドは必ず `cd <プロジェクトルート>` から始める**か、
  同一コマンド内で完結させる（例: `cd web; npm run build` は 1 呼び出しに閉じ、次の呼び出しは再度ルートから）
- ステップをまたいで CWD を仮定しない。「前のコマンドでルートにいたはず」を信用しない
- PowerShell 5.1 でネイティブ exe に `2>&1` を付けない（NativeCommandError で偽の失敗になる。stderr は付けなくても取得される）

## 前提条件チェック

- [ ] リリース対象の PR がすべてリモート `main` にマージ済み
- [ ] ローカル `main` が `origin/main` と一致（クリーンな作業ツリー）
- [ ] リリースに含まれる機能の実機確認が完了している（PdM 判断）

## 手順

### 1. ローカル main を最新化

```bash
# CWD: プロジェクトルート
git fetch origin --prune   # 認証手順は CLAUDE.local.md 参照
git merge --ff-only origin/main
git status --short   # クリーンであること
```

### 2. バージョン番号を決めて更新

- 番号は **PdM に確認**する（機能追加ならマイナー、小修正ならパッチが目安）
- `assets/versions.json` の `"program"` を更新（アップデーターはこの値と release タグ `v{version}` を比較する）

```bash
# CWD: プロジェクトルート
git add assets/versions.json
git commit -m "chore(release): バージョンを {X.Y.Z} に更新 ..."   # 日本語・Co-Authored-By 付き
git push origin main:chore/release-v{X.Y.Z}   # 認証手順は CLAUDE.local.md 参照
```

- 続けて `gh pr create` と `gh pr merge <PR番号> --merge --auto`（リスク区分「軽微」。[git-workflow.md](git-workflow.md) の手順 3・4）。**PR マージを待たずに手順 3 以降へ進んでよい**
  （ビルドはローカル main のバージョン更新コミットから行うため）

> 手順 3〜7 は GitHub Actions の「Build Release」（既定では公開しない）でも行える。`main`（か版を上げたブランチ）で起動し、
> artifact `release-windows` の zip を手順 8 に使う。詳細は [rules/build-and-release.md](rules/build-and-release.md) の「CI でのビルドと公開」。

### 3. Web UI をビルド（exe より先。ビルド成果物が exe に同梱される）

```powershell
# 1 呼び出しに閉じる（次の呼び出しは CWD が web/ に残っている前提で書かない）
cd <プロジェクトルート>\web; npm run build
```

### 4. exe をビルド（3〜5 分）

```powershell
# プラグイン掲載の写し（assets/plugins.json）を取得してから固める。無いと手順 7 の検証 8 で止まる
cd <プロジェクトルート>; python scripts/fetch_plugins_listing.py
cd <プロジェクトルート>; pyinstaller packaging/autona.spec --noconfirm
# 最後に "Build complete!" と exit 0 を確認
```

### 5. 成果物をプロジェクト直下へ配置

```powershell
cd <プロジェクトルート>
try { Stop-Process -Name Autona -Force -ErrorAction Stop } catch {}   # 起動中なら終了（_internal がロックされるため）
Remove-Item -Recurse -Force ./_internal -ErrorAction SilentlyContinue
Copy-Item -Recurse dist/Autona/_internal ./_internal
Copy-Item -Force dist/Autona/Autona.exe ./Autona.exe
```

### 6. 同梱バージョンの検証（必須）

versions.json は exe（`_internal/assets/`）に埋め込まれる。**バージョン更新前のビルドを配布する事故**を防ぐ:

```powershell
Get-Content _internal/assets/versions.json -Raw   # "program" が新バージョンであること
```

違っていたら手順 2 のコミットが済んでいるか確認して手順 4 からやり直す。

### 7. release-windows.zip を生成

**事前チェック**: 法務ドキュメント一式（`LICENSE` / `TERMS.md` / `TRADEMARK.md` / `THIRD-PARTY-NOTICES.md` /
`licenses/`）が最新か確認する。特に依存を追加・更新した場合は
`licenses/python-packages.txt`（pip-licenses で生成）と `licenses/npm-packages.txt`
（license-checker で生成）の再生成が必要。**GPL ライセンスの依存が新たに入っていないこと**
（MIT 配布と非両立。ATTRIBUTIONS.md 参照）。

`gen_release.ps1` は `$PSScriptRoot` 基準で CWD 非依存（ルートから `.\scripts\gen_release.ps1` で実行可）。
旧 staging `Autona/` と旧 zip はスクリプト冒頭で自動削除される（`Compress-Archive -Update` の
残留事故はスクリプト側で根絶済み）。zip は .NET ZipArchive で **エントリ名を `/` 区切り**で
生成し、末尾で `scripts/validate_release_zip.ps1` により自己検証する
（`OK: N entries, all '/' separators, runtime trees contain tracked files only, Qt bundle as trimmed (_internal X MiB)` が出ること）。
検証内容は ① 区切り文字 ② **assets/layout/user_data に git 管理外ファイルが混入していないこと**
（テスト大会アイコン等の開発時データ遮断。v1.3.0 差し替えアセットで実際に混入）③ 保存済み state が入っていないこと
④ **Qt の同梱物**（ADR-005 S-final SF-9: WebEngine とそのリンク先の Qt DLL などの必須ファイルがあること・spec が外した QML / debug
リソース / Qt の翻訳 / 日英以外の locale / Git の OpenSSL が無いこと・`_internal` が上限以下）。④ で落ちたら PyInstaller / PySide6 の
更新でフックの集めるものが変わった疑い。`packaging/autona.spec` を直す（zip を手で直さない）。
**`Compress-Archive` に戻してはならない**: PS 5.1 では `\` 区切りエントリになり、インストール済み
ヘルパー apply_update.ps1 が 1 ファイルも展開できず自動更新が無音で不発になる（v1.3.0 で実際に発生）。
**gen_release.ps1 は Windows PowerShell 5.1（`powershell.exe`）で実行する**（Claude Code の PowerShell ツールは PowerShell 7 なので、下のように `powershell.exe -File` で呼ぶ）。
PowerShell 7 で作ると .NET の Deflate 実装が違うため、中身が同じでも zip が約 2% 大きくなる（v2.8.0 で 228.9 MiB。5.1 で作り直すと 224.2 MiB）。
展開と差分ダウンロード（CRC で比べる）には影響しないが、下のサイズ目安と比べられなくなり、全量ダウンロードの利用者の転送量も増える。

```powershell
cd <プロジェクトルート>
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\gen_release.ps1
Remove-Item -Recurse -Force ./Autona -ErrorAction SilentlyContinue   # staging 掃除
"ZIP: {0:N1} MB" -f ((Get-Item release-windows.zip).Length / 1MB)    # 約 224 MiB 前後が正常（v2.5.1〜v2.8.0 の実績 224.1〜224.2 MiB。ADR-005 S-final SF-9 で Qt の同梱物を削減する前の v1.5.1 / v1.6.0 は 282.7 MiB。大きく外れたら同梱物を確認）
```

### 8. リリースノートを作成して publish

日本語ノートを使う場合は `publish_release.ps1` の `-Notes` 引数ではなく
**UTF-8 のノートファイル + `gh release create --notes-file`** を使う（引数渡しは文字化けリスク）。
ノート末尾に `Qt-Build: {qVersion}` マーカーを付ける（`python -c "from qtpy.QtCore import qVersion; print(qVersion())"` で取得。現行 updater は読まないが慣例として残置）。

ノート構成: `Autona v{X.Y.Z}` / 新機能（ユーザー向け日本語） / アップデート時の注意（OBS URL 差し替え等の破壊的変更） / **v1.0.7・v1.1.0 向け手動更新の定型文**（[docs/operations/legacy-manual-update.md](../docs/operations/legacy-manual-update.md) の「運用ルール」から転記。該当世代の問い合わせが絶えるまで毎回載せる） / `Qt-Build:` マーカー。

**publish 直前に zip を必ず再検証する**（手動 `gh release create` は gen_release の自己検証を
経由しないため。過去に「修復した旧 zip」を publish して開発時データ＝テスト大会アイコンを
配布した事故がある。`publish_release.ps1` 経由ならこの検証は自動で走る）:

```powershell
cd <プロジェクトルート>
.\scripts\validate_release_zip.ps1   # OK 行が出ること。throw したらその zip は publish 禁止
```

```bash
# CWD: プロジェクトルート。notes ファイルはスクラッチパッドに UTF-8 で作成しておく
gh release create v{X.Y.Z} release-windows.zip --repo yuya-tagu/Autona-releases --title v{X.Y.Z} --notes-file "{notes のフルパス}" --latest   # 認証手順は CLAUDE.local.md 参照
```

- publish 先は **リリース専用リポ `yuya-tagu/Autona-releases`**（updater が読むのはこちら。ソースリポ `yuya-tagu/Autona` には release を作らない）
- **`--latest` を付ける**（`publish_release.ps1` も付ける）。同じリポにワーカーのリリース（`worker-v*`）があり、updater は `releases/latest` を読む。
  どれを latest にするかを GitHub の判定に任せない
- 同名タグが既にあると失敗する（`gh release create` のエラーに従う）
- **publish すると Discord に自動投稿される**（Autona-releases の `.github/workflows/discord-release-notes.yml`。投稿先は secret `DISCORD_WEBHOOK_UPDATES` の Webhook）。
  ノートの `## Autona vX.Y.Z` 見出し・`>` で始まる旧世代向けの定型文・`Qt-Build:` 行を除いた本文に、リリースページへのリンクを付けて投稿する。
  2000 字を超えると末尾の行から落として「続きはリリースページ」にする。**ノートは Discord に出る前提で利用者向けに書く**（内部事情を書かない）。
  ワーカー（`worker-v*`）・プレリリースは投稿しない。投稿漏れの再投稿・投稿文の確認は Autona-releases の Actions から手動実行（`tag` を指定。`dry_run` 既定 true でサマリーに本文だけ出る）

### 9. 自動更新の E2E 確認（必須）

publish 直後に、**旧バージョンの exe からアプリ内アップデータで新リリースへ実際に更新できる**ことを確認する（実機確認はユーザーが行う）。

- 旧バージョン一式（`Autona.exe` + `_internal/` ほか）を退避コピーしておき、そこから起動 → 更新ダイアログ → 「ダウンロードしてインストール」を実行
- **アプリ終了後、自動で再起動されるまでアプリを手動起動しない**（展開＋robocopy に
  数分かかる。特に OneDrive 配下のインストール先は同期フックで大幅に遅い）。
  v1.2.x 以前の世代には進行中ロック保護が無く、途中起動すると起動時掃除が
  staging を削除して更新が失われる（v1.3.0 E2E で発生。v1.3.1+ は main.py の
  起動ゲートが保護する。今のゲートは何も表示せずに終了し、インストール画面を前面に出すだけ）
- 成功判定: **再起動後にバージョン表記が新版になっていること**（これが最終判定。ログの
  `update complete` だけでは不十分 — v1.3.0 では zip エントリ名が `\` 区切りだったため
  展開 0 件のまま robocopy が exit 0 で「成功」し、`update complete` が記録されつつ
  旧バージョンが再起動された）。加えて `assets/update_log.txt` の末尾に
  `waiting for pid → robocopy ok → update complete` が記録されていること
- `update_log.txt` にヘルパーのログ行が 1 行も増えていない場合、ヘルパー（apply_update.ps1）自体が起動していない（v1.1.0 で踏んだ DETACHED_PROCESS 事故のパターン）
- `update_log.txt` に `robocopy ok` → `update complete` まで出ていて、インストール先も新版に入れ替わっているのに**アプリが再起動しない**（`logs/autona.log` に再起動の時刻の行が 1 行も無い）場合、新しい exe が main.py の起動ゲートでヘルパーの `update_in_progress.lock` を見て黙って終了している（v1.8.1→v2.0.0 E2E で発生。ヘルパーがロックを exe の起動の 1.5 秒後に手放していた）。手動で起動すれば新版で立ち上がる。ヘルパーは新しい zip 側のものが使われるので、修正版ヘルパー（exe の起動の前に `Remove-UpdateLock`）を含むリリースへの更新から直る
- **差分ダウンロードの確認（v1.3.3 実装。効き始めは v1.3.3→v1.3.4 以降**、DL ロジックは
  インストール済み旧版側で走るため）: 差分経路が使われた場合、アプリログに
  `diff download ok: N changed + M reused entries, X of Y MB fetched`、
  `update_log.txt` に `prebuilt staging detected (diff download)` が出る。
  `diff download unavailable/failed ... falling back` が出ても**更新自体は全量DLで
  成功するのが正常**（差分は最適化。失敗モードを増やさないことが受け入れ条件）
- `staging has no Autona.exe after extraction` が記録されている場合、zip のレイアウト異常
  （エントリ名の区切り文字・ルートフォルダ名）。手順 7 の自己検証をすり抜けていないか確認する
- **SF-9（Qt の同梱物の削減）を含む最初のリリース**: 更新後のインストール先の `_internal` に `PySide6/qml/`・
  debug の pak（`PySide6/resources/*.debug.pak`）・`libssl-3-x64.dll` が**残っていない**こと（`_internal` は robocopy `/MIR`
  なので消えるのが正常）。加えて、更新後のアプリで共有ビュー（サイドバーのページ）が描かれ、サムネイルのプレビューが出ること
  （QML を外した QtWebEngine が旧版の上書きでも動くことの確認。v1.5.0 の numpy の教訓と同じく、フル zip の起動では見えない）

背景: 更新時に動くアップデータは**インストール済みの旧バージョン側**のコード。この確認を怠ると、壊れたアップデータを持つ世代が積み重なり、全ユーザーに手動更新を強いることになる（v1.0.7→v1.1.0 で実際に発生）。

### 10. 後始末（ユーザー依頼・確認のうえ実施）

- [ ] `chore/release-v{X.Y.Z}` の PR が自動マージされたことを確認（`gh pr view <PR番号> --json state` が `MERGED`）
- [ ] マージ後にローカル main を再同期（手順 1 と同じ。ブランチはマージ時に自動削除される）
- [ ] リリース URL をユーザーに報告: `https://github.com/yuya-tagu/Autona-releases/releases/tag/v{X.Y.Z}`

## ワーカーのリリース（アーカイブ切り抜き。ADR-006 A7）

アーカイブ切り抜きのワーカー `vodsplit-worker` は Autona の zip に入れず、Autona-releases の別のリリース（タグ `worker-v{X.Y.Z}`）で配る。
Autona のリリースとは別の周期で出してよい（YouTube の仕様変更で yt-dlp が壊れたときなど）。利用者はアーカイブのページのボタンで導入・更新する
（自動更新はしない）。Autona は、下書き・プレリリースでなく、マニフェストの `sets_format` が読めて `min_autona` に届く最新の `worker-v` を選ぶ。

1. **SmashVodSplitter で版を上げる**（`vodsplit/__init__.py` の `__version__` と `pyproject.toml` の `version`。同じ版の配布を差し替えない:
   導入はマニフェストのサイズと SHA-256 で検査するので、同じタグの zip を置き換えると、マニフェストを読んだ後の利用者の導入が失敗する）。
   yt-dlp の修正のためなら `pip install -U yt-dlp yt-dlp-ejs` を先に。`python -m pytest -q tests` が通ること
2. **ビルド**（SmashVodSplitter のルートで。`pip install -e .[dev] pyinstaller` 済みの環境）:

   ```bash
   python packaging/build_worker.py                      # ワーカーが新しい Autona を要る（sets の形式・新しい v1 に頼る）なら --min-autona X.Y.Z
   ```

   `dist/vodsplit-worker-windows.zip`・`dist/vodsplit-worker.json`（マニフェスト）・`dist/ffmpeg-<版>-source.tar.gz`（同梱した FFmpeg の
   ソース）ができる。スクリプトは、固定した LGPL の FFmpeg のビルドとそのソースの tarball を（初回だけ `build/worker/downloads/` に）取ってきて
   SHA-256 を確かめ、ビルドした exe の `version` がソースの版・形式と同じことと、`deno.exe`・`ffmpeg/ffmpeg.exe`・`THIRD-PARTY-NOTICES.md`・
   `licenses/ffmpeg/LICENSE.txt` があり imageio-ffmpeg の GPL の ffmpeg が入っていないことと、**自己診断（`vodsplit-worker.exe version --check`）が
   通ること**を確かめ、zip のエントリ（`/` 区切り・`vodsplit-worker/` の下だけ）を検査する。自己診断が落ちると、動かない部品の名前を出して
   止まる（公開しない）。末尾に出る `check <部品>: ...` の行、マニフェストの `version`・`sets_format`・`min_autona` と zip のサイズ（前の `worker-v` と大きく違わないこと）を確かめる。
   FFmpeg の版を上げるときは `build_worker.py` の `FFMPEG_*`（ビルドの URL とソースの URL、2 つの SHA-256）と `packaging/THIRD-PARTY-NOTICES.md` の版を一緒に変える
3. **`--min-autona` を付けたら、その Autona のリリースを先に publish する**（届かない Autona では選ばれないだけで壊れないが、利用者には
   新しい版が見えない）。sets の形式（`sets_format`）を上げるワーカーは、それを読む Autona（`ArchiveWorker.SUPPORTED_FORMAT`）が出てから
4. **publish**（認証手順は `CLAUDE.local.md`。notes ファイルはスクラッチパッドに UTF-8 で）:

   ```bash
   # CWD: SmashVodSplitter のルート
   gh release create worker-v{X.Y.Z} dist/vodsplit-worker-windows.zip dist/vodsplit-worker.json dist/ffmpeg-n9.0.2-39-g7adfbe40dc-source.tar.gz --repo yuya-tagu/Autona-releases --title "vodsplit-worker {X.Y.Z}" --notes-file "{notes のフルパス}" --latest=false
   gh api repos/yuya-tagu/Autona-releases/releases/latest --jq .tag_name   # v{Autona の版} のままであること
   ```

   - **`--latest=false` を必ず付ける**。Autona のアップデーターは `releases/latest` だけを読む: ワーカーのリリースが latest になると、
     その間 Autona 本体の新しい版がどの Autona にも見えない（updater は `v` + 数字で始まらないタグを無視して「更新なし」と答えるので、
     誤った更新には進まない。v2.0.1 以前の Autona は `worker-v` のタグも版として比べ、`release-windows.zip` の無いリリースを「更新あり」と判定する）。
     誤って latest にしたら、Autona の最新のリリースを `gh release edit v{Autona の版} --repo yuya-tagu/Autona-releases --latest` で戻す
   - アセットは 3 つ（名前を変えない。tarball の名前は `build_worker.py` の `FFMPEG_SOURCE_NAME` で、FFmpeg の版を上げたら変わる）。Autona が使うのは
     zip とマニフェストで、自分のリリースのフォルダ（`releases/download/worker-v{X.Y.Z}/`）のものだけ。FFmpeg のソースの tarball は、
     同梱した LGPL の FFmpeg の対応するソースとして同じリリースに置く（zip を配る間は消さない。`THIRD-PARTY-NOTICES.md` がここを指す）
5. **確認**: Autona（隔離データの `python main.py` か配布版）のアーカイブのページで、配布中の版が新しいものになり、導入・更新ができて、
   ヘッダーのワーカーの版が変わること（ページはリリースの一覧を 10 分ごとにしか読まないので、すぐ見たいときは導入のカードの
   「もう一度確かめる」か `GET /api/v1/archive/worker?refresh=true`）

Autona のリリース（手順 7）の zip に `vodsplit-worker/` が入っていたら `validate_release_zip.ps1` の検査 6 が止める
（入れると、Autona の更新が導入済みのワーカーを上書きする）。Autona の自動更新は `vodsplit-worker/` に触れない（ルートのコピーは削除なし）。

## 過去に踏んだ地雷（再発防止）

| 事故 | 原因 | 対策（本書への反映箇所） |
|------|------|------------------------|
| exe ビルドが「spec not found」で失敗 | 手順 3 の `cd web` が次の呼び出しに持続 | 大原則 + 各手順の `cd` 徹底 |
| versions.json が消えた | 旧 gen_release.ps1 をルートから実行し `..` が親ディレクトリに解決 | スクリプト側で修正済み（`$PSScriptRoot` 基準）。手順 7 に経緯を記載 |
| ネイティブコマンドが偽エラー | PS 5.1 の `2>&1` が stderr を ErrorRecord 化 | 大原則に記載 |
| push が `Repository not found` | アクティブ gh アカウントが書き込み権限のないアカウント | 全 push/fetch/publish で認証手順を適用（`CLAUDE.local.md` 参照。手順 1/2/8） |
| 日本語リリースノートの文字化け | `-Notes` 引数渡し | `--notes-file`（UTF-8）に統一（手順 8） |
| 旧ファイルが zip に残留 | `Compress-Archive -Update` の追記仕様 | gen_release.ps1 冒頭で zip / staging を自動削除（手順 7） |
| v1.0.7→v1.1.0 自動更新が無音で不発 | powershell.exe を `DETACHED_PROCESS` 付きで spawn するとエンジン起動前に exit 0 で即死（`CREATE_NO_WINDOW` は併用時無視） | AutonaUpdater の creationflags から DETACHED_PROCESS を除去 + 自動更新 E2E 確認（手順 9） |
| v1.2.x→v1.3.0 自動更新が無音で不発（「update complete」ログ付きで旧版のまま） | PS 5.1 の `Compress-Archive` が zip エントリ名を `\` 区切りで書くため、`/` 前提のヘルパーが全エントリをスキップ → 空 staging を robocopy が exit 0 で「成功」 | gen_release.ps1 を .NET ZipArchive + `/` 区切り明示 + 自己検証に変更。apply_update.ps1 に区切り正規化と「staging に exe 不在なら fallback」ガードを追加（手順 7・9） |
| 配布物にテスト大会アイコン等の開発時データが残存 | v1.3.0 の区切り文字事故対応で「旧 zip を修復して差し替え」たため、生成時の git 管理ファイル限定ガード（c80fc937）を迂回。旧 zip には一括コピー時代の `layout/logo.png`（テスト大会アイコン）・`layout/custom/`・`assets/rulesets.json` が同梱されていた | `scripts/validate_release_zip.ps1` を新設し、生成時（gen_release）・publish 時（publish_release / 手動 gh の手順 8）の両方で「assets/layout/user_data は git 管理ファイルのみ」を機械検証。**zip は必ず再生成する。修復・手詰めした zip を publish しない** |
| gen_release.ps1 が新規 PowerShell セッションで型エラー | `[ZipArchiveMode]` / `[CompressionLevel]` リテラルの解決に必要な `System.IO.Compression` アセンブリを Add-Type しておらず、PS 5.1 は遷移ロードしない | gen_release.ps1 で両アセンブリを明示 Add-Type（2026-07-16 修正） |
| v1.4.1→v1.5.0 自動更新後に起動不能（`AttributeError: module 'numpy' has no attribute 'array'`。フル zip 展開は正常） | v1.5.0 で PyInstaller excludes に numpy 等を追加したが、ヘルパーの robocopy `/E`（パージなし）が旧 `_internal` のバイナリ残骸ディレクトリを残す → Python が namespace package として import 成功 → deepdiff の `except ImportError` フォールバックが不発 | apply_update.ps1 の robocopy を 2 段化: `_internal` は `/MIR`（リリース 100% 所有・ユーザー資産は install ルート直下のみが前提）、残りは従来どおり `/E` パージなし。`tests/test_apply_update_robocopy.py` が構成を pin（2026-07-30・PR #164）。**教訓: excludes へパッケージを追加したら、必ず「旧版からの自動更新」E2E で確認する（フル zip 起動確認では検出できない）** |
| v1.8.1→v2.0.0 自動更新で新版に入れ替わったのに再起動しない（`update complete` は出る・`logs/autona.log` に新しい行が無い） | ヘルパーが新 exe を `Start-Process` してから 1.5 秒ウィンドウを保ち、その後の `Invoke-Cleanup` で初めて `update_in_progress.lock` を手放していた。温まった exe は約 0.25 秒で main.py の起動ゲートに届き、ロックを見て `sys.exit(0)`。v2.0.0 起因ではない以前からの競合で、差分 DL で exe が温まっていると出やすい | apply_update.ps1 で exe を起動するすべての `Start-Process`（手順 4・`Stop-UpdateAndExit` の戻し）の直前に `Remove-UpdateLock`。`tests/test_apply_update_relaunch.py` が順序と「ロックは robocopy の後まで握る」を pin（2026-11-16。手順 9） |
| `%TEMP%` が 8.3 形式（`C:\Users\RUNNER~1\...`）だと全量ダウンロードからの自動更新が失敗（`update_log.txt` に全項目の `REJECT unsafe entry` と `staging has no Autona.exe`） | ヘルパーの ZIP slip ガードが、`Resolve-Path`（短縮形のまま）で作った staging のパスと、`GetFullPath`（長い名前に展開）で作った項目のパスを比べていた。差分ダウンロードは両側とも `resolve()` なので影響なし | apply_update.ps1 のロック検査の直後に `$Zip` と `$Staging` を、staging を作った直後に `$Staging` をもう一度、長い名前にそろえ（`GetFullPath`。まだ無い staging は短縮形のまま返った）、比べる両側を同じ `$Staging` から作る。`tests/test_apply_update_extract.py` が長いパスと短縮形の両方（前回の `staging` が残っている場合・差分ダウンロード・exe の無い zip も）で本物のヘルパーを動かして pin し、`scripts/smoke_release_zip.ps1` も与えられた `%TEMP%` のまま更新を確かめる（2027-01-02） |
