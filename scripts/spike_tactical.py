"""戦術スキルの名前の引き方の確認スクリプト(docs/PLAN_STATS.md 9章。S2-3 の前に決めること)。

実際の API を呼ぶので、ユーザーが実行する(Claude Code は実行しない)。

実行:
  .venv\\Scripts\\python scripts\\spike_tactical.py

確かめること:
  試合の行の tacticalSkillGroup(例: 80)と tacticalSkillLevel から、戦術スキルの名前を引く方法。
  公式リファレンス(2026-11-17 版)の 4.9節には「グループの番号は、言語データのスキルのグループの
  番号ではない。スキルのレベルとゲームのモードから対応するスキルを求め、そのスキルの group で
  Skill/Group/Name/{group} を引く」とだけあり、対応が入っている表の名前は書かれていない。

通信は2〜10回(毎秒1回なので、長くても15秒ほど)。どれもゲームの公開データで、自分のアカウントの
情報は使わない:
  - ゲームデータの表の一覧(/v2/data/hash): 1回
  - 表の名前に Tactical を含む表(/v2/data/{表の名前}): 最大6回
  - スキルの表(/v2/data/Skill。一覧にあれば): 1回
  - 言語データ: samples/l10n_Japanese.txt がなければ、URL 1回とダウンロード1回(APIキーは付けない)

自分の DB は、読み取り専用で開く(書き換えない)。

出力:
  - samples/tactical_NN_<ラベル>_httpXXX.json: 受け取った本文(ゲームの公開データ)。
  - samples/tactical_report.json: 確認結果の要約。Claude Code にはこれだけを見せる。
    - ゲームデータの表の名前の一覧
    - Tactical を含む表の、列と型、行の数、行(1つの表で最大 MAX_ROWS_PER_TABLE 行)
    - スキルの表の、列と型、行の数と、Tactical の表に出てくる番号の行だけ
    - 言語データの TacticalSkillSet/Code/Name/{番号} のすべてと、Tactical の表とスキルの表に
      出てくる番号の Skill/Group/Name/{番号}
    - 自分の DB にある、モード、tacticalSkillGroup、tacticalSkillLevel の組ごとの試合の数。
      ほかの成績、日時、試合の番号は出さない。
"""

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import requests

from er_encounter_search.api.client import (
    ErApiClient,
    RequestsTransport,
    Transport,
    TransportResponse,
)
from er_encounter_search.api.errors import ApiError
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.config import (
    ApiKeyNotFoundError,
    getAppRoot,
    getConfigDir,
    getConfigPath,
    loadConfig,
    resolveApiKey,
    resolveDbPath,
)
from er_encounter_search.core.game_names import (
    DownloadSession,
    GameNamesError,
    downloadL10nText,
)

LANGUAGE = "Japanese"
SEPARATOR = "┃"
L10N_FILE_NAME = f"l10n_{LANGUAGE}.txt"
REPORT_FILE_NAME = "tactical_report.json"
# 表の名前として URL に入れてよい形(一覧の値をそのまま URL に入れないため)
TABLE_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
TACTICAL_WORD = "tactical"
MAX_TACTICAL_TABLES = 6
SKILL_TABLE = "Skill"
MAX_ROWS_PER_TABLE = 400
MAX_LINKED_SKILL_ROWS = 200
TACTICAL_NAME_PREFIX = "TacticalSkillSet/Code/Name/"
SKILL_GROUP_NAME_PREFIX = "Skill/Group/Name/"
# 表の一覧の行が辞書のとき、表の名前が入っていそうなキー(形が分からないので順に試す)
NAME_FIELD_CANDIDATES = ("name", "metaType", "tableName", "type", "key")


