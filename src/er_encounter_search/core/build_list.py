"""ビルドのタブの一覧。docs/PLAN_STATS.md 4.5節(S2-4)。

- キャラを選ぶと、そのキャラの試合のビルドを新しい順に並べる。
- 対象は、自分の成績(my_game_stats)がある試合。ビルドは成績から読むため。成績がない試合
  (API が返す直近90日より前の試合など)は並べず、数だけを返す。
- モード(modes)と期間(since)で絞り込む。Cobalt は、成績のタブと同じく除く(順位の意味が違い、
  「1位だけ」などの絞り込みが合わないため)。
- 順位で絞り込める(max_rank: 1 なら1位だけ、3 なら3位以内だけ)。順位がない試合は、絞り込むと出ない。
- 日時の比較は、文字列ではなく unixepoch() で行う(オフセットの違う値が混ざっても正しく並べるため)。
"""

import json
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from er_encounter_search.core.own_stats_view import BuildView, NameBook, describeBuild

MODE_COBALT = 6


@dataclass(frozen=True)
class BuildCharacter:
    """キャラの選択肢の1つ。games は、自分の成績がある試合の数(順位で絞る前)。"""

    character_num: int
    name: str | None  # 名前を取得していない番号なら None
    games: int


@dataclass(frozen=True)
class BuildGame:
    """ビルドの一覧の1行(1試合)。"""

    game_id: int
    start_dtm: str
    matching_mode: int
    game_rank: int | None
    build: BuildView


@dataclass(frozen=True)
class BuildList:
    """選んだキャラのビルドの一覧。

    games は順位で絞った後の試合(新しい順)。with_stats は順位で絞る前の、自分の成績がある試合の数。
    without_stats は、成績がないので並べなかった試合の数。
    """

    games: list[BuildGame]
    with_stats: int
    without_stats: int


def _filters(modes: Collection[int], since: str | None) -> tuple[str, list[object]] | None:
    """モードと期間の条件(WHERE に入れる式と、その値)。数えるモードがなければ None。"""
    mode_list = sorted(set(modes) - {MODE_COBALT})
    if not mode_list:
        return None
    conditions = [f"g.matching_mode IN ({','.join('?' for _ in mode_list)})"]
    params: list[object] = list(mode_list)
    if since is not None:
        conditions.append("unixepoch(g.start_dtm) >= unixepoch(?)")
        params.append(since)
    return " AND ".join(conditions), params


def listBuildCharacters(
    conn: sqlite3.Connection, *, modes: Collection[int], since: str | None
) -> list[BuildCharacter]:
    """自分の成績がある試合で使ったキャラを、試合の多い順に返す(同じ数なら番号の順)。"""
    filters = _filters(modes, since)
    if filters is None:
        return []
    where, params = filters
    rows = conn.execute(
        f"""
        SELECT g.my_character_num AS character_num, cn.name AS name, COUNT(*) AS games
        FROM my_games g
          JOIN my_game_stats s ON s.game_id = g.game_id
          LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = g.my_character_num
        WHERE {where} AND g.my_character_num IS NOT NULL
        GROUP BY g.my_character_num
        ORDER BY games DESC, g.my_character_num
        """,
        params,
    ).fetchall()
    return [BuildCharacter(row["character_num"], row["name"], row["games"]) for row in rows]


def _statsOf(stats_json: str) -> dict:
    stats = json.loads(stats_json)
    return stats if isinstance(stats, dict) else {}


def listBuilds(
    conn: sqlite3.Connection,
    character_num: int,
    *,
    modes: Collection[int],
    since: str | None,
    max_rank: int | None,
    names: NameBook,
) -> BuildList:
    """そのキャラの試合のビルドを、新しい順に返す。

    max_rank: この順位以内の試合だけ(None なら順位で絞らない)。
    """
    filters = _filters(modes, since)
    if filters is None:
        return BuildList(games=[], with_stats=0, without_stats=0)
    where, params = filters
    rows = conn.execute(
        f"""
        SELECT g.game_id, g.start_dtm, g.matching_mode, g.my_game_rank, s.stats_json
        FROM my_games g
          LEFT JOIN my_game_stats s ON s.game_id = g.game_id
        WHERE {where} AND g.my_character_num = ?
        ORDER BY unixepoch(g.start_dtm) DESC, g.game_id DESC
        """,
        [*params, character_num],
    ).fetchall()
    with_stats = [row for row in rows if row["stats_json"] is not None]
    if max_rank is not None:
        shown = [
            row
            for row in with_stats
            if row["my_game_rank"] is not None and row["my_game_rank"] <= max_rank
        ]
    else:
        shown = with_stats
    games = [
        BuildGame(
            game_id=row["game_id"],
            start_dtm=row["start_dtm"],
            matching_mode=row["matching_mode"],
            game_rank=row["my_game_rank"],
            build=describeBuild(_statsOf(row["stats_json"]), names=names),
        )
        for row in shown
    ]
    return BuildList(
        games=games, with_stats=len(with_stats), without_stats=len(rows) - len(with_stats)
    )
