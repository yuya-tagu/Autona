# Autona プラグイン

Autona に、第三者が作った「ジョブ」を足す仕組みです。重い処理や、本体には入れない連携（Webhook への投稿など）を、本体とは別の配布・別の更新で追加できます。

> **プレビュー中。** 契約（Worker Protocol 1・マニフェスト 1・入力源の形）は、外部のプラグインが 1 つ掲載されるまで「プレビュー」です。壊す変更をするときは Autona のリリースノート（yuya-tagu/Autona-releases）で知らせます。掲載後は、直前の版を最低 1 年は話し続けます。

- **契約の正本は英語**です: [protocol.md](protocol.md)（ワーカーの契約）・[manifest.md](manifest.md)（`plugin.json`）。このページは日本語の概要と入口です
- 機械可読の正本: [contract_1.json](contract_1.json)・[plugin.schema.json](plugin.schema.json)・[routes_v1.json](routes_v1.json)・入力の見本 [inputs/](inputs/)
- 配布物の作り方（zip・`autona-plugin.json`・掲載）: [distribution.md](distribution.md)（英語）
- 設計の経緯: [ADR-009](../decisions/ADR-009-worker-plugins.md)

## プラグインとは

プラグインは、Autona が**ジョブごとに 1 回だけ起動する別のプログラム**です。

1. 利用者の入力は `request.json` に書かれ、プログラムはそれを読む
2. 進み具合と結果を stdout に JSON の 1 行ずつ（`stage` `progress` `log` `done` `error` ...）で返す
3. 終わったら終了コードで知らせる（0 成功・2 利用者が直せる失敗・130 中止）

常駐サービスや独自のページは作れません。画面は、`plugin.json` に書いたフォームから Autona が描く汎用ページ 1 枚と、既存ページ（リザルト・サムネイル・アーカイブ）の「プラグイン ▾」メニューだけです。

ジョブの起動のしかたは 3 つです。

| 起動 | 誰が | どこから |
|------|------|---------|
| 手動 | 利用者 | 「プラグイン」ページのフォーム |
| アクション | 利用者 | リザルト・サムネイル・アーカイブのページのメニュー |
| フック | Autona（利用者が有効にした契機だけ） | 「試合が決まった」「リザルト画像を保存した」。既定は無効 |

入れる物の目安: 重い依存や解析の負荷がある・本体と更新周期が違う・本体の方針では持たない連携。軽くて全員が使う物は本体に入れます。

## 始め方

雛形のリポジトリを "Use this template" で自分のアカウントに作ります。