class RecordingTransport:
    """受け取った本文を、そのまま保存する transport。ヘッダー(APIキー)は保存しない。"""

    def __init__(self, inner: Transport, out_dir: Path):
        self.inner = inner
        self.out_dir = out_dir
        self.label = "unlabeled"
        self.saved_files: list[str] = []
        self.status_counts: Counter[int] = Counter()

    def get(self, url: str, headers: dict[str, str], timeout: float) -> TransportResponse:
        response = self.inner.get(url, headers, timeout)
        self.status_counts[response.status_code] += 1
        index = len(self.saved_files) + 1
        file_name = f"tactical_{index:02d}_{self.label}_http{response.status_code}.json"
        (self.out_dir / file_name).write_text(response.text, encoding="utf-8")
        self.saved_files.append(file_name)
        return response


# ---- 表の読み取り ----


def typeName(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, dict):
        return "dict"
    if isinstance(value, list):
        return "list"
    return type(value).__name__


def describeHashShape(data: Any) -> dict[str, Any]:
    """表の一覧の形(どの形で名前が返るかを後で確かめるため)。"""
    if isinstance(data, dict):
        return {"type": "dict", "size": len(data)}
    if isinstance(data, list):
        first = data[0] if data else None
        shape: dict[str, Any] = {"type": "list", "length": len(data)}
        if isinstance(first, dict):
            shape["first_keys"] = sorted(first)
        else:
            shape["element_type"] = typeName(first)
        return shape
    return {"type": typeName(data)}


def extractTableNames(data: Any) -> list[str]:
    """表の一覧から表の名前を取り出す。URL に入れられない形の名前は捨てる。

    形が分からないので、辞書ならキー、配列なら文字列の要素か、辞書の要素の名前らしいキーを使う。
    """
    names: list[str] = []
    if isinstance(data, dict):
        names = [key for key in data if isinstance(key, str)]
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                for field in NAME_FIELD_CANDIDATES:
                    if isinstance(item.get(field), str):
                        names.append(item[field])
                        break
    return sorted({name for name in names if TABLE_NAME_PATTERN.fullmatch(name) is not None})


def pickTacticalTables(names: Iterable[str]) -> tuple[list[str], list[str]]:
    """名前に Tactical を含む表(大文字と小文字は区別しない)。上限を超えた分は2つ目に返す。"""
    tactical = sorted(name for name in names if TACTICAL_WORD in name.lower())
    return tactical[:MAX_TACTICAL_TABLES], tactical[MAX_TACTICAL_TABLES:]


