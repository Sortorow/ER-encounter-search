# ER Encounter(ER 遭遇プレイヤー検索ツール)

Eternal Return(エターナルリターン)で、自分と同じ試合にいたプレイヤー(味方・敵)を、ニックネームの一部で探すための Windows 向けのツールです。
公式の Open API から自分の試合と、その参加者を取得して手元の DB に保存します。検索は手元の DB だけで行うので、すぐに結果が出ます。

Eternal Return の開発・運営元とは関係のない、個人が作った非公式のツールです。

## できること

- ニックネームの一部で検索する(全角と半角、大文字と小文字は区別しない)。名前は、その試合のときのものです。
- 見つかった人ごとに、味方だった回数、敵だった回数、最後に会った日時を出す。入力と完全に一致する名前を先頭にする。
- 選んだ人と同じだった試合の一覧を出す: 日時、モード(Normal / Rank)、関係(味方 / 敵)、その人のキャラ、その人のチームの順位、自分の順位、参加形態(ソロ / 2人組 / 3人組)。
- bot は、既定で検索結果から除く(設定で切り替えられる)。
- 試合の履歴(画面だけ): 自分の試合の一覧(日時、モード、自分のキャラ、順位)をモードと期間で絞り込み、選んだ試合の参加者全員(自分を含む)を順位の順に出す。選んだ試合の自分の成績(キル、与えたダメージと受けたダメージ、シールド、回復、CC、RP の増減、武器、装備、特性、戦術スキル、スキルの上げ順など)も、別のタブに出す。検索で見つけた人と同じだった試合から、その試合の参加者全員を開ける。
- 成績(画面だけ): 自分の順位を、自分のキャラ、味方のキャラ、敵のキャラ、時間帯、曜日ごとに集計する(試合数、平均順位、1位率、3位以内率)。一番上に全体の行を出して比べられる。見出しをクリックすると並べ替える。
- 画面(GUI)と CLI の両方で使える。画面は exe にもできる。

## 制限

- API が返す試合は、直近90日分だけです。それより前の試合は、それまでに取得した分だけが残ります。
  定期的に取得してください(最終同期から80日を超えると、画面と CLI の検索で警告が出ます)。
- 対象のモードは Normal と Rank です(Cobalt には対応していません)。
- ゲーム内でニックネームを変えると、変える前の自分の試合は API の一覧に出なくなります。
- API の上限(毎秒1回)を守るため、初回の取得には時間がかかります。試合1件につき約1秒で、450試合なら約9分です。2回目からは、増えた分だけを取得します。
- 自分の成績(キル数、ダメージ、ビルド、RP の増減など)も、試合の一覧から取って保存します。90日より前の試合の成績は、取得できません。
  成績を保存するようになった版で最初に取得するときは、すでにある試合にも成績を埋めるため、一覧を最後まで読みます(試合10件につき約1秒)。

## 必要なもの

