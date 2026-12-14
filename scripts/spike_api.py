"""フェーズ0(0-1・0-2・0-3)の API 検証スクリプト。

実際の API を呼ぶので、ユーザーが実行する(Claude Code は実行しない)。

実行:
  .venv\\Scripts\\python scripts\\spike_api.py

呼び出し回数は約9回(毎秒1回なので約10秒):
  - 自分の userId: 1回
  - 自分の試合一覧: 2ページ
  - 試合詳細: 2件(Rank と Normal を1件ずつ)
  - ニックネーム検索の挙動の確認(0-3): 4回

出力:
  - samples/NN_<ラベル>_httpXXX.json : 受け取った本文をそのまま保存したもの。
    他プレイヤーのニックネームを含むので、コミット・共有しないこと(samples/ は gitignore 済み)。
  - samples/spike_report.json : 確認結果の要約。他プレイヤーのニックネームは含めない。
    画面にも同じ内容を表示する。Claude Code にはこの要約だけを見せる。
"""

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from er_encounter_search.api.client import (
    ErApiClient,
    RequestsTransport,
    Transport,
    TransportResponse,
)
from er_encounter_search.api.errors import ApiError
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.config import (
    getAppRoot,
    getConfigDir,
    getConfigPath,
    loadConfig,
    resolveApiKey,
    resolveDbPath,
)

MODE_NORMAL = 2
MODE_RANK = 3
MAX_LIST_PAGES = 2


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


def keyPresence(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    """全行にあるフィールド名と、一部の行にだけあるフィールド名(値は出さない)。"""
    key_sets = [set(row) for row in rows if isinstance(row, dict)]
    if not key_sets:
        return {"all_rows": [], "some_rows": []}
    in_all = set.intersection(*key_sets)
    in_any = set.union(*key_sets)
    return {"all_rows": sorted(in_all), "some_rows": sorted(in_any - in_all)}


def summarizeListPages(pages: list[list[dict[str, Any]]], next_values: list[Any]) -> dict[str, Any]:
    """自分の試合一覧の要約(自分の行だけなので、値を出してよい)。"""
    rows = [row for page in pages for row in page]
    return {
        "page_sizes": [len(page) for page in pages],
        "next_values": [repr(value) for value in next_values],
        "start_dtm_raw_examples": [row.get("startDtm") for row in rows[:5]],
        "start_dtm_raw_in_page_order": [[row.get("startDtm") for row in page] for page in pages],
        "modes": dict(Counter(str(row.get("matchingMode")) for row in rows)),
        "pre_made_values": dict(Counter(str(row.get("preMade")) for row in rows)),
        "keys": keyPresence(rows),
    }


def summarizeGame(
    raw_rows: list[dict[str, Any]], my_nickname: str, my_team_in_list: int | None
) -> dict[str, Any]:
    """試合詳細の要約。他プレイヤーのニックネームは出さない(件数や番号だけにする)。"""
    my_rows = [row for row in raw_rows if row.get("nickname") == my_nickname]
    teams: dict[str, list[dict[str, Any]]] = {}
    for row in raw_rows:
        teams.setdefault(str(row.get("teamNumber")), []).append(row)
    my_team = str(my_rows[0].get("teamNumber")) if my_rows else None
    nickname_counts = Counter(row.get("nickname") for row in raw_rows)
    return {
        "row_count": len(raw_rows),
        "my_row_count": len(my_rows),
        "my_team_number_in_detail": my_rows[0].get("teamNumber") if my_rows else None,
        "my_team_number_in_list": my_team_in_list,
        "team_count": len(teams),
        "team_sizes": {team: len(rows) for team, rows in sorted(teams.items())},
        # 同じチーム内で順位がそろっているか(teamNumber がチームを表すかの確認)
        "game_ranks_by_team": {
            team: sorted({str(row.get("gameRank")) for row in rows})
            for team, rows in sorted(teams.items())
        },
        "pre_made_by_team": {
            team: [row.get("preMade") for row in rows] for team, rows in sorted(teams.items())
        },
        "my_team_pre_made": [row.get("preMade") for row in teams.get(my_team, [])],
        "rank1_rows": sum(1 for row in raw_rows if row.get("gameRank") == 1),
        "start_dtm_raw_values": sorted({str(row.get("startDtm")) for row in raw_rows}),
        "has_user_id_field": any("userId" in row for row in raw_rows),
        "has_user_num_field": any("userNum" in row for row in raw_rows),
        "duplicated_nickname_count": sum(1 for count in nickname_counts.values() if count > 1),
        "empty_nickname_rows": sum(1 for row in raw_rows if not row.get("nickname")),
        "keys": keyPresence(raw_rows),
    }


def findGameInDb(db_path: Path, mode: int) -> tuple[int, int] | None:
    """一覧の2ページに目的のモードがなかったときに、同期済みの DB から探す(読み取り専用)。"""
    if not db_path.exists():
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT game_id, my_team_number FROM my_games WHERE matching_mode = ? "
            "ORDER BY unixepoch(start_dtm) DESC LIMIT 1",
            (mode,),
        ).fetchone()
    finally:
        conn.close()
    return (row[0], row[1]) if row is not None else None


