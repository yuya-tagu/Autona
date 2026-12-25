---
id: hivee-stub-ops
title: Hivee のスタブでの配信オペ（開催前・開催中・開催後）
baseline: 672daa17
routes:
  - web/src/SetupPage/
  - web/src/EventPage/
  - web/src/PlayerBrowserPage/
  - web/src/ScorePage/
  - web/src/SettingsPage/
  - web/src/Top8Page/
  - web/src/ResultPage/
  - layout/scoreboard_simple
  - layout/bracket_top8
tags:
  - tournament
  - hivee
  - score
  - top8
  - result
---

# Hivee のスタブでの配信オペ（開催前・開催中・開催後）

Hivee 公開 API v1 のスタブ（`web/e2e/hivee_stub.py`）に架空のイベントを出させ、時期を切り替えながら、大会の設定 → 出場者・台 → 配信追従とスコア → 終わった試合 → TOP 8 → 順位 → 解除までを通す。実イベントを待たずに開催中・開催後の手順（[hivee-stream-ops](hivee-stream-ops.md) の手順 10〜18）を確かめるためのもの。データは固定なので、期待値も固定で書く。

## 前提

- スタブの起動と後片付けは [scenario-run](../../../.claude/skills/scenario-run/SKILL.md) の「Hivee のスタブ」。stdout の `HIVEE_STUB_READY {"url", "event"}` の `url` を `{stub}`、`event` を `{event}`（`5ab5ab00-0000-4000-8000-000000000001`）と呼ぶ。時期は stdin に `phase <時期>` を 1 行書いて切り替える（`HIVEE_STUB_PHASE` が返る）。`score <試合コード> <a> <b>` で、その時期のうちだけ試合のスコアを Hivee で入力したことにできる。キーは要らない（公開イベントとして振る舞う）
- 隔離ヘッドレスを `--game ssbu` 付きで起動して `{url}/web/app/setup` を開く（scenario-run の準備）。大会は未設定、ボードは空
- 大会の URL 欄には `{stub}/events/{event}`（`http://127.0.0.1:<port>/events/...`。この PC の http は Autona が受け付ける）を入れる
- **時期を切り替えたら 5 秒以上待ってから確かめる**。Autona は試合・台・配信キューを 4 秒、順位を 10 秒、大会情報・出場者を 60 秒持つ（`HiveeDataProvider` の `LIVE_SECS` / `STANDINGS_SECS` / `SLOW_SECS`）。出場者のシードなど大会情報側の変化をすぐ見るときは「再取得」する
- 架空のイベントの事実（スタブのデータ。`tests/test_hivee_stub.py` が provider を通して主要な値を pin している。スタブの形は Hivee のソース（`planDoubleElim` / `bracket-sheet.ts`）から取ったもので、本物のスキーマとの照合ではない）:
  - 大会名「Autona スタブ杯 #1」/ イベント名なし / 開催日 2026-12-20（日本時間 14:00〜20:00）/ 場所「東京都千代田区架空町 1-2-3」/ コミュニティのアイコンはオレンジ一色の 128×128 PNG、カバー画像は紺一色の 480×270 PNG
  - 出場者 14 名（架空）: Aster / Birch / Cedar / Dahlia / Elm / Fern / Gorse / Hazel / Iris / Juniper / Kale / Laurel / Maple / Nettle。登録キャラは順に Mario / Fox / Link / Peach / Pikachu / Samus / Kirby / Marth / Ness / Yoshi / Luigi / Zelda / Sheik / Wolf。X は無し
  - プログラム「レート戦」（matchmaking、19 試合）→「決勝トーナメント」（double_elim、レート戦の 1〜8 位 = Aster〜Hazel がシード 1〜8。Hivee が 8 名に作る既定の形 = 勝者側 4 + 敗者側 4 の「Top 8 型」で、勝者側 R1 は無い。10 試合 + グランドファイナルのリセット）。リセットは GF を敗者側（席 b）が取ったときだけ Hivee が作るので、開催後の一覧にだけ出る。`--shape full`（勝者側 R1 から始まる 14 試合 + リセット）でも起動できるが、このシナリオは既定の形で書いてある。配信台は「BST」1 つ（stream）
  - 決勝トーナメントの結果（Hivee のスロット順、a - b。試合コードの勝者側は W2・W3 から始まる）: Winners Semi Final W2-1 Aster 2-0 Dahlia（シード 1 対 4）・W2-2 Birch 0-2 Cedar（同 2 対 3） / Winners Final W3-1 Aster 3-2 Cedar / Losers Round 1 L1-1 Hazel 0-2 Elm（シード 8 対 5）・L1-2 Gorse 2-1 Fern（同 7 対 6） / Losers Quarter Final L2-1 Birch（W2-2 の敗者）2-0 Elm・L2-2 Dahlia（W2-1 の敗者）1-2 Gorse / Losers Semi Final L3-1 Birch 2-1 Gorse / Losers Final L4-1 Cedar 3-1 Birch / Grand Final Aster 2-3 Cedar / **Grand Final Reset あり**: Aster 1-3 Cedar
  - 最終順位: 1 Cedar・2 Aster・3 Birch・4 Gorse・5 Dahlia / Elm・7 Fern / Hazel、9〜14 位はレート戦の順（Iris〜Nettle）
  - 時期: `before`（試合 0）/ `during`（L2-2 Dahlia vs Gorse が BST で 1-0、W3-1 が配信キュー）/ `during2`（L2-2 が 1-1）/ `during3`（L2-2 は 1-2 で終了、W3-1 Aster vs Cedar が BST で 0-0、L3-1 Birch vs Gorse が配信キュー）/ `after`（全試合終了・最終順位確定、BST と配信キューは空）
