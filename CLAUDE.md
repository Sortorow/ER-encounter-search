# ER 遭遇プレイヤー検索ツール(ER Encounter)

## 絶対に守ること

- APIキーをコード、ログ、テスト、コミットに含めない。キーは環境変数 ER_API_KEY か data/private/my_x_api_key.txt から読む
- APIキーのファイル data/private/my_x_api_key.txt を読まない・表示しない・編集しない(ファイル操作ツールでも、シェル経由でも)。読むとキーが会話の内容として外部に送られ、会話ログにも残るため。.claude/settings.json の deny 設定でも塞いでいる
- 環境変数 ER_API_KEY の値を表示・出力しない(`echo $env:ER_API_KEY`、環境変数の一覧表示など)。別の用途で必要なため、環境変数は削除できない。存在の確認が必要なら、値を出さない形(`[bool]$env:ER_API_KEY` など)にする
- data/ 配下のそれ以外のファイルとフォルダは、読み書きしてよい。ただし外部(Web検索、外部サービスへの送信など)には出さない
- data/private/ を exe(PyInstaller の datas など)に含めない
- samples/(生のAPIレスポンス)と *.db はコミットしない。tests/fixtures/ には手で作った偽のデータだけを置く(実際の応答は、匿名化しても置かない)
- 単体テストで実際のAPIを呼ばない
- 実際のAPIを呼ぶスクリプトを Claude Code 自身が実行しない。ユーザーが実行する
- レート制限(既定で毎秒1回)を超える実装にしない。並列リクエストは禁止
- userId は一時的な値なので、DBに保存しない

## 開発

- Python 3.15。仮想環境は .venv(`python -m venv .venv` → `.venv\Scripts\python -m pip install -e ".[dev]" -c packaging\constraints-dev.txt`)
- テスト: `.venv\Scripts\python -m pytest`
- 静的解析・整形: `.venv\Scripts\ruff check .` と `.venv\Scripts\ruff format .`
- 型検査: `.venv\Scripts\mypy`
- 各作業の最後に pytest、ruff、mypy を通す
- ライブラリの版は packaging/constraints-exe.txt と constraints-dev.txt に固定してある。上げるときは、そこを書き換えて入れ直し、`scripts\collect_licenses.py` でライセンス文を集め直す
- 命名: 関数は lowerCamelCase、変数は lower_snake_case、定数は UPPER_SNAKE_CASE、クラスは UpperPascalCase、ファイル名は snake_case。テスト関数は `testXxx`。コメントは日本語

## 仕様の参照先

- docs/PLAN.md(実装プラン。実現可能性の調査MDと食い違う場合はこちらを正とする)
- docs/PLAN_STATS.md(試合の履歴と成績の機能の実装プラン。この機能については、PLAN.md と食い違う場合はこちらを正とする)
- 公式 API リファレンス: https://developer.eternalreturn.io/static/media/OpenAPI_EN_20261119.html
