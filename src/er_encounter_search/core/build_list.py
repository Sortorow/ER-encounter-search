"""試合の履歴の「ビルド」の表示の一覧。docs/PLAN_STATS.md 4.5節(S2-4)。

- 試合ごとのビルドを、新しい順に並べる。絞り込み(モード、期間、自分のキャラ、順位)は、
  試合の履歴の一覧と同じ(GameFilter)。
- 並べるのは、自分の成績(account_game_stats)がある試合。ビルドは成績から読むため。成績がない試合
  (API が返す直近90日より前の試合など)は並べず、数だけを返す。
"""

import sqlite3
from dataclasses import dataclass

from er_encounter_search.core.own_stats_view import BuildView, NameBook, describeBuild
from er_encounter_search.store import game_repo
from er_encounter_search.store.game_filter import GameFilter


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


def listBuilds(conn: sqlite3.Connection, game_filter: GameFilter, *, names: NameBook) -> BuildList:
    """条件に合う試合のビルドを、新しい順に返す。"""
    builds = []
    without_stats = 0
    for game, stats in game_repo.iterMyGamesWithStats(conn, game_filter):
        if stats is None:
            without_stats += 1
            continue
        builds.append(
            BuildGame(
                game_id=game.game_id,
                start_dtm=game.start_dtm,
                matching_mode=game.matching_mode,
                game_rank=game.my_game_rank,
                character_num=game.my_character_num,
                character_name=game.my_character_name,
                build=describeBuild(stats, names=names),
            )
        )
    return BuildList(games=builds, without_stats=without_stats)