- [hivee-stream-ops](hivee-stream-ops.md) との対応: 手順 1〜9 が同 1〜9、13〜19 が同 10〜13（配信追従・スコア・オーバーレイ）、21〜25 が同 14〜18（終わった試合・TOP 8・順位）、26 が同 19。10〜12（開催中の出場者のシードと試合一覧）と 20（開催中の TOP 8）はスタブ版で足したもの
- 画面の言語は日本語（この環境の既定）。ラウンド名は Hivee の英語表記のまま出る。入力欄の値は JS で `input.labels[0].innerText` と `value` を読む
- オーバーレイのタブは前面に出してから読む（背面のタブは描画が止まる）

## 手順

| # | 役 | 操作 | 期待結果 |
| --- | --- | --- | --- |
| 1 | 配信オペ | 事前設定のページ（SetupPage）を開く（スタブは `before`） | 「大会」カードの URL 欄が空。API キー欄は出ていない |
| 2 | 配信オペ | 大会の URL 欄に `{stub}/events/{event}` を入れて設定する。トークンは入れない | 読み込み中を経て「読み込み済み」になる。URL 欄にその URL が残り、URL が無効という案内は出ない。任意の「Hivee の API キー」欄が出る（空）。キー欄の補足に送り先の origin（`{stub}`）が出る |
| 3 | 配信オペ | 大会の詳細カードを読む | 大会名「Autona スタブ杯 #1」、イベント名は空、参加者数 14、開催日 2026-12-20、場所「東京都千代田区架空町 1-2-3」。アイコン（オレンジ一色）とバナー（紺一色）が取れる。失敗の表示は出ない |
| 4 | 配信オペ | API キー欄を空のまま「再取得」する | 同じく読み込まれる。失敗の表示は出ない |
| 5 | 配信オペ | 選手リストのページ（PlayerBrowserPage）の「出場選手」タブを開く | 14 行で、名前が前提の 14 名と同じ集合。シードは全員空（「-」）。キャラは登録キャラ |
| 6 | 配信オペ | スコアボードのページ（ScorePage）の 1P の名前欄に「As」と入力する | 候補に Aster が出る。候補は選ばず、入力を消す |
| 7 | 配信オペ | 「トーナメントから試合を取得」を開く | フェーズの選択肢が「すべてのフェーズ」「レート戦」「決勝トーナメント」の 3 つ |
| 8 | 配信オペ | 「配信・台から追う」を開く | 台の一覧が、station の行「BST」と、stream の行「Autona スタブ杯 #1」の 2 行。ダイアログを閉じる |
| 9 | 配信オペ | 「トーナメントから試合を取得」でフェーズを選ぶ | 自動で取得が走り（その間ボタンは無効）、0 件。失敗の表示は出ない |
| 10 | スタブ | `phase during` を書き、事前設定のページで大会を「再取得」する | `HIVEE_STUB_PHASE {"phase": "during"}` が返る。読み込み済みに戻り、参加者数は 14 のまま |
| 11 | 配信オペ | 選手リストの「出場選手」タブを読む | シードが Aster 1・Birch 2・Cedar 3・Dahlia 4・Elm 5・Fern 6・Gorse 7・Hazel 8、ほかの 6 名は空（「-」） |
| 12 | 配信オペ | 「トーナメントから試合を取得」で「決勝トーナメント」を選ぶ。次に終了した試合も表示する。最後に「レート戦」で終了した試合も表示する | 決勝トーナメントの未終了は 3 件（Winners Final Aster vs Cedar・Losers Quarter Final Dahlia vs Gorse・Losers Semi Final Birch vs 空き）。終了も表示すると 8 件（両席とも空の Losers Final と Grand Final は出ない。リセットはまだ無い）。レート戦は 19 件で、ラウンドはすべて「マッチメイキング」。何も反映せずに閉じる |
| 13 | 配信オペ | 設定のページ（SettingsPage）で「スコアボードのセット自動更新を無効化」をオフにする | オフになる（隔離ヘッドレスの既定はオン = 追従の定期取得をしない。デスクトップは起動のたびにオンに戻す） |
| 14 | 配信オペ | スコアボードのページで「配信・台から追う」から台「BST」を追従する | ボードの追従表示が BST を追う表示（「自動更新（ステーション [BST]）」）になる。1P Dahlia（Peach）、2P Gorse（Kirby）、ラウンド「Losers Quarter Final」、フェーズ「決勝トーナメント」、スコア 1-0 |
| 15 | 配信オペ | ボードのスコアを 1P +1 → 入れ替え → 入れ替え（戻す）→ リセットの順に操作する | +1 で 2-0 になり、約 10 秒以内（追従の周期 5 秒＋要求の時間）に 1-0 へ戻る（「スコア自動更新を無効化」がオフなので Hivee のスコアが勝つ）。入れ替えで左右が Gorse 0 - 1 Dahlia になり、その向きのまま保たれる。戻すと Dahlia 1 - 0 Gorse。リセットで 0-0 になり、約 10 秒以内に 1-0 へ戻る。Hivee（スタブ）には何も書き戻さない（`{stub}/_stub/state` の `scores` は空のまま） |
| 16 | スタブ | `phase during2` を書く | 約 10 秒以内にボードが Dahlia 1 - 1 Gorse になる。選手・ラウンドは変わらない |
| 17 | スタブ | `score L2-2 2 1` を書く | 約 10 秒以内にボードが Dahlia 2 - 1 Gorse になる |
| 18 | スタブ | `phase during3` を書く | 約 10 秒以内にボードが配信中の新しい試合に追従する: 1P Aster（Mario）、2P Cedar（Link）、ラウンド「Winners Final」、スコア 0-0。追従が止まったままなら失敗 |
| 19 | 視聴者 | オーバーレイ `{url}/layout/scoreboard_simple/index.html` を別タブで開く | 選手名 Aster / Cedar、ラウンド名 Winners Final、スコア 0-0 がボードと同じ |
| 20 | 配信オペ | TOP 8 のページ（Top8Page）で大会の結果を読み込む | 8 つのスロットが 1 Aster・2 Dahlia（WSF1）、3 Birch・4 Cedar（WSF2）、5 Hazel・6 Elm（LR1A）、7 Gorse・8 Fern（LR1B）。終わった試合は WSF1・WSF2・LR1A・LR1B・LQF1・LQF2 の 6 つで、スコアは手順 23 の表と同じ。残りは未終了 |
| 21 | スタブ | `phase after` を書き、5 秒待つ。スコアボードで「トーナメントから試合を取得」→「決勝トーナメント」で終了した試合も表示し、Losers Final を選んで反映する | 一覧は 11 件（リセットを含む）。ボードが 1P Cedar 3 - 1 Birch 2P、ラウンド「Losers Final」、フェーズ「決勝トーナメント」になる |
| 22 | 配信オペ | TOP 8 のページで大会の結果をもう一度読み込み、読み込みが終わるまで待つ。前に、スコアボードの追従を外す（または 1 分待って Autona の要求の予算を戻す）。さらに `{stub}/_stub/state` の `requests` で `/api/v1/events/{event}/matches` の数を控え、読み込み後に増えていることで matches を読み直したことを確かめる（Autona は予算 = 1 分 50 回を超えると待たずに手元の古い値で答える。そのとき `out/program_state.json` の `top8_import.revision` は増えても古い値のことがある） | 8 つのスロットは手順 20 と同じ 8 名・同じ並び |
| 23 | 配信オペ | TOP 8 の試合のスコア表を読む | 11 試合とも終了で、スコアは TOP 8 の枠の並び（Hivee のスロット順ではない）で: WSF1 Aster 2-0 Dahlia / WSF2 Birch 0-2 Cedar / LR1A Hazel 0-2 Elm / LR1B Gorse 2-1 Fern / WF Aster 3-2 Cedar / LQF1 Elm 0-2 Birch / LQF2 Gorse 2-1 Dahlia / LSF Birch 2-1 Gorse / LF Birch 1-3 Cedar / GF Aster 2-3 Cedar / GF Reset Aster 1-3 Cedar（リセットが有効） |
| 24 | 視聴者 | オーバーレイ `{url}/layout/bracket_top8/index.html` を別タブで開く | 手順 22 の 8 名と手順 23 のスコアが出る |
| 25 | 配信オペ | 結果のページ（ResultPage。8 枠のレイアウト）で大会結果を読み込む | 順位の行が 1 Cedar・2 Aster・3 Birch・4 Gorse・5 Dahlia・5 Elm・7 Fern・7 Hazel（16 枠のレイアウトなら 9 Iris〜14 Nettle が続く）。キャラは各選手の登録キャラ。作成・画像のコピーはデスクトップのみ（オーナー確認） |
| 26 | 配信オペ | 事前設定のページで大会を解除する（確認ダイアログで確定） | 大会の URL 欄が空になり、API キー欄が消える。大会名・参加者数・場所の欄は空になる（開催日は残ってよい） |

開催中に結果を読み込むと、Hivee と同じく敗退済みの選手の順位（`during` なら 5 Elm・7 Fern・7 Hazel、9 位以下はレート戦の順）が入る。勝ち残りの選手は順位が無いので入らない。

デスクトップのみ（オーナー確認）: サムネイル・結果画像の作成、画像のクリップボードコピー、OBS 実機のオーバーレイの見た目。限定公開イベントと API キーの実読み込みはスタブの範囲外。