def tableRows(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get("data")
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def describeColumns(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    """列ごとの値の型。"""
    columns: dict[str, set[str]] = {}
    for row in rows:
        for key, value in row.items():
            columns.setdefault(key, set()).add(typeName(value))
    return {key: sorted(types) for key, types in sorted(columns.items())}


def summarizeTable(
    rows: list[dict[str, Any]], max_rows: int = MAX_ROWS_PER_TABLE
) -> dict[str, Any]:
    return {
        "row_count": len(rows),
        "columns": describeColumns(rows),
        "rows": rows[:max_rows],
        "rows_truncated": len(rows) > max_rows,
    }


def collectInts(value: Any, found: set[int] | None = None, depth: int = 0) -> set[int]:
    """値の中の整数(真偽値は除く)をすべて集める。配列と辞書の中も見る。"""
    found = set() if found is None else found
    if isinstance(value, bool):
        return found
    if isinstance(value, int):
        found.add(value)
    elif depth < 4 and isinstance(value, list):
        for item in value:
            collectInts(item, found, depth + 1)
    elif depth < 4 and isinstance(value, dict):
        for item in value.values():
            collectInts(item, found, depth + 1)
    return found


def linkedSkillRows(skill_rows: list[dict[str, Any]], codes: set[int]) -> list[dict[str, Any]]:
    """スキルの表のうち、code が Tactical の表に出てくる番号の行。"""
    return [row for row in skill_rows if row.get("code") in codes][:MAX_LINKED_SKILL_ROWS]


# ---- 言語データ ----


def readL10nNames(text: str, prefix: str) -> dict[int, str]:
    """言語データの `{prefix}{番号}┃名前` の行を、番号から名前への辞書にする。"""
    names: dict[int, str] = {}
    for line in text.splitlines():
        key, separator, value = line.partition(SEPARATOR)
        if not separator or not key.startswith(prefix):
            continue
        suffix = key[len(prefix) :].strip()
        if re.fullmatch(r"[0-9]+", suffix) is not None:
            names[int(suffix)] = value.strip()
    return names


def summarizeL10n(text: str, codes: set[int]) -> dict[str, Any]:
    tactical_names = readL10nNames(text, TACTICAL_NAME_PREFIX)
    group_names = readL10nNames(text, SKILL_GROUP_NAME_PREFIX)
    return {
        TACTICAL_NAME_PREFIX: {str(code): name for code, name in sorted(tactical_names.items())},
        f"{SKILL_GROUP_NAME_PREFIX}(表に出てくる番号だけ)": {
            str(code): group_names[code] for code in sorted(codes) if code in group_names
        },
    }


# ---- 自分の DB ----


def summarizeOwnGames(db_path: Path) -> dict[str, Any] | str:
    """自分の DB の、モード、tacticalSkillGroup、tacticalSkillLevel の組ごとの試合の数。

    DB は読み取り専用で開く(ない場合に新しく作らないためと、書き換えないため)。
    """
    if not db_path.is_file():
        return "DB がありません"
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as error:
        return f"DB を開けません({type(error).__name__})"
    try:
        rows = conn.execute(
            "SELECT g.matching_mode, s.stats_json FROM my_game_stats s"
            " JOIN my_games g ON g.game_id = s.game_id"
        ).fetchall()
    except sqlite3.Error as error:
        return f"成績を読めません({type(error).__name__})"
    finally:
        conn.close()
    combos: Counter[tuple[Any, Any, Any]] = Counter()
    for mode, stats_json in rows:
        try:
            stats = json.loads(stats_json)
        except ValueError:
            continue
        if isinstance(stats, dict):
            combos[(mode, stats.get("tacticalSkillGroup"), stats.get("tacticalSkillLevel"))] += 1
    return {
        "games_with_stats": len(rows),
        "combinations": [
            {"mode": mode, "group": group, "level": level, "games": count}
            for (mode, group, level), count in sorted(combos.items(), key=lambda item: str(item[0]))
        ],
    }


# ---- 本体 ----


def runSpike(
    client: ErApiClient,
    recorder: RecordingTransport,
    out_dir: Path,
    db_path: Path,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]] = requests.Session,
) -> dict[str, Any]:
    """確認の本体。表の一覧が取れなければ止める。ほかの確認は、1つが失敗しても続ける。"""
    report: dict[str, Any] = {}

    recorder.label = "data_hash"
    try:
        data = client._request("/v2/data/hash").get("data")
    except ApiError as error:
        report["hash"] = {"error": f"{type(error).__name__}: {error}"}
        return report
    table_names = extractTableNames(data)
    tactical_tables, skipped = pickTacticalTables(table_names)
    report["hash"] = {
        "shape": describeHashShape(data),
        "table_names": table_names,
        "tactical_tables": tactical_tables,
        "tactical_tables_skipped": skipped,
    }

    # Tactical を含む表(公開データなので、行をそのまま出す)
    codes: set[int] = set()
    report["tactical_tables"] = {}
    for name in tactical_tables:
        recorder.label = f"data_{name}"
        try:
            rows = tableRows(client._request(f"/v2/data/{name}"))
        except ApiError as error:
            report["tactical_tables"][name] = {"error": f"{type(error).__name__}: {error}"}
            continue
        report["tactical_tables"][name] = summarizeTable(rows)
        codes |= collectInts(rows)

    # スキルの表: Tactical の表に出てくる番号の行だけを出す
    if SKILL_TABLE in table_names:
        recorder.label = f"data_{SKILL_TABLE}"
        try:
            skill_rows = tableRows(client._request(f"/v2/data/{SKILL_TABLE}"))
            linked = linkedSkillRows(skill_rows, codes)
            report["skill_table"] = {
                "row_count": len(skill_rows),
                "columns": describeColumns(skill_rows),
                "linked_rows": linked,
            }
            codes |= collectInts(linked)
        except ApiError as error:
            report["skill_table"] = {"error": f"{type(error).__name__}: {error}"}
    else:
        report["skill_table"] = f"表の一覧に {SKILL_TABLE} がありません"

    # 言語データ: 保存済みのものを使い、なければダウンロードする
    l10n_file = out_dir / L10N_FILE_NAME
    try:
        if l10n_file.is_file():
            text = l10n_file.read_text(encoding="utf-8")
            source = f"保存済みの {L10N_FILE_NAME}"
        else:
            recorder.label = "l10n"
            l10n_path = client.getL10nPath(LANGUAGE)
            # API とは別のセッションで、ヘッダーを付けずにダウンロードする
            with session_factory() as session:
                text = downloadL10nText(l10n_path, session)
            l10n_file.write_text(text, encoding="utf-8")
            source = "ダウンロードした"
        report["l10n"] = {"source": source, **summarizeL10n(text, codes)}
    except (ApiError, GameNamesError) as error:
        report["l10n"] = {"error": f"{type(error).__name__}: {error}"}

    report["own_games"] = summarizeOwnGames(db_path)
    return report