def runSpike(
    client: ErApiClient, recorder: RecordingTransport, my_nickname: str, db_path: Path
) -> dict[str, Any]:
    report: dict[str, Any] = {}

    # 0-1: 自分の userId
    recorder.label = "user_nickname"
    user_id = client.getUserId(my_nickname)
    if user_id is None:
        raise SystemExit(f"自分のニックネーム {my_nickname!r} が見つかりません")

    # 0-1: 自分の試合一覧を2ページ
    pages: list[list[dict[str, Any]]] = []
    next_values: list[Any] = []
    recorder.label = "user_games"
    for _ in client.iterUserGames(user_id):
        body = recorder.lastBody()
        pages.append([row for row in body.get("userGames", []) if isinstance(row, dict)])
        next_values.append(body.get("next"))
        if len(pages) >= MAX_LIST_PAGES:
            break
    report["list"] = summarizeListPages(pages, next_values)

    # 0-1: 試合詳細を Rank と Normal で1件ずつ
    list_rows = [row for page in pages for row in page]
    report["games"] = {}
    for label, mode in (("rank", MODE_RANK), ("normal", MODE_NORMAL)):
        picked = next((row for row in list_rows if row.get("matchingMode") == mode), None)
        if picked is not None:
            game_id, my_team = picked["gameId"], picked.get("teamNumber")
            source = "一覧の2ページ"
        else:
            found = findGameInDb(db_path, mode)
            if found is None:
                report["games"][label] = {"skipped": "該当モードの試合が見つかりません"}
                continue
            game_id, my_team = found
            source = "同期済みの DB"
        recorder.label = f"game_{label}_{game_id}"
        client.getGame(game_id)
        raw_rows = [
            row for row in recorder.lastBody().get("userGames", []) if isinstance(row, dict)
        ]
        summary = summarizeGame(raw_rows, my_nickname, my_team)
        summary["picked_from"] = source
        report["games"][label] = summary

    # 0-3: ニックネーム検索の挙動
    variants: list[tuple[str, str]] = [("same_again", my_nickname)]
    if my_nickname.swapcase() != my_nickname:
        variants.append(("swapcase", my_nickname.swapcase()))
    if len(my_nickname) >= 2:
        variants.append(("first_half", my_nickname[: len(my_nickname) // 2]))
    variants.append(("padded_spaces", f" {my_nickname} "))
    report["nickname_search"] = {}
    for label, query in variants:
        recorder.label = f"nickname_{label}"
        found_user_id = client.getUserId(query)
        returned = recorder.lastBody().get("user")
        returned_nickname = returned.get("nickname") if isinstance(returned, dict) else None
        report["nickname_search"][label] = {
            "found": found_user_id is not None,
            # 他人がヒットした場合に名前を出さないよう、自分と同じかどうかだけを記録する
            "returned_nickname_is_mine": returned_nickname == my_nickname,
            "returned_nickname_equals_query": returned_nickname == query,
            # userId が呼び出しのたびに変わるか(一時的な値かどうか)の確認
            "user_id_same_as_first_call": found_user_id == user_id,
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="フェーズ0の API 検証(実際の API を呼ぶ)")
    parser.add_argument(
        "--out", type=Path, default=getAppRoot() / "samples", help="保存先(既定: samples/)"
    )
    args = parser.parse_args()

    config = loadConfig(getConfigPath())
    if not config.my_nickname:
        print("自分のニックネームが未設定です(config --my-nickname で設定してください)")
        return 2
    key = resolveApiKey(config)
    args.out.mkdir(parents=True, exist_ok=True)

    recorder = RecordingTransport(RequestsTransport(), args.out)
    client = ErApiClient(key.value, TokenBucket(rate_per_sec=config.rate_per_sec), recorder)
    db_path = resolveDbPath(config, getConfigDir())

    print(f"APIキー: {key.source}")
    print(f"保存先: {args.out}(他プレイヤーのニックネームを含むので、共有しないでください)")
    try:
        report = runSpike(client, recorder, config.my_nickname, db_path)
        exit_code = 0
    except ApiError as error:
        report = {"error": f"{type(error).__name__}: {error}"}
        exit_code = 1

    report["requests"] = {
        "count": sum(recorder.status_counts.values()),
        "http_status_counts": {str(code): n for code, n in sorted(recorder.status_counts.items())},
        "saved_files": recorder.saved_files,
    }
    report_path = args.out / "spike_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"要約を保存しました: {report_path}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
