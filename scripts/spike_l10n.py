"""キャラクター名(A6)の確認スクリプト。

実際の API を呼ぶので、ユーザーが実行する(Claude Code は実行しない)。

実行:
  .venv\\Scripts\\python scripts\\spike_l10n.py

通信は2回だけ:
  - GET /v1/l10n/Japanese(API。APIキーを付け、毎秒1回の制限に従う): 1回
  - 返ってきた URL から言語データをダウンロードする(APIキーは付けない): 1回

出力:
  - samples/l10n_Japanese.txt : ダウンロードしたテキストを、そのまま保存したもの。
    ゲームの公開データで、プレイヤーの情報は含まない。テスト用の小さなサンプルを作るときに使う。
  - samples/l10n_report.json : 確認結果の要約。画面にも同じ内容を表示する。
    他プレイヤーのニックネームは含まない(DB からはキャラクター番号と件数だけを読む)。
"""

import argparse
import codecs
import json
import re
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from er_encounter_search.api.client import BASE_URL, ErApiClient
from er_encounter_search.api.errors import ApiError
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.config import (
    ApiKeyNotFoundError,
    getAppRoot,
    getConfigPath,
    getDbPath,
    loadConfig,
    resolveApiKey,
)

DEFAULT_LANGUAGE = "Japanese"
CHARACTER_NAME_PREFIX = "Character/Name/"
SEPARATOR = "┃"
DOWNLOAD_TIMEOUT_SEC = (5, 60)  # (接続, 読み取り)
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
CHUNK_SIZE = 64 * 1024
EXAMPLE_COUNT = 10
EXAMPLE_MAX_CHARS = 60


class DownloadError(Exception):
    """言語データのダウンロードに失敗した。"""


@dataclass(frozen=True)
class Download:
    status_code: int
    content_type: str
    data: bytes


def describeUrl(url: str) -> dict[str, Any]:
    """URL の行き先だけを表す。クエリには署名などが入っているかもしれないので、値は出さない。"""
    parts = urlsplit(url)
    return {
        "scheme": parts.scheme,
        "host": parts.hostname,
        "path": parts.path,
        "has_query": bool(parts.query),
        "same_host_as_api": parts.hostname == urlsplit(BASE_URL).hostname,
    }


def downloadText(url: str, session: Any, max_bytes: int = MAX_DOWNLOAD_BYTES) -> Download:
    """言語データを取得する。

    APIキーは付けない。URL の先は API とは別のホストかもしれず、キーを渡す理由がないため。
    """
    if urlsplit(url).scheme != "https":
        raise DownloadError("https 以外の URL はダウンロードしません")
    try:
        response = session.get(url, timeout=DOWNLOAD_TIMEOUT_SEC, stream=True)
    except requests.RequestException as error:
        raise DownloadError(f"通信エラー({type(error).__name__})") from None
    try:
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
            total += len(chunk)
            if total > max_bytes:
                raise DownloadError(f"{max_bytes} バイトを超えたので中止しました")
            chunks.append(chunk)
    except requests.RequestException as error:
        raise DownloadError(f"受信中の通信エラー({type(error).__name__})") from None
    finally:
        response.close()
    return Download(
        status_code=response.status_code,
        content_type=response.headers.get("content-type", ""),
        data=b"".join(chunks),
    )


def decodeText(data: bytes) -> tuple[str, dict[str, Any]]:
    """UTF-8(BOM があれば取り除く)として読む。読めない文字は置き換え、その事実を報告する。"""
    info: dict[str, Any] = {"bytes": len(data), "has_bom": data.startswith(codecs.BOM_UTF8)}
    try:
        text = data.decode("utf-8-sig")
        info["utf8_ok"] = True
    except UnicodeDecodeError:
        text = data.decode("utf-8-sig", errors="replace")
        info["utf8_ok"] = False
    return text, info


def shorten(text: str) -> str:
    return text if len(text) <= EXAMPLE_MAX_CHARS else text[:EXAMPLE_MAX_CHARS] + "…"


def analyzeL10nText(text: str) -> tuple[dict[str, Any], dict[int, str]]:
    """言語データの形式を調べ、キャラクター番号と名前の対応を取り出す。

    行の読み方は公式リファレンス(2.4.2節)の例と同じ(splitlines と、最初の ┃ での分割)。
    同じキーが複数あるときは、後の行を使う。
    """
    entries: dict[str, str] = {}
    key_counts: Counter[str] = Counter()
    non_empty_lines = 0
    no_separator: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        non_empty_lines += 1
        if SEPARATOR not in line:
            no_separator.append(line)
            continue
        key, value = line.split(SEPARATOR, 1)
        key = key.strip()
        key_counts[key] += 1
        entries[key] = value

    names: dict[int, str] = {}
    odd_keys: list[str] = []
    padded_values = 0
    for key, value in entries.items():
        if not key.startswith(CHARACTER_NAME_PREFIX):
            continue
        suffix = key[len(CHARACTER_NAME_PREFIX) :]
        # isdecimal() は全角数字も通すので、半角数字だけを番号とみなす
        if re.fullmatch(r"[0-9]+", suffix) is None:
            odd_keys.append(key)
            continue
        if value != value.strip():
            padded_values += 1
        names[int(suffix)] = value.strip()

    duplicated = [key for key, count in key_counts.items() if count > 1]
    report: dict[str, Any] = {
        "non_empty_lines": non_empty_lines,
        "distinct_keys": len(entries),
        "lines_without_separator": len(no_separator),
        "lines_without_separator_examples": [shorten(line) for line in no_separator[:3]],
        "duplicated_keys": len(duplicated),
        "duplicated_character_name_keys": sum(
            1 for key in duplicated if key.startswith(CHARACTER_NAME_PREFIX)
        ),
        "top_key_prefixes": dict(Counter(key.split("/", 1)[0] for key in entries).most_common(15)),
        "character_names": {
            "count": len(names),
            "min_num": min(names) if names else None,
            "max_num": max(names) if names else None,
            "first_entries": {str(num): names[num] for num in sorted(names)[:EXAMPLE_COUNT]},
            "non_ascii_names": sum(1 for name in names.values() if not name.isascii()),
            "empty_names": sum(1 for name in names.values() if name == ""),
            "values_with_surrounding_spaces": padded_values,
            "odd_key_count": len(odd_keys),
            "odd_key_examples": [shorten(key) for key in odd_keys[:5]],
        },
    }
    return report, names


