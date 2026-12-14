# テスト用フィクスチャ

フェーズ0(PLAN.md 2.4節)で実際の API から取得したレスポンスを、`scripts/anonymize_fixture.py` で匿名化したものです。

| ファイル | 元のレスポンス |
|---|---|
| `user_nickname.json` | ニックネーム検索(見つかった場合) |
| `user_nickname_not_found.json` | ニックネーム検索(見つからない場合。本文の `code` が404) |
| `user_games_page1.json`、`user_games_page2.json` | 自分の試合一覧の1ページ目と2ページ目(各10件、新しい順) |
| `game_rank.json` | Rank の試合詳細(24人、8チーム) |
| `game_normal.json` | Normal の試合詳細(21人、7チーム。チーム1が欠番) |
| `l10n_sample.txt` | 言語データ(`/v1/l10n/Japanese` が返す URL のテキスト)から抜き出した16行。下の「言語データ」を参照 |

## 言語データ(`l10n_sample.txt`)

- ゲームの公開データで、プレイヤーの情報は含まないので、匿名化はしていません。
- 2026-12-14 に `scripts/spike_l10n.py` で取得したファイルから、行をそのまま抜き出しています。並び順と改行(CRLF)も元のままで、最後の行に改行がないのも元のままです。
- 入っている行: キャラクター名11件(0、1、11、18、19、30、31、88、92、9998、9999)。番号のない `Character/Name┃実験名`。ほかのキーの行3つ。最後の `--xxxxxxxxxx--`(`┃` のない行)。
- 88(ビヒョン)は、`game_rank.json` の `Player09` のキャラクターです。CLI のテストで、名前の表示を確かめるのに使っています。

## 匿名化の内容

- 残すフィールドを決める方式です。`killer` など、他人の名前が入りうるフィールドは含まれていません。残すフィールドは、スクリプトの `KEEP_ROW_KEYS` を見てください。
- 自分のニックネームは `MyPlayer`、他人は `Player01` からの連番です。同じ人は、すべてのファイルで同じ仮名です。
- `gameId` と `next` は、大小関係を保ったまま 1001 からの連番に置き換えています。実際の試合を API で引けないようにするためです。
- `userId` は仮の値(`anon-user-id-1`)です。
- `startDtm` などのほかの値は、実際の値のままです。

## 作り直す方法

1. ユーザーが `scripts/spike_api.py` を実行して、`samples/` を作る(実際の API を呼ぶ)。
2. `.venv\Scripts\python scripts\anonymize_fixture.py` を実行する。元のニックネーム、`userId`、`gameId` が出力に残っていれば、何も書き出さずに終わる。
3. `pytest` を実行する。`tests/test_fixtures.py` が、フェーズ0で確かめた API の性質(並び順、チーム番号と順位の関係など)を保っているかを調べる。
