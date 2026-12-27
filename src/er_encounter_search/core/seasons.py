"""シーズンの期間を取得する。docs/PLAN_STATS.md 5.1節。

- ゲームデータの Season の表(公開データ)を、同期のたびに1回読む。期間は後から変わることがある。
- 試合がどのシーズンかは、試合の seasonId ではなく、開始日時とシーズンの期間で決める(Normal の
  試合の seasonId は 0 のため)。
- 失敗しても同期は止めない(core/sync_all.py)。前に取得した期間は残る。
"""

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.store.db import transaction
from er_encounter_search.store.season_repo import Season, saveSeasons

SEASON_TABLE = "Season"
# 表の日時にはオフセットがない。公式リファレンスにも書かれていないので、運営のある韓国の時刻
# (日本と同じ)とみなす。違っていたら、ここを直せば、次の同期で直る
SEASON_TIMEZONE = timezone(timedelta(hours=9))


class SeasonsError(Exception):
    """シーズンの表を読めなかった(形が想定と違う)。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


def parseSeasons(rows: list[dict[str, Any]]) -> list[Season]:
    """Season の表の行を読む。読めない行は飛ばす。"""
    seasons = []
    for row in rows:
        season_id, name = row.get("seasonID"), row.get("seasonName")
        start, end = _parseDtm(row.get("seasonStart")), _parseDtm(row.get("seasonEnd"))
        if isinstance(season_id, bool) or not isinstance(season_id, int):
            continue
        if not isinstance(name, str) or not name.strip():
            continue
        if start is None or end is None or start >= end:
            continue
        seasons.append(Season(season_id, name.strip(), start.isoformat(), end.isoformat()))
    return seasons


def _parseDtm(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=SEASON_TIMEZONE)


def refreshSeasons(client: ErApiClient, conn: sqlite3.Connection) -> None:
    """シーズンの表を取得して保存する。1行も読めなければ SeasonsError。"""
    seasons = parseSeasons(client.getGameData(SEASON_TABLE))
    if not seasons:
        raise SeasonsError("シーズンの表を1行も読めませんでした")
    with transaction(conn):
        saveSeasons(conn, seasons)