def loadUsedCharacterNums(db_path: Path) -> dict[str, Counter[int]] | None:
    """同期済みの DB から、キャラクター番号ごとの件数を読む(読み取り専用)。DB がなければ None。"""
    if not db_path.exists():
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        encounters = Counter(
            dict(
                conn.execute(
                    "SELECT p.character_num, COUNT(*) FROM participants p "
                    "JOIN account_games a ON a.game_id = p.game_id AND a.seat != p.seat "
                    "WHERE p.character_num IS NOT NULL GROUP BY p.character_num"
                ).fetchall()
            )
        )
        my_games = Counter(
            dict(
                conn.execute(
                    "SELECT character_num, COUNT(*) FROM account_games "
                    "WHERE character_num IS NOT NULL GROUP BY character_num"
                ).fetchall()
            )
        )
    finally:
        conn.close()
    return {"encounters": encounters, "my_games": my_games}


def computeCoverage(used: dict[str, Counter[int]], names: dict[int, str]) -> dict[str, Any]:
    """DB に出てくる番号のうち、名前が見つかった数と見つからなかった番号。"""
    all_nums = set(used["encounters"]) | set(used["my_games"])
    missing = sorted(num for num in all_nums if num not in names)
    return {
        "distinct_character_nums_in_db": len(all_nums),
        "found": len(all_nums) - len(missing),
        "missing_nums": missing,
        "missing_rows_in_encounters": sum(used["encounters"][num] for num in missing),
        # 名前の対応が正しいかを、本人が知っている情報で確かめるため
        "my_top_characters": [
            {"num": num, "name": names.get(num), "games": count}
            for num, count in used["my_games"].most_common(5)
        ],
        "most_seen_in_encounters": [
            {"num": num, "name": names.get(num), "rows": count}
            for num, count in used["encounters"].most_common(5)
        ],
    }


def runSpike(
    client: ErApiClient, language: str, out_dir: Path, db_path: Path, report: dict[str, Any]
) -> None:
    """確認の本体。途中で失敗しても、それまでの結果が残るように report に書き足していく。"""
    l10n_path = client.getL10nPath(language)
    report["l10n_url"] = describeUrl(l10n_path)

    # API とは別のセッションで、ヘッダーを付けずにダウンロードする
    with requests.Session() as session:
        download = downloadText(l10n_path, session)
    report["download"] = {
        "http_status": download.status_code,
        "content_type": download.content_type,
    }
    if download.status_code != 200:
        report["download"]["error"] = "HTTP 200 以外だったので、中身は調べていません"
        return

    safe_language = re.sub(r"[^A-Za-z0-9_-]", "_", language)
    text_path = out_dir / f"l10n_{safe_language}.txt"
    text_path.write_bytes(download.data)
    report["download"]["saved_to"] = str(text_path)

    text, decode_info = decodeText(download.data)
    report["download"].update(decode_info)
    analysis, names = analyzeL10nText(text)
    report["format"] = analysis

    used = loadUsedCharacterNums(db_path)
    if used is None:
        report["coverage"] = {"skipped": f"DB がありません: {db_path}"}
    else:
        report["coverage"] = computeCoverage(used, names)


def main() -> int:
    parser = argparse.ArgumentParser(description="キャラクター名の確認(実際の API を呼ぶ)")
    parser.add_argument("--language", default=DEFAULT_LANGUAGE, help="言語(既定: Japanese)")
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
    client = ErApiClient(key.value, TokenBucket(rate_per_sec=config.rate_per_sec))
    db_path = getDbPath()

    print(f"APIキー: {key.source}")
    report: dict[str, Any] = {"language": args.language}
    try:
        runSpike(client, args.language, args.out, db_path, report)
        exit_code = 0
    except (ApiError, DownloadError, sqlite3.Error) as error:
        report["error"] = f"{type(error).__name__}: {error}"
        exit_code = 1

    report_path = args.out / "l10n_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"要約を保存しました: {report_path}")
    if exit_code == 0 and "my_top_characters" in report.get("coverage", {}):
        print("coverage.my_top_characters が、よく使うキャラクターと合っているか確認してください")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