| 雛形 | 向いている人 |
|------|-------------|
| [`yuya-tagu/autona-plugin-template-python`](https://github.com/yuya-tagu/autona-plugin-template-python) | Python で書く（PyInstaller の onedir で配布） |
| [`yuya-tagu/autona-plugin-template-go`](https://github.com/yuya-tagu/autona-plugin-template-go) | Go で書く（単一の exe） |

どちらにも、`plugin.json`・ワーカーの雛形・ビルドスクリプト・タグを打つと zip を作る CI と、SDK `autona_plugin.py` の写し（偽ホストの `check` / `run` に使う）が入っています。

SDK は [`sdk/autona_plugin.py`](../../sdk/autona_plugin.py)（MIT・Python の 1 ファイル・標準ライブラリだけ）です。ワーカー側のヘルパー（`describe` への応答・`request.json` の読み込み・イベント・中止の検知・終了コード）と、Autona なしで試す「偽ホスト」を兼ねます。Go など他の言語では、[protocol.md](protocol.md) に沿って書きます（イベントは JSON を 1 行ずつ書くだけです）。

## 開発中のフォルダで試す

1. Autona の「プラグイン」ページを開き、「開発者向け」の「開発者向けの機能を使う」を入れる（確認が出ます）
2. 「開発中のフォルダを追加」で、プラグインのフォルダを選ぶ
3. ハッシュの確認も同意もなしに動きます。一覧に「開発中」と出ます。**自分で書いた物だけ**を足してください

開発中のフォルダは `plugin.json` の `entry` に任意のコマンドを書けます。Python の雛形は開発中の実行用に `["python", "worker.py"]` にしてあるので、毎回ビルドしなくても試せます。Go の雛形は `["bin/hello.exe"]` で、開発中も `python build.py --dev` で exe を作ってから試します（ジョブの cwd はジョブフォルダで、`entry` の 2 語目以降はフォルダ内の「ファイル」だけ絶対パスに直るため、`go run .` は動きません。詳しくは [manifest.md](manifest.md)）。Python の雛形では、ビルドスクリプトが**配布用のフォルダの `plugin.json` だけ** `entry` を exe に書き換えます。導入されるプラグインは、`entry` がフォルダ内の exe でなければなりません。

ジョブのログ（stdout の知らない行と stderr）は、開発中に限らずどのプラグインでもページで見られます。開発中のプラグインは、終わったジョブの `inputs\` が残り、フックの行の「サンプルの入力で試す」が使えます。

### Autona を起動せずに確かめる（偽ホスト）

```bash
python autona_plugin.py check --dev <フォルダ>     # マニフェストの検査・describe・非 ASCII のフォルダでの起動
python autona_plugin.py check <展開した zip の中の <id>/ フォルダ>    # 導入されるフォルダとして検査（entry が exe・パスの長さ・zip の中のエントリ名）
python autona_plugin.py run <フォルダ> <ジョブ> --input image=sample.png --setting k=v
```

`run` は `request.json` を作り、Autona と同じ環境（環境変数の引き算・stdin を開いたまま・ジョブオブジェクト）でワーカーを起動し、イベントと終了判定を表示します。`--cancel-after N` で中止、`--timeout N` で制限時間を試せます。入力の見本は [inputs/](inputs/) にあります。偽ホストは、枠の混み合い（`busy`）・遮断・同意・導入・フックの保留や回数制限は再現しません。

注意: `check` と `run` は**あなたの exe を実際に起動します**。信頼できるフォルダだけに使ってください。

## 配り方

1 プラグイン 1 リポジトリ（公開）にします。雛形の CI が、`v1.0.0` のようなタグを push すると次を作ります。

- `<id>-<版>-windows-x64.zip`（中身は `<id>/` の 1 フォルダだけ。直下に `plugin.json`）
- `autona-plugin.json`（`id` `version` `tag` `protocol` `min_autona` と zip の名前・サイズ・SHA-256）

リリースにこの 2 つが付いていれば、Autona が読めます。対象は「最新のリリース」（下書き・プレリリースは除く）です。`autona-plugin.json` の完全な規則と zip の検査は [distribution.md](distribution.md) を見てください。

- **zip を手で作るときは `Compress-Archive` を使わない。** `\` 区切りの zip になり、導入に失敗します。Python の `zipfile` か 7-Zip を使い、サイズと SHA-256 は `os.path.getsize` と `hashlib.sha256` で出します
- Python のワーカーは PyInstaller の **onedir**。**`--noconsole` / `--windowed` を付けない**（stdout が無くなり、イベントを書けません。Autona は窓を出さずに起動します）。onefile は勧めません
- 同梱物のライセンス表示（ffmpeg など）は作者の責任です
- 導入後の展開先のパスは 259 字以内に収めます（`check` が測ります）

利用者の導入は 3 経路です: 掲載リストから（印「掲載」）・手動の zip（印「手動」。強い警告つき）・開発中のフォルダ（印「開発中」）。

## 掲載の申請

アプリの「探す」に出すには、リストに載せます。

1. 雛形の CI でリリースを作り、zip を展開し、その中の `<id>/` フォルダで `python autona_plugin.py check <フォルダ>` を通す
2. リポジトリの数値 id を調べる: `gh api repos/<owner>/<repo> --jq .id`
3. `yuya-tagu/Autona-releases` に PR を出し、`plugins.json` の `listed` に 1 行足す。PR テンプレートのチェックリストに答える

```json
{"kind": "plugin", "id": "example.webhook-post", "repo": "example/autona-webhook-post", "repo_id": 812345678,
 "author": "example", "summary": {"ja": "画像を Webhook に送る", "en": "Post images to a webhook"}, "listed_at": "2026-12-10"}
```

確認するのは機械的な条件だけです（リポジトリが公開で `repo_id` が一致する・最新のリリースに `autona-plugin.json` と zip がある・LICENSE がある・`id` が既存と重ならない）。**中身の審査はしません**。1 プラグイン 1 回で、版の更新に PR は要りません。掲載は安全の保証ではありません。`taguyan.` で始まる id は公式用の予約です。

更新元は、掲載のときの**リポジトリの数値 id** で固定されます（名前の変更・移管には追従し、別のリポジトリが同じ名前を取っても止まります）。別の配布元から同じ id を入れ直すと「新規の導入」になり、秘密とフックの設定は引き継がれません。

## 守りの線引き（作者向けの要点）

プラグインは、**この PC で利用者と同じ権限で動くプログラム**です。Autona は隔離せず、中身も検査しません。

| 悪意にも効く（起動の前の守り） | 事故・暴走を防ぐ（善意の作者向け） | 作者の申告（強制しない） |
|----|----|----|
| 同意しない物は起動しない | ジョブの寿命（子孫のプロセスも、ジョブオブジェクトで一緒に終わる） | ファイルの範囲（`permissions.files`） |
| 遮断リストの物は起動しない | 軽い枠のメモリ上限・制限時間・優先度 | ネットワークの相手（`permissions.network`） |
| 導入時の SHA-256 とサイズ（壊れていないことの確認。出所の証明ではない） | フックの回数上限・連続失敗での自動無効 | 別のプログラムの起動（`spawn`） |
| 更新元の数値 id の固定 | 環境変数の引き算 | Autona の API を叩くか（`autona_api`） |

作者が守ること:

- 申告（`permissions`）は同意の画面にそのまま出ます。実際の動作と合わせてください。大きく違えば遮断の理由になります
- **秘密（`secret`）や、それを含む URL を、イベント・stderr・ログに出さない。** SDK が伏せるのは、8 文字以上の `AUTONA_SECRET_*` の値と**完全に一致する**文字列だけです（`***` に置き換えます）。URL の一部・切り出した文字列・変換した文字列は伏せられません
- 秘密は環境変数でだけ渡されます。子プロセス（ffmpeg など）にも継がれます
- フックの入力（選手名など）は**信用しない**。スコアボードに書ける相手が決められる値です（選手名に `@everyone` を入れられます）。投稿の前にメンションと記法を無効にします
- 中止は「依頼」です。取り消せない処理（送信）が始まっていたら、終えてから `done` を出して構いません
- 悪意のある動作は遮断の対象です。悪意のある・危険なプラグインは [SECURITY.md](../../SECURITY.md) の方法で Autona へ報告してください。確認のうえ遮断リストで止めます。プラグイン自体の脆弱性は、そのプラグインの作者へ

## 関連

- [protocol.md](protocol.md) — ワーカーの契約（起動・`describe`・`request.json`・イベント・中止・終了判定・環境変数・フック）
- [distribution.md](distribution.md) — zip・`autona-plugin.json` の完全な形と規則・掲載（英語）
- [manifest.md](manifest.md) — `plugin.json`（項目・型・起動のしかたと型の対応・入力源の中身）
- 公式の見本: [`taguyan.webhook`](https://github.com/yuya-tagu/autona-webhook)（Discord / Slack の Webhook 送信。[examples/webhook.plugin.json](examples/webhook.plugin.json)）

---

## English summary

An Autona plugin is a program that Autona starts once per job. It reads a `request.json`, writes JSON Lines events to stdout and exits (0 success, 2 user-fixable failure, 130 cancelled). Plugins add jobs, not pages: Autona draws a generic form from `plugin.json`, plus a "Plugins" menu on the Result, Thumbnail and Archive pages. A job can start manually, from an action, or from an opt-in hook (`match_decided`, `result_image_saved`).

- **Specs (English, authoritative):** [protocol.md](protocol.md) (Worker Protocol 1) and [manifest.md](manifest.md) (`plugin.json`). Machine-readable: [contract_1.json](contract_1.json), [plugin.schema.json](plugin.schema.json). The contract is in preview until the first third-party plugin is listed.
- **Start:** create a repository from `yuya-tagu/autona-plugin-template-python` (PyInstaller onedir) or `yuya-tagu/autona-plugin-template-go` (single exe) with "Use this template". The SDK is the one-file, MIT-licensed [`sdk/autona_plugin.py`](../../sdk/autona_plugin.py).
- **Try:** in Autona's Plugins page turn on the developer switch and add your folder (no hash check or consent; only add what you wrote). `entry` may be any command there (`["python", "worker.py"]`). Or use the fake host: `python autona_plugin.py check [--dev] <folder>` and `run <folder> <job>`.
- **Ship:** push a tag; the template's CI builds the zip, `autona-plugin.json` and the SHA-256. Do not build the zip with `Compress-Archive` (it writes `\` separators). Do not build with `--noconsole`.
- **List:** open a PR on `yuya-tagu/Autona-releases` adding one row to `plugins.json` (`listed`). Only mechanical conditions are checked; the listing is not a safety guarantee.
- **Safety:** plugins run with the user's rights; there is no sandbox. Never print secrets or strings derived from them (the SDK masks only exact values of 8+ characters), and do not trust hook input such as player names.