- Windows(Windows 11 で動作を確認しています)
- Python 3.14 以上(tkinter を含むもの。python.org のインストーラーなら含まれます)
- Eternal Return の Open API のキー
  - キーは各自で取得します。2026年12月の時点では、Developer Discord で `/portal apply` を実行して申請し、審査に通ると [開発者ポータル](https://developer.eternalreturn.io/) に招待されます。
  - キーは1アカウントに1つで、他人と共有してはいけません(公式の注意事項)。このツールの exe にもキーは含まれないので、使う人がそれぞれ自分のキーを用意します。

## インストール

```text
git clone https://github.com/Sortorow/ER-encounter-search.git
cd ER-encounter-search
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
```

`[dev]` は、テスト(pytest、ruff)と exe 化(PyInstaller)に使うものです。動かすだけなら `-e .` で足ります。

## APIキーの置き場所

次の順に探し、最初に見つかったものを使います。

1. 環境変数 `ER_API_KEY`
2. 設定ファイル(`config.json`)の `api_key_file` に書いたパス
3. `data\private\my_x_api_key.txt`
   - ソースから動かすときは、このリポジトリのフォルダの中です。
   - exe のときは、exe のあるフォルダの中です。

ファイルには、キーだけを書きます(前後の空白と改行は無視します)。
`data/private/` は `.gitignore` に入っています。キーをコミットしないでください。
このツールは、キーの値を画面にも出力にも出しません。設定画面に出るのは、キーが見つかったかどうかと、どこから読んだかだけです。

## 使い方(画面)

```text
.venv\Scripts\python -m er_encounter_search gui
```

1. [設定] を押し、自分のニックネーム(ゲーム内の今の名前を、大文字と小文字も含めて正確に)を入れて保存します。
2. [同期] を押します。初回は時間がかかります。途中で [キャンセル] しても、次に押したときに続きから取得します。取得している間も検索できます。
3. 「プレイヤー検索」のタブの入力欄に、ニックネームの一部を入れると検索します。左の一覧で人を選ぶと、右にその人と同じだった試合が出ます。
   右の試合をダブルクリック(または Enter)すると、「試合の履歴」のタブで、その試合の参加者全員を表示します。
4. 「試合の履歴」のタブでは、自分の試合をモード(既定は Normal と Rank)と期間(既定は直近90日)で絞り込んで一覧にします。試合を選ぶと、参加者全員を順位の順に出します。bot は、設定の「bot を除く」に関係なく、印を付けて出します。
   参加者を取得していない試合(Cobalt、まだ取得していない試合、進行中で保留にした試合、取得に失敗した試合)は、その理由を出します。
   右側は「参加者」と「自分の成績」のタブに分かれています。自分の成績のタブには、その試合の数字(キル、ダメージ、シールド、回復など)とビルドを出します(参加者を取得していない試合でも出します)。API が返す直近90日より前の試合には、成績がありません。
   右のタブは、試合を選び直しても、そのままです。プレイヤー検索のタブから試合を開いたときは、「参加者」のタブになります。
5. 「成績」のタブでは、切り口(自分のキャラ、味方のキャラ、敵のキャラ、時間帯、曜日)を選んで、自分の順位を集計します。モードは Normal と Rank から選びます(Cobalt は数えません)。
   味方のキャラと敵のキャラは、参加者を取得済みの試合だけを数え、bot は設定の「bot を除く」に従います。「5試合以上だけ」を付けると、試合数の少ない行を隠します。
6. 2回目からは、ふだんは [最新の情報を取得] を押します。

| ボタン | 内容 |
| --- | --- |
| 最新の情報を取得 | 前回から増えた試合だけを取得します。ふだんはこちらを使います。削除した試合は取り直しません |
| 同期 | 直近90日分の試合の一覧をすべて読み直し、まだ持っていない試合を取得します。削除した試合も取り直します |
| 設定 | 自分のニックネーム、1秒あたりのリクエスト数(0.1〜1)、対象のモード、bot を除くか、APIキーの状態、データの削除。左下の [ライセンス...] で、このツールと使っているソフトウェアのライセンスを表示します |

- **データの削除**: [設定] の「データの削除」で、「N 日より前の試合」か「すべての試合」を、その参加者と自分の成績ごと削除します。元に戻せません。
  [同期] を押すと直近90日分の試合は取り直せますが、それより前の試合は戻りません。
- 同期とデータの削除は、同時に1つだけ行えます。別のウィンドウや CLI で行っている間は、終わるまで待つよう表示します。

## 使い方(CLI)

`.venv\Scripts\python -m er_encounter_search <コマンド>` で使います。

| コマンド | 内容 |
| --- | --- |
| `config` | 設定を表示する。`--my-nickname <名前>`、`--rate-per-sec <数>`、`--exclude-bots on\|off` で変える |
| `update` | 最新の情報を取得する(画面の [最新の情報を取得] と同じ) |
| `sync` | 同期する(画面の [同期] と同じ) |
| `search <文字列>` | 検索する。1人だけ見つかったら、同じだった試合の一覧も出す。`--limit N`(表示する人数。既定20)、`--games`(全員の試合の一覧を出す)、`--include-bots`(bot も含める) |
| `delete-data` | データを削除する。`--older-than-days N` か `--all` で範囲を選ぶ。`--yes` を付けないと、対象を数えて表示するだけ |
| `gui` | 画面を開く |
| `sync-my-games` | 自分の試合一覧の、新しい分だけを取得する(参加者は取得しない) |

例:

```text
.venv\Scripts\python -m er_encounter_search config --my-nickname 自分の名前
.venv\Scripts\python -m er_encounter_search sync
.venv\Scripts\python -m er_encounter_search search abc
```

## exe にする

```text
.venv\Scripts\python scripts\build_exe.py
```

`dist\ER-encounter-search\` ができます。フォルダごと好きな場所にコピーし、中の `ER-encounter-search.exe` を起動します(画面だけで、CLI は含みません)。

- ビルドの後で、キーのファイル、`data\private`、DB、設定ファイル、`samples` が含まれていないかを検査します。ライセンスの画面に出す文が入っているかも確かめます。
- キーは、exe のフォルダに `data\private\my_x_api_key.txt` を置くか、環境変数 `ER_API_KEY` で渡します。
- 署名していない exe なので、インターネット経由で受け取ったものを起動すると、Windows の警告(SmartScreen)が出ることがあります。ウイルス対策ソフトが誤って検知することもあります。

## 保存するデータ

| 場所 | 内容 |
| --- | --- |
| `%APPDATA%\er_encounter_search\config.json` | 設定 |
| `%APPDATA%\er_encounter_search\encounters.db` | 自分の試合と、その参加者、自分の成績、名前の辞書(キャラクター、アイテム、特性、スキル、熟練度、戦術スキル。ゲームの言語データとゲームデータから作る)(SQLite) |

- DB には、ほかのプレイヤーのニックネームが入ります。人に渡したり、公開したりしないでください。
- ソースから動かすときも exe のときも、同じ場所を使います。使うのをやめるときは、このフォルダを削除してください。
- 新しい版で DB を開くと、DB の形が新しくなり、古い版の exe では開けなくなります。exe は、フォルダごと新しい版に置き換えてください。

## 開発

- テスト: `.venv\Scripts\python -m pytest`(実際の API は呼びません。偽のサーバーと、匿名化したデータ `tests/fixtures/` を使います)
- ライセンスの画面に出す文(`src/er_encounter_search/license_texts/`)は、`.venv\Scripts\python scripts\collect_licenses.py` で集め直します。ライブラリや Python を更新して文が変わると、テストが失敗して知らせます。
- 静的解析と整形: `.venv\Scripts\ruff check .`、`.venv\Scripts\ruff format .`
- 設計と、これまでに決めたこと: [docs/PLAN.md](docs/PLAN.md)
- 試合の履歴と成績の機能(作っているところ)の設計: [docs/PLAN_STATS.md](docs/PLAN_STATS.md)
- Claude Code 向けのルール: [CLAUDE.md](CLAUDE.md)
- `scripts/spike_api.py`、`scripts/spike_l10n.py`、`scripts/spike_stats.py`、`scripts/spike_tactical.py` は、API の確認用です。実際の API を呼び、生の応答を `samples/`(コミットしない)に保存します。

## ライセンス

[MIT License](LICENSE) です。

ただし、`tests/fixtures/` のデータは MIT License の対象外です。これは Eternal Return の Open API の応答を匿名化したものと、ゲームの言語データの一部(`l10n_sample.txt`)で、権利はゲームの運営元にあります。

このツールで API を使うときは、各自のキーで、Open API の利用条件に従ってください。

次のライブラリを使っています。

| ライブラリ | ライセンス | 用途 |
| --- | --- | --- |
| [requests](https://github.com/psf/requests) | Apache-2.0 | API の呼び出しと、言語データのダウンロード |
| [urllib3](https://github.com/urllib3/urllib3) | MIT | requests が使う(通信) |
| [certifi](https://github.com/certifi/python-certifi) | MPL-2.0 | requests が使う(https の証明書の確認) |
| [charset-normalizer](https://github.com/jawah/charset_normalizer) | MIT | requests が使う(文字コードの判定) |
| [idna](https://github.com/kjd/idna) | BSD-3-Clause | requests が使う(国際化ドメイン名) |
| [PyInstaller](https://github.com/pyinstaller/pyinstaller) | GPL-2.0-or-later(例外あり) | exe 化。起動の部分(ブートローダー)が exe に入るが、ライセンスの例外により、作った exe は好きなライセンスで配れる |
| [pytest](https://github.com/pytest-dev/pytest) | MIT | テスト(exe には含まれない) |
| [ruff](https://github.com/astral-sh/ruff) | MIT | 静的解析と整形(exe には含まれない) |

exe には、このほかに Python 本体(PSF License)と、Python に同梱されている部品(画面に使う Tcl/Tk、https の通信に使う OpenSSL など)が入っています。

これらのライセンスは、画面の [設定] → [ライセンス...] で表示できます。中身は次のとおりで、exe のフォルダにも入っています(`_internal\er_encounter_search\license_texts\`)。

- このツールの LICENSE
- 上の表のうち、exe に入るもの(requests から PyInstaller まで)のライセンス文。requests は NOTICE も含めます。certifi は MPL-2.0 なので、ソースの入手先も示します
- Python のライセンス(Python のインストール先にある `LICENSE.txt`。Tcl/Tk・OpenSSL など、同梱の部品の条件も書かれています)と、Python に組み込まれているソフトウェアの一覧のページへのリンク

exe を配るときは、フォルダごと渡せば、これらも一緒に渡ります。
