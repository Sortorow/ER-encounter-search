"""ランクのタブの、RP の推移。docs/PLAN_STATS.md 4.5節(S2-5)。

- 使うのは、自分の成績に RP(mmrAfter)がある Rank の試合だけ。ない試合(API が返す直近90日より
  前の試合など)は、推測で埋めずに数だけを返す。
- 前の試合の後の RP と、次の試合の前の RP が違えば、つながっていないとみなす(シーズンの切り替わり
  や、取得していない試合があるとき)。つないで描くと、その1試合で大きく動いたように見えるため。
- 期間の増減は、各試合の増減の合計にする(最後と最初の差にすると、シーズンの切り替わりで
  戻った分まで入るため)。
"""

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime

from er_encounter_search.domain import MODE_RANK
from er_encounter_search.store import game_repo
from er_encounter_search.store.game_filter import GameFilter

# 前の Rank の試合からこの日数以上空いたら、グラフに印を付ける(日付の差で数える)
IDLE_DAYS_MARKED = 3


@dataclass(frozen=True)
class RpPoint:
    """RP が分かる Rank の試合の1件。

    follows_previous: 前の試合の後の RP から続いているか(最初の試合は False)。
    idle_days: 前の試合の日付からの日数(最初の試合は 0)。
    """

    game: game_repo.RpGame
    rp: int
    follows_previous: bool
    idle_days: int

    @property
    def is_after_break(self) -> bool:
        return self.idle_days >= IDLE_DAYS_MARKED


@dataclass(frozen=True)
class RpHistory:
    """RP の推移。points は古い順。without_rp は、RP の記録がないので除いた試合の数。"""

    points: list[RpPoint]
    without_rp: int

    @property
    def total_gain(self) -> int:
        """各試合の増減の合計。"""
        return sum(point.game.gain or 0 for point in self.points)


def loadRpHistory(conn: sqlite3.Connection, game_filter: GameFilter) -> RpHistory:
    """条件に合う Rank の試合の、RP の推移(モードの条件は、Rank だけに置き換える)。"""
    games = game_repo.listRpGames(conn, replace(game_filter, modes=(MODE_RANK,)))
    points: list[RpPoint] = []
    for game in games:
        if game.rp_after is None:
            continue
        previous = points[-1] if points else None
        points.append(
            RpPoint(
                game=game,
                rp=game.rp_after,
                follows_previous=previous is not None and _rpBefore(game) == previous.rp,
                idle_days=0 if previous is None else _daysBetween(previous.game, game),
            )
        )
    return RpHistory(points=points, without_rp=len(games) - len(points))


def _rpBefore(game: game_repo.RpGame) -> int | None:
    if game.rp_before is not None:
        return game.rp_before
    if game.rp_after is not None and game.gain is not None:
        return game.rp_after - game.gain
    return None


def _daysBetween(earlier: game_repo.RpGame, later: game_repo.RpGame) -> int:
    dates = [datetime.fromisoformat(game.start_dtm).date() for game in (earlier, later)]
    return (dates[1] - dates[0]).days