def printSummary(report: dict[str, Any]) -> None:
    """画面には件数だけを出す(行は要約のファイルに入れる)。"""
    hash_part = report.get("hash", {})
    if "error" in hash_part:
        print(f"表の一覧を取得できませんでした: {hash_part['error']}")
        return
    print(f"ゲームデータの表: {len(hash_part.get('table_names', []))} 個")
    print(f"Tactical を含む表: {', '.join(hash_part.get('tactical_tables', [])) or 'なし'}")
    for name, table in report.get("tactical_tables", {}).items():
        print(f"  {name}: {table.get('row_count', table.get('error'))}")
    skill = report.get("skill_table")
    if isinstance(skill, dict) and "row_count" in skill:
        print(
            f"{SKILL_TABLE} の表: {skill['row_count']} 行(関係する行 {len(skill['linked_rows'])})"
        )
    else:
        print(f"{SKILL_TABLE} の表: {skill if isinstance(skill, str) else skill.get('error')}")
    own = report.get("own_games")
    if isinstance(own, dict):
        print(f"自分の DB: 成績がある試合 {own['games_with_stats']} 件")
    else:
        print(f"自分の DB: {own}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="戦術スキルの名前の引き方の確認(実際の API を呼ぶ)"
    )
    parser.add_argument(
        "--out", type=Path, default=getAppRoot() / "samples", help="保存先(既定: samples/)"
    )
    args = parser.parse_args()

    config = loadConfig(getConfigPath())
    try:
        key = resolveApiKey(config)
    except ApiKeyNotFoundError as error:
        print(error)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)

    recorder = RecordingTransport(RequestsTransport(), args.out)
    client = ErApiClient(key.value, TokenBucket(rate_per_sec=config.rate_per_sec), recorder)

    print(f"APIキー: {key.source}")
    print(f"保存先: {args.out}")
    report = runSpike(client, recorder, args.out, resolveDbPath(config, getConfigDir()))
    report["requests"] = {
        "count": sum(recorder.status_counts.values()),
        "http_status_counts": {str(code): n for code, n in sorted(recorder.status_counts.items())},
        "saved_files": recorder.saved_files,
    }
    report_path = args.out / REPORT_FILE_NAME
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    printSummary(report)
    print(f"API の呼び出し: {report['requests']['count']} 回")
    print(f"要約を保存しました: {report_path}")
    return 1 if "error" in report.get("hash", {}) else 0


if __name__ == "__main__":
    sys.exit(main())
