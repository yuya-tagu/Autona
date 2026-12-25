---
id: startgg-stream-ops
title: start.gg の大会での配信オペ
baseline: 30e0090d
routes:
  - web/src/SetupPage/
  - web/src/EventPage/
  - web/src/PlayerBrowserPage/
  - web/src/ScorePage/
  - web/src/Top8Page/
  - web/src/StatsPage/
  - web/src/ResultPage/
  - web/src/StreamPage/
  - layout/scoreboard_simple
  - layout/bracket_top8
tags:
  - tournament
  - startgg
  - score
  - top8
  - stats
  - result
  - stream
---

# start.gg の大会での配信オペ

終了済みの start.gg の大会を設定し、選手・試合をボードに反映してスコアを操作し、TOP 8・統計・結果・配信タイトルを読んで、大会を解除するまでを通す。

## 前提

- 対象: https://www.start.gg/tournament/shibuya-g-g-smash-weekly-92/event/singles（Shibuya G.G.Smash Weekly 92 / Singles）。終了済みで、28 名・フェーズ 1 つ（`singles`、ダブルエリミ・プール 1 つ）・55 試合（全て終了）。**試合も順位も変わらない**ので、期待値は固定してよい
- 大会の事実（start.gg の公開 GraphQL で確認済み）:
  - 大会名 Shibuya G.G.Smash Weekly 92 / イベント名 Singles / 参加者 28 / 開催日 2026-12-10（日本時間。イベント開始 19:30）/ ゲーム Super Smash Bros. Ultimate
  - **ラウンド名は start.gg の表記ではなく Autona の TOP-N 表記**（ハイフンなし）。この大会の試合数: Winners TOP28 が 12、Winners TOP24 が 8、Winners Quarter Final が 4、Winners Semi Final が 2、Winners Final が 1、Losers TOP28 が 4、Losers TOP24 が 8、Losers TOP16 が 4、Losers TOP12 が 4、Losers TOP8 が 2、Losers Quarter Final が 2、Losers Semi Final が 1、Losers Final が 1、Grand Final が 1、Grand Final Reset が 1（計 55）。画面の言語が日本語でもラウンド名は英語表記
  - Grand Final は 1-2（Winners 側から来た選手が 1、Losers 側から来た選手が 2）、Grand Final Reset は 2-0（Grand Final の勝者が勝つ）。最終順位の 1 位は Grand Final Reset の勝者
  - 最終順位: 1・2・3・4 位が 1 人ずつ、5 位が 2 人、7 位が 2 人、9 位以下は同順位が続く
  - 使用キャラの記録がある試合は 13 試合だけ（Grand Final と Reset には無い）。例: Losers TOP12（start.gg の Losers Round 4）のうち、1P 側が 2-0 で勝った試合は、1P 側が Joker、2P 側が Lucas
  - TOP 8 の 11 試合のスコア（start.gg のスロット順）: Winners Semi Final が 1-2 と 2-1、Winners Final が 0-3、Losers TOP8（start.gg の Losers Round 5）が 2-1 と 1-2、Losers Quarter Final が 2-1 と 0-2、Losers Semi Final が 2-0、Losers Final が 1-2、Grand Final が 1-2、Grand Final Reset が 2-0
- 隔離ヘッドレスを `--game ssbu` 付きで起動する（[scenario-run](../../../.claude/skills/scenario-run/SKILL.md)）。**開発者の `user_data/games/ssbu` が入っていること**（無いとゲームの自動選択とキャラが確かめられない）。大会は未設定、ボードは空
- 画面の言語は日本語（この環境の既定）。文言に依存せず、目的で確かめる。入力欄の値は innerText に出ないので、JS で `input.labels[0].innerText` と `value` を読む
- ネットワークが要る。start.gg の読み込みは数秒〜数十秒かかる
- 手順 18 の TOP 8 のスコアは、start.gg のスロット順（左右の割り当ては画面側が決める）と合っていればよい。左右が逆でも勝者・敗者・スコアの組が合えば合格。試合のラベル（WSF / WF / LR1 など）は Top 8 ページの表記に従う
- オーバーレイのタブは**前面に出してから読む**（背面のタブは描画が止まり、選手名・スコアが空のままになる）
- 内蔵ブラウザのペインが画面に出ていない（セッションがウィンドウに表示されていない）と、前面のタブでも背面扱いになり、オーバーレイのアニメーションが間引かれて描画が十数秒遅れる。そのときは反映の速さを、オーバーレイの `window.tshSocket` に `program_state_update` が届いた時刻で確かめる（描画の遅れは失敗に数えない）

