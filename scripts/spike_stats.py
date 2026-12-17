"""試合の履歴と成績の機能の確認スクリプト(docs/PLAN_STATS.md 4.1節、S2-0)。

実際の API を呼ぶので、ユーザーが実行する(Claude Code は実行しない)。

実行:
  .venv\\Scripts\\python scripts\\spike_stats.py

通信は6〜15回(毎秒1回なので、長くても20秒ほど):
  - 自分の userId: 1回
  - 自分の試合一覧: 1〜10ページ(Normal と Rank の行がそろうまで。最大10ページ)
  - ゲームデータの Season: 1回
  - 自分のランク: 1回
  - 言語データの URL: 1回と、そのダウンロード1回(APIキーは付けない)

出力:
  - samples/NN_<ラベル>_httpXXX.json: 受け取った本文を、そのまま保存したもの。
    試合一覧は自分の行だけだが、古いフィールド(killer など)に他人の名前が入りうるので、
    コミット・共有しないこと(samples/ は gitignore 済み)。
  - samples/l10n_Japanese.txt: 言語データ(ゲームの公開データ)。
  - samples/stats_report.json: 確認結果の要約。画面にも同じ内容を出す。
    Claude Code にはこれだけを見せる。
    自分の試合一覧の値は、次の決まりで出す(他人の名前や識別子を出さないため)。
      - 数値、真偽値、null と、数値だけの辞書(キーが数字)・配列は、値を出す。
      - 文字列は、値を出さない(長さだけ)。
      - killer、userNum、userId を名前に含むキーと、gameId は、値を出さない
        (gameId があれば、その試合の参加者全員を API で引けるため)。
      - それ以外の辞書と配列は、形(大きさ、キーの種類、値の型)だけを出す。
      - killDetails と deathDetails(文字列)は、長さの代わりに、文字を伏せた形を出す
        (string_formats)。文字の並び(英字、かな、記号など)は A 1文字に、数字は1桁ずつ 9 にする。
        名前は長さも出ない。数字の桁数は残す(キャラの番号か、もっと長い識別子かを見分けるため)。
        JSON として読めれば、その形と値の合計も出す(合計が playerKill、playerDeaths と同じなら、
        回数を数えた値だと分かる)。
"""

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import requests

from er_encounter_search.api.client import (
    ErApiClient,
    RequestsTransport,
    Transport,
    TransportResponse,
)
from er_encounter_search.api.errors import ApiError, ApiNotFoundError
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.config import (
    ApiKeyNotFoundError,
    getAppRoot,
    getConfigPath,
    loadConfig,
    resolveApiKey,
)
from er_encounter_search.core.character_names import (
    CharacterNamesError,
    DownloadSession,
    downloadL10nText,
)

MODE_NORMAL = 2
MODE_RANK = 3
# Rank は3人のチームのモード(公式リファレンスの MatchingTeamMode)
TEAM_MODE_SQUAD = 3
# 1回目の実行(2026-12-17)では、3ページ(30試合)に Rank の行がなかったので増やした
MAX_LIST_PAGES = 10
LANGUAGE = "Japanese"
SEPARATOR = "┃"
# 他人の名前や識別子が入りうるキー。値は出さない
SENSITIVE_KEY_PATTERN = re.compile(r"killer|usernum|userid", re.IGNORECASE)
# 値を出さないキー。gameId があれば、その試合の参加者全員を API で引けるため
# (フィクスチャでも置き換えている。tests/fixtures/README.md)
HIDDEN_KEYS = frozenset({"gameId"})
DIGITS_PATTERN = re.compile(r"-?[0-9]+")
# 中身の形を確かめる文字列のキーと、比べる回数のキー(docs/PLAN_STATS.md 9章)
FORMAT_KEYS = {"killDetails": "playerKill", "deathDetails": "playerDeaths"}
FORMAT_EXAMPLES = 5
# 文字を伏せるときに、そのまま残す記号(JSON などの区切りを見るため)。名前に入りうる「_」などは
# 残さない
STRUCTURE_CHARS = frozenset('{}[]():;,."=+-/| \t\r\n')
# ランクの値と思われるキー(Rank の行で、全行の値を並べる)
RANK_KEY_PATTERN = re.compile(r"mmr|gambit", re.IGNORECASE)
# 言語データで、例の行を出すキーの先頭(大文字と小文字は区別しない)
L10N_EXAMPLE_WORDS = (
    "item",
    "trait",
    "skill",
    "weapon",
    "mastery",
    "season",
    "tactical",
    "infusion",
    "character",
)
L10N_PREFIX_LIMIT = 120
L10N_EXAMPLE_PREFIX_LIMIT = 60
L10N_EXAMPLES_PER_PREFIX = 3
L10N_KEYS_PER_CODE = 6
EXAMPLE_MAX_CHARS = 60


