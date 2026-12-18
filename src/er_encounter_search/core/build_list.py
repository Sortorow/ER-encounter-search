"""試合の履歴の「ビルド」の表示の一覧。docs/PLAN_STATS.md 4.5節(S2-4)。

- 試合ごとのビルドを、新しい順に並べる。絞り込み(モード、期間、自分のキャラ、順位)は、
  試合の履歴の一覧と同じ(match_history.gameFilters)。
- 並べるのは、自分の成績(my_game_stats)がある試合。ビルドは成績から読むため。成績がない試合
  (API が返す直近90日より前の試合など)は並べず、数だけを返す。
"""

import json
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from er_encounter_search.core.match_history import gameFilters
from er_encounter_search.core.own_stats_view import BuildView, NameBook, describeBuild


@dataclass(frozen=True)
class BuildGame:
    """ビルドの一覧の1行(1試合)。"""

    game_id: int
    start_dtm: str
    matching_mode: int
    game_rank: int | None
    character_num: int | None
    character_name: str | None  # 名前を取得していない番号なら None
    build: BuildView


@dataclass(frozen=True)
class BuildList:
    """ビルドの一覧。games は新しい順。

    without_stats は、条件に合うが、成績がないので並べなかった試合の数。
    """

    games: list[BuildGame]
    without_stats: int


def _statsOf(stats_json: str) -> dict:
    stats = json.loads(stats_json)
    return stats if isinstance(stats, dict) else {}


def listBuilds(
    conn: sqlite3.Connection,
    *,
    modes: Collection[int] | None,
    since: str | None,
    character_num: int | None,
    max_rank: int | None,
    names: NameBook,
) -> BuildList:
    """条件に合う試合のビルドを、新しい順に返す。

    絞り込みの引数は match_history.gameFilters と同じ。
    """
    filters = gameFilters(modes=modes, since=since, character_num=character_num, max_rank=max_rank)
    if filters is None:
        return BuildList(games=[], without_stats=0)
    where, params = filters
    rows = conn.execute(
        f"""
        SELECT g.game_id, g.start_dtm, g.matching_mode, g.my_game_rank, g.my_character_num,
               cn.name AS character_name, s.stats_json
        FROM my_games g
          LEFT JOIN my_game_stats s ON s.game_id = g.game_id
          LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = g.my_character_num
        {where}
        ORDER BY unixepoch(g.start_dtm) DESC, g.game_id DESC
        """,
        params,
    ).fetchall()
    games = [
        BuildGame(
            game_id=row["game_id"],
            start_dtm=row["start_dtm"],
            matching_mode=row["matching_mode"],
            game_rank=row["my_game_rank"],
            character_num=row["my_character_num"],
            character_name=row["character_name"],
            build=describeBuild(_statsOf(row["stats_json"]), names=names),
        )
        for row in rows
        if row["stats_json"] is not None
    ]
    return BuildList(games=games, without_stats=len(rows) - len(games))