## 手順

| # | 役 | 操作 | 期待結果 |
| --- | --- | --- | --- |
| 1 | 配信オペ | 事前設定のページ（SetupPage）を開く | 大会 / 大会の詳細 / 対戦形式 / 大会カラー / アイコン・バナーのカードが上から出て、その下に「配信チャンネル」の見出しと配信先などのカードが出る。大会の URL 欄は空 |
| 2 | 配信オペ | 大会の URL 欄にイベント URL を貼って設定する | 状態が読み込み中を経て「読み込み済み」の表示になる。URL 欄にイベント URL が残る |
| 3 | 配信オペ | 大会の詳細カードを読む | 大会名「Shibuya G.G.Smash Weekly 92」・イベント名「Singles」・参加者数 28・日付 2026-12-10 が入る |
| 4 | 配信オペ | ゲームの欄を読む | Super Smash Bros. Ultimate（日本語の表示は「スマブラSP」）が選ばれている（ゲームを手で選び直さなくてよい） |
| 5 | 配信オペ | 大会のアイコン・バナーのカードを読む | 取得中の表示を経て、start.gg のバナー（無ければ既定のバナー）が出る。失敗の表示は出ない |
| 6 | 配信オペ | 選手リストのページ（PlayerBrowserPage）の「出場選手」タブを開く | 行が 28 件。シード順（1〜28）に並び、各行にスポンサー・ハンドルネーム・国が出る |
| 7 | 配信オペ | スコアボードのページ（ScorePage）で、1P の名前欄に、選手リストの 1 行目（シード 1）の名前の先頭 2 文字を入力する | 名前の候補にシード 1 の選手が出る（大会の出場者が候補に入っている）。候補は選ばず、入力を消して空に戻す |
| 8 | 配信オペ | 「トーナメントから試合を取得」を開き、「完了したセットを表示」をオンにしてから、フェーズ `singles` を選んで最新の試合を取得する（終了済みの大会なので、オンにしないと 0 件） | 進行表示の後「55 件」と出る。フェーズが 1 つしか無いので、フェーズ欄の既定が `singles` になっていてもよい |
| 9 | 配信オペ | ラウンドで Grand Final を絞り込む | Grand Final と Grand Final Reset の 2 件が出る |
| 10 | 配信オペ | Grand Final の試合を選んで OK し、ボード 1 に反映する | 1P・2P に Grand Final の 2 人の選手名が入る。ラウンドが Grand Final、スコアが 1-2。1P が Winners 側から来た選手で、2P が 1 位の選手。**Best Of は 0（空）**（オフライン大会では start.gg の Best Of を使わない仕様）。2P（Losers 側）に LOSERS の印が付く。ダイアログは閉じる。キャラは空（この試合には記録が無い） |
| 11 | 配信オペ | 1P の「+1」を押し、「−1」で戻す | スコアが 2-2 になり、戻すと 1-2 になる |
| 12 | 配信オペ | 左右の入れ替え（Swap teams）を押す | 1P と 2P の選手名・スコア・LOSERS の印が一緒に入れ替わる（1P が 1 位の選手・スコア 2・LOSERS の印、2P がもう一方・スコア 1）。ラウンドは変わらない |
| 13 | 配信オペ | スコアのリセット（Reset scores）を押す | 両方のスコアが 0 になり、選手名・ラウンドは残る |
| 14 | 視聴者 | オーバーレイ `{url}/layout/scoreboard_simple/index.html` を別タブで開いて**前面に出し**、ボードのページで 1P に「+1」を 1 回押す | オーバーレイの選手名・ラウンド名が手順 13 のボード（入れ替え後）と同じ。1P の名前に「(L)」が付く。スコアが 1 と 0（押した分が数秒以内に反映される）。ボードに戻して「Reset scores」で 0-0 にしておく |
| 15 | 配信オペ | 入れ替えを元に戻す（Swap teams をもう一度）。入れ替えはボードに残り、次の試合の読み込みにも引き継がれるので、戻さないと次の試合の 1P が 2P 側に入る | 1P が Winners 側から来た選手、2P が 1 位の選手に戻る |
| 16 | 配信オペ | 試合選択で、ラウンドが Losers TOP12 の試合のうち、1P 側が 2-0 で勝った試合を反映する。試合選択の一覧にはスコアもキャラも出ないので、Losers TOP12 の試合（4 件）を順に反映して、スコアが 2-0 になる試合を探す | 反映した試合はどれもラウンドが Losers TOP12。2-0 の試合で、1P のキャラが Joker、2P のキャラが Lucas になる（日本語の表示はジョーカー・リュカ） |
| 17 | 配信オペ | TOP 8 のページ（Top8Page）で、大会の結果を読み込む | 読み込み中の表示の後、8 つのスロットに最終 8 名が入る（スロット 1〜4 が Winners スタート、5〜8 が Losers スタート）。名前欄が全て埋まり、TBD は出ない。start.gg の順位 1〜8 位（5 位・7 位が 2 人ずつ）の選手が全員いる |
| 18 | 配信オペ | 試合のスコア表を読む | 11 試合のスコアが前提の表のとおりに入る。GF リセットが有効（成立している） |
| 19 | 視聴者 | オーバーレイ `{url}/layout/bracket_top8/index.html` を別タブで開いて前面に出す | 手順 17 の 8 名の名前と手順 18 のスコアが出る。Grand Final と Grand Final Reset の勝者の枠に 1 位の選手が入り、勝者として強調される（このデザインに優勝者だけの枠は無い） |
| 20 | 配信オペ | 統計のページ（StatsPage）の「この大会の試合」タブで、start.gg から試合一覧を取得する | 進行表示の後「55 試合」と出る。取得に失敗した件は 0（失敗の表示が無い）。ラウンドの列はスコアボードの試合選択と同じ TOP-N 表記で、ラウンドごとの件数が前提の試合数と一致する（例: Losers TOP12 が 4 件、Grand Final と Grand Final Reset が 1 件ずつ）。start.gg の表記（Losers Round 4・Winners Quarter-Final など）は出ない |
| 21 | 配信オペ | 試合一覧を、ラウンドで「Grand Final Reset」と絞り込む | 1 行だけ残り、スコアが 2-0。勝者が 1 位の選手 |
| 22 | 配信オペ | 結果のページ（ResultPage）で、大会結果を読み込む | 読み込み完了の表示が出る。順位の行に 1・2・3・4・5・5・7・7 位が入り、1 位が Grand Final の勝者と同じ選手。各行に名前が入り、所属タグは選手リストで所属タグがある選手だけに入る（選手リストと同じ）（作成・画像のコピーはデスクトップのみ（オーナー確認）） |
| 23 | 配信オペ | 事前設定のページの配信チャンネルのカード（StreamPage）の配信タイトルを読む | 空でなく、大会名「Shibuya G.G.Smash Weekly 92」を含むタイトルが自動生成されている（自動生成の注記が出る） |
| 24 | 配信オペ | 事前設定のページの大会カードで大会を解除する（確認ダイアログで確定） | 大会の URL 欄が空になり、ゲームの欄が「選択なし」になる。大会名・イベント名・参加者数などの欄は空になる。**開催日の欄は残ってよい** |
| 25 | 配信オペ | 選手リストのページの「出場選手」タブを開く | 行数は期待しない（大会が無いときは選手 DB 全体を出す仕様で、隔離環境では DB が 28 名なので解除後も 28 行のまま。解除したことは区別できない） |

デスクトップのみ（オーナー確認）: サムネイル・結果画像の作成、画像のクリップボードコピー、X 投稿、OBS 実機のオーバーレイの見た目。