class RecordingTransport:
    """受け取った本文を、そのまま samples/ に保存する transport。ヘッダー(APIキー)は保存しない。"""

    def __init__(self, inner: Transport, out_dir: Path):
        self.inner = inner
        self.out_dir = out_dir
        self.label = "unlabeled"
        self.saved_files: list[str] = []
        self.status_counts: Counter[int] = Counter()
        self.last_text = ""

    def get(self, url: str, headers: dict[str, str], timeout: float) -> TransportResponse:
        response = self.inner.get(url, headers, timeout)
        self.status_counts[response.status_code] += 1
        index = len(self.saved_files) + 1
        file_name = f"{index:02d}_{self.label}_http{response.status_code}.json"
        (self.out_dir / file_name).write_text(response.text, encoding="utf-8")
        self.saved_files.append(file_name)
        self.last_text = response.text
        return response

    def lastBody(self) -> dict[str, Any]:
        try:
            body = json.loads(self.last_text)
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}


# ---- 値の出し方 ----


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


def isNumericStructure(value: Any, depth: int = 0) -> bool:
    """数値、真偽値、null と、それだけでできた配列・辞書(キーが数字)なら True。"""
    if value is None or isinstance(value, (bool, int, float)):
        return True
    if depth >= 3:
        return False
    if isinstance(value, list):
        return all(isNumericStructure(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and DIGITS_PATTERN.fullmatch(key) is not None for key in value
        ) and all(isNumericStructure(item, depth + 1) for item in value.values())
    return False


def describeShape(value: Any) -> dict[str, Any]:
    """辞書と配列の形だけを表す(キーや要素の値は出さない)。"""
    if isinstance(value, dict):
        key_kinds = sorted(
            {
                "digits" if DIGITS_PATTERN.fullmatch(str(key)) is not None else "other"
                for key in value
            }
        )
        return {
            "type": "dict",
            "size": len(value),
            "key_kinds": key_kinds,
            "value_types": sorted({typeName(item) for item in value.values()}),
        }
    if isinstance(value, list):
        return {
            "type": "list",
            "length": len(value),
            "element_types": sorted({typeName(item) for item in value}),
        }
    return {"type": typeName(value)}


def describeValue(key: str, value: Any) -> Any:
    """自分の行の値を、要約に出せる形にする(モジュールの説明の決まりに従う)。"""
    if key in HIDDEN_KEYS or SENSITIVE_KEY_PATTERN.search(key):
        return f"<値は出さない: {typeName(value)}>"
    if key in FORMAT_KEYS and isinstance(value, str):
        # 長さを出すと、伏せた形(string_formats)と合わせて、名前の長さが分かってしまう
        return "<文字列: 形は string_formats に出す>"
    if isinstance(value, str):
        return f"<文字列: {len(value)} 文字>"
    if isNumericStructure(value):
        return value
    return describeShape(value)


def maskText(text: str) -> str:
    """文字を伏せて、形だけを残す。

    数字は1桁ずつ 9 にする。区切りの記号(STRUCTURE_CHARS)はそのまま。それ以外の文字(英字、かな、
    漢字、そのほかの記号)は、続いている並びごと A 1文字にする(名前の長さも出さないため)。
    """
    masked: list[str] = []
    in_word = False
    for char in text:
        if char.isdigit():
            masked.append("9")
            in_word = False
        elif char in STRUCTURE_CHARS:
            masked.append(char)
            in_word = False
        elif not in_word:
            masked.append("A")
            in_word = True
    return "".join(masked)


def isCount(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def describeStringFormat(text: str) -> dict[str, Any]:
    """文字列の形: 文字を伏せたものと、JSON として読めればその形と値の合計。

    長さは出さない。伏せた形と合わせると、中の名前の長さが分かってしまうため。
    """
    result: dict[str, Any] = {"masked": maskText(text)}
    try:
        parsed = json.loads(text)
    except ValueError:
        result["json"] = False
        return result
    result["json"] = True
    result["parsed_shape"] = describeShape(parsed)
    if isinstance(parsed, dict) and parsed and all(isCount(item) for item in parsed.values()):
        result["value_sum"] = sum(parsed.values())
    return result


def summarizeStringFormats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """killDetails と deathDetails の形を、空でない行から FORMAT_EXAMPLES 件ずつ出す。"""
    formats: dict[str, Any] = {}
    for key, count_key in FORMAT_KEYS.items():
        examples: list[dict[str, Any]] = []
        empty_rows = 0
        for row in rows:
            value = row.get(key)
            if not isinstance(value, str):
                continue
            if not value:
                empty_rows += 1
                continue
            if len(examples) < FORMAT_EXAMPLES:
                count = row.get(count_key)
                examples.append(
                    {
                        "mode": row.get("matchingMode"),
                        count_key: count if isCount(count) else None,
                        **describeStringFormat(value),
                    }
                )
        formats[key] = {"empty_rows": empty_rows, "examples": examples}
    return formats


# ---- 自分の試合一覧 ----


def keyPresence(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    """全行にあるキーと、一部の行にだけあるキー(値は出さない)。"""
    key_sets = [set(row) for row in rows]
    if not key_sets:
        return {"all_rows": [], "some_rows": []}
    in_all = set.intersection(*key_sets)
    in_any = set.union(*key_sets)
    return {"all_rows": sorted(in_all), "some_rows": sorted(in_any - in_all)}


def summarizeOwnRows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """自分の試合一覧の行を要約する。"""
    types: dict[str, set[str]] = {}
    for row in rows:
        for key, value in row.items():
            types.setdefault(key, set()).add(typeName(value))
    season_ids: dict[str, set[str]] = {}
    for row in rows:
        mode = str(row.get("matchingMode"))
        season_ids.setdefault(mode, set()).add(str(row.get("seasonId")))
    examples: dict[str, Any] = {}
    for label, mode in (("normal", MODE_NORMAL), ("rank", MODE_RANK)):
        row = next((row for row in rows if row.get("matchingMode") == mode), None)
        if row is None:
            examples[label] = "この範囲に、このモードの行がありません"
        else:
            examples[label] = {key: describeValue(key, row[key]) for key in sorted(row)}
    rank_rows = [row for row in rows if row.get("matchingMode") == MODE_RANK]
    return {
        "rows": len(rows),
        "modes": dict(Counter(str(row.get("matchingMode")) for row in rows)),
        "season_ids_by_mode": {mode: sorted(ids) for mode, ids in sorted(season_ids.items())},
        "keys": keyPresence(rows),
        "types": {key: sorted(names) for key, names in sorted(types.items())},
        "string_keys": sorted(key for key, names in types.items() if "str" in names),
        "example_rows": examples,
        "string_formats": summarizeStringFormats(rows),
        # Rank の全行の、ランクの値(RP の計算のしかたを確かめるため)
        "rank_rows": [
            {
                key: describeValue(key, row[key])
                for key in sorted(row)
                if RANK_KEY_PATTERN.search(key) or key in ("gameRank", "characterNum")
            }
            for row in rank_rows
        ],
    }


def collectCodes(row: dict[str, Any]) -> dict[str, list[int]]:
    """装備、スキル、特性などの番号を集める(言語データのどのキーに当たるかを調べるため)。"""
    codes: dict[str, list[int]] = {}

    def add(label: str, value: Any) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, int):
            codes.setdefault(label, []).append(value)
        elif isinstance(value, list):
            for item in value:
                add(label, item)
        elif isinstance(value, dict):
            for item in value.values():
                add(label, item)

    for key in (
        "characterNum",
        "bestWeapon",
        "equipment",
        "skillOrderInfo",
        "traitFirstCore",
        "traitFirstSub",
        "traitSecondSub",
        "tacticalSkillGroup",
    ):
        if key in row:
            add(key, row[key])
    mastery = row.get("masteryLevel")
    if isinstance(mastery, dict):
        for mastery_key in mastery:
            if DIGITS_PATTERN.fullmatch(str(mastery_key)) is not None:
                add("masteryLevel(キー)", int(mastery_key))
    # 同じ番号は1回だけ
    return {label: sorted(set(values)) for label, values in codes.items()}


# ---- ゲームデータ(Season)とランク ----


def findSeasonIdKey(row: dict[str, Any]) -> str | None:
    for key in row:
        if key.lower() in ("seasonid", "id", "code"):
            return key
    return None


def pickCurrentSeasonId(
    season_rows: list[dict[str, Any]], list_rows: list[dict[str, Any]]
) -> tuple[int | None, str]:
    """ランクを取るシーズンを決める。Season の今のシーズンか、Rank の行の最も新しいシーズン。"""
    for row in season_rows:
        current = row.get("isCurrent")
        key = findSeasonIdKey(row)
        if current in (True, 1) and key is not None and isinstance(row[key], int):
            return row[key], f"Season の isCurrent({key})"
    rank_seasons = [
        row["seasonId"]
        for row in list_rows
        if row.get("matchingMode") == MODE_RANK
        and isinstance(row.get("seasonId"), int)
        and not isinstance(row.get("seasonId"), bool)
    ]
    if rank_seasons:
        return max(rank_seasons), "試合一覧の Rank の行の seasonId"
    return None, "シーズンを決められませんでした"


def summarizeRank(user_rank: Any) -> dict[str, Any]:
    """自分のランク。自分のデータだが、決まりは試合一覧と同じにする(文字列は出さない)。"""
    if not isinstance(user_rank, dict):
        return {"shape": describeShape(user_rank)}
    return {key: describeValue(key, user_rank[key]) for key in sorted(user_rank)}


# ---- 言語データ ----


def describeUrl(url: str) -> dict[str, Any]:
    """URL の行き先だけを表す。クエリには署名などが入っているかもしれないので、値は出さない。"""
    parts = urlsplit(url)
    return {"host": parts.hostname, "path": parts.path, "has_query": bool(parts.query)}


def shorten(text: str) -> str:
    return text if len(text) <= EXAMPLE_MAX_CHARS else text[:EXAMPLE_MAX_CHARS] + "…"


def summarizeL10n(text: str, codes: dict[str, list[int]]) -> dict[str, Any]:
    """言語データのキーの種類と例、番号がどのキーに当たるか(ゲームの公開データ)。"""
    entries: list[tuple[str, str]] = []
    for line in text.splitlines():
        key, separator, value = line.partition(SEPARATOR)
        if separator:
            entries.append((key.strip(), value))
    prefix_counts: Counter[str] = Counter("/".join(key.split("/")[:2]) for key, _ in entries)
    examples: dict[str, list[str]] = {}
    for key, value in entries:
        prefix = "/".join(key.split("/")[:2])
        if not any(word in prefix.lower() for word in L10N_EXAMPLE_WORDS):
            continue
        if prefix not in examples and len(examples) >= L10N_EXAMPLE_PREFIX_LIMIT:
            continue
        bucket = examples.setdefault(prefix, [])
        if len(bucket) < L10N_EXAMPLES_PER_PREFIX:
            bucket.append(shorten(f"{key}{SEPARATOR}{value}"))
    # キーの最後の段が番号のものを、番号から引けるようにする
    keys_by_code: dict[int, list[str]] = {}
    for key, _value in entries:
        last = key.rsplit("/", 1)[-1]
        if DIGITS_PATTERN.fullmatch(last) is not None:
            keys_by_code.setdefault(int(last), []).append(key)
    code_lookup = {
        label: {str(code): keys_by_code.get(code, [])[:L10N_KEYS_PER_CODE] for code in label_codes}
        for label, label_codes in codes.items()
    }
    return {
        "lines_with_separator": len(entries),
        "prefix_count": len(prefix_counts),
        "top_prefixes": dict(prefix_counts.most_common(L10N_PREFIX_LIMIT)),
        "examples": examples,
        "code_lookup": code_lookup,
    }


# ---- 本体 ----


def runSpike(
    client: ErApiClient,
    recorder: RecordingTransport,
    my_nickname: str,
    out_dir: Path,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]] = requests.Session,
) -> dict[str, Any]:
    """確認の本体。1つの確認が失敗しても、ほかの確認は続ける。"""
    report: dict[str, Any] = {}

    recorder.label = "user_nickname"
    user_id = client.getUserId(my_nickname)
    if user_id is None:
        raise SystemExit(f"自分のニックネーム {my_nickname!r} が見つかりません")

    # 自分の試合一覧: Normal と Rank の行がそろうまで(最大 MAX_LIST_PAGES ページ)
    list_rows: list[dict[str, Any]] = []
    pages_read = 0
    stopped_because = "一覧の最後まで読みました"
    recorder.label = "user_games"
    try:
        for _page in client.iterUserGames(user_id):
            pages_read += 1
            list_rows.extend(
                row for row in recorder.lastBody().get("userGames", []) if isinstance(row, dict)
            )
            modes = {row.get("matchingMode") for row in list_rows}
            if {MODE_NORMAL, MODE_RANK} <= modes:
                stopped_because = "Normal と Rank の行がそろいました"
                break
            if pages_read >= MAX_LIST_PAGES:
                stopped_because = f"{MAX_LIST_PAGES} ページ読みました(上限)"
                break
        report["list"] = {
            "pages_read": pages_read,
            "stopped_because": stopped_because,
            **summarizeOwnRows(list_rows),
        }
    except ApiError as error:
        report["list"] = {"error": f"{type(error).__name__}: {error}", "pages_read": pages_read}

    # ゲームデータの Season(公開データなので、値をそのまま出す)
    season_rows: list[dict[str, Any]] = []
    recorder.label = "data_season"
    try:
        data = client._request("/v2/data/Season").get("data")
        season_rows = (
            [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
        )
        report["season"] = {
            "data_shape": describeShape(data),
            "columns": sorted({key for row in season_rows for key in row}),
            "rows": season_rows,
        }
    except ApiError as error:
        report["season"] = {"error": f"{type(error).__name__}: {error}"}

    # 自分のランク
    season_id, source = pickCurrentSeasonId(season_rows, list_rows)
    report["rank"] = {"season_id_used": season_id, "season_id_source": source}
    if season_id is not None:
        recorder.label = "rank"
        path = f"/v1/rank/uid/{quote(user_id, safe='')}/{int(season_id)}/{TEAM_MODE_SQUAD}"
        try:
            body = client._request(path)
            report["rank"]["payload_keys"] = sorted(key for key in body if key != "code")
            report["rank"]["user_rank"] = summarizeRank(body.get("userRank"))
        except ApiNotFoundError:
            report["rank"]["not_found"] = True
        except ApiError as error:
            report["rank"]["error"] = f"{type(error).__name__}: {error}"

    # 言語データ
    recorder.label = "l10n"
    try:
        l10n_path = client.getL10nPath(LANGUAGE)
        report["l10n"] = {"url": describeUrl(l10n_path)}
        # API とは別のセッションで、ヘッダーを付けずにダウンロードする
        with session_factory() as session:
            text = downloadL10nText(l10n_path, session)
        (out_dir / f"l10n_{LANGUAGE}.txt").write_text(text, encoding="utf-8")
        example_row = next(
            (row for row in list_rows if row.get("matchingMode") in (MODE_RANK, MODE_NORMAL)),
            list_rows[0] if list_rows else {},
        )
        report["l10n"].update(summarizeL10n(text, collectCodes(example_row)))
    except (ApiError, CharacterNamesError) as error:
        report.setdefault("l10n", {})["error"] = f"{type(error).__name__}: {error}"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="試合の履歴と成績の機能の確認(実際の API を呼ぶ)")
    parser.add_argument(
        "--out", type=Path, default=getAppRoot() / "samples", help="保存先(既定: samples/)"
    )
    args = parser.parse_args()

    config = loadConfig(getConfigPath())
    if not config.my_nickname:
        print("自分のニックネームが未設定です(画面の [設定] で設定してください)")
        return 2
    try:
        key = resolveApiKey(config)
    except ApiKeyNotFoundError as error:
        print(error)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)

    recorder = RecordingTransport(RequestsTransport(), args.out)
    client = ErApiClient(key.value, TokenBucket(rate_per_sec=config.rate_per_sec), recorder)

    print(f"APIキー: {key.source}")
    print(f"保存先: {args.out}(受け取った本文は共有しないでください)")
    try:
        report = runSpike(client, recorder, config.my_nickname, args.out)
        exit_code = 0
    except ApiError as error:
        report = {"error": f"{type(error).__name__}: {error}"}
        exit_code = 1

    report["requests"] = {
        "count": sum(recorder.status_counts.values()),
        "http_status_counts": {str(code): n for code, n in sorted(recorder.status_counts.items())},
        "saved_files": recorder.saved_files,
    }
    report_path = args.out / "stats_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"要約を保存しました: {report_path}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
