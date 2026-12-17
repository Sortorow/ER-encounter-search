"""成績の集計(今の DB だけで出せるもの)。docs/PLAN_STATS.md 3.2節。

切り口ごとに、自分の順位から試合数、平均順位、1位率、3位以内率を出す。

- 自分のキャラ、時間帯、曜日: 自分の順位がある試合を数える。
- 味方のキャラ、敵のキャラ: 参加者を取得済みで、自分の順位がある試合を数える。
  同じ試合に同じキャラが2人以上いても、1試合と数える。bot は exclude_bots に従って除く。
  敵のキャラには、対象の試合のうち、そのキャラが敵にいた試合の割合も出す。
- 1位率は、順位が1の試合の割合(victory は保存していないため)。
- 時刻と曜日は、保存しているオフセットのままの時刻で数える(UTC に直さない)。
- Cobalt は集計しない(順位の意味が違うため)。modes に 6 があっても除く。
"""

import sqlite3
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime

from er_encounter_search.core.search_local import BOT_FILTER
from er_encounter_search.store import repo

VIEW_MY_CHARACTER = "my_character"
VIEW_ALLY_CHARACTER = "ally_character"
VIEW_ENEMY_CHARACTER = "enemy_character"
VIEW_HOUR = "hour"
VIEW_WEEKDAY = "weekday"
VIEWS = (VIEW_MY_CHARACTER, VIEW_ALLY_CHARACTER, VIEW_ENEMY_CHARACTER, VIEW_HOUR, VIEW_WEEKDAY)
# 参加者を使う切り口(対象は、参加者を取得済みの試合)
PARTICIPANT_VIEWS = frozenset({VIEW_ALLY_CHARACTER, VIEW_ENEMY_CHARACTER})

MODE_COBALT = 6
TOP_RANKS = 3


@dataclass(frozen=True)
class RankStats:
    """自分の順位の集計。試合が0なら、率と平均は None。"""

    games: int
    avg_rank: float | None
    win_rate: float | None  # 1位の割合(0〜1)
    top3_rate: float | None  # 3位以内の割合(0〜1)


@dataclass(frozen=True)
class StatsRow:
    """集計の1行。

    key は、キャラの切り口ならキャラの番号(分からなければ None)、時間帯なら時(0〜23)、
    曜日なら 0(月)〜6(日)。全体の行は None。
    """

    key: int | None
    name: str | None  # キャラの名前(名前を取得していなければ None)。キャラの切り口だけ
    stats: RankStats
    share: float | None = None  # 敵のキャラだけ: 対象の試合のうち、そのキャラが敵にいた割合


@dataclass(frozen=True)
class StatsTable:
    view: str
    overall: StatsRow  # 対象の試合すべて(比べる基準)
    rows: list[StatsRow]  # 試合数の多い順。同じなら key の順(None は最後)


@dataclass(frozen=True)
class _Game:
    game_id: int
    start_dtm: str
    my_character_num: int | None
    my_rank: int


def summarizeRanks(ranks: Iterable[int]) -> RankStats:
    values = list(ranks)
    if not values:
        return RankStats(games=0, avg_rank=None, win_rate=None, top3_rate=None)
    count = len(values)
    return RankStats(
        games=count,
        avg_rank=sum(values) / count,
        win_rate=sum(rank == 1 for rank in values) / count,
        top3_rate=sum(rank <= TOP_RANKS for rank in values) / count,
    )


def _targetGames(
    conn: sqlite3.Connection,
    *,
    modes: Collection[int],
    since: str | None,
    require_participants: bool,
) -> list[_Game]:
    mode_list = sorted(set(modes) - {MODE_COBALT})
    if not mode_list:
        return []
    conditions = [
        f"matching_mode IN ({','.join('?' for _ in mode_list)})",
        "my_game_rank IS NOT NULL",
    ]
    params: list[object] = list(mode_list)
    if since is not None:
        conditions.append("unixepoch(start_dtm) >= unixepoch(?)")
        params.append(since)
    if require_participants:
        conditions.append("detail_status = ?")
        params.append(repo.DETAIL_COMPLETE)
    rows = conn.execute(
        f"""
        SELECT game_id, start_dtm, my_character_num, my_game_rank
        FROM my_games
        WHERE {" AND ".join(conditions)}
        """,
        params,
    ).fetchall()
    return [
        _Game(row["game_id"], row["start_dtm"], row["my_character_num"], row["my_game_rank"])
        for row in rows
    ]


def _characterPairs(
    conn: sqlite3.Connection, relation: str, *, exclude_bots: bool
) -> dict[int, set[int]]:
    """{game_id: その試合で relation の側にいたキャラの番号の集合}(キャラが分からない行は除く)。"""
    rows = conn.execute(
        f"""
        SELECT DISTINCT e.game_id, e.character_num
        FROM encounters e
        WHERE e.relation = :relation
          AND e.character_num IS NOT NULL
          AND {BOT_FILTER}
        """,
        {"relation": relation, "exclude_bots": int(exclude_bots)},
    ).fetchall()
    pairs: dict[int, set[int]] = defaultdict(set)
    for row in rows:
        pairs[row["game_id"]].add(row["character_num"])
    return pairs


def _groupKey(view: str, game: _Game) -> int | None:
    if view == VIEW_MY_CHARACTER:
        return game.my_character_num
    started = datetime.fromisoformat(game.start_dtm)
    if view == VIEW_HOUR:
        return started.hour
    return started.weekday()


def _sortRows(rows: list[StatsRow]) -> list[StatsRow]:
    return sorted(rows, key=lambda row: (-row.stats.games, row.key is None, row.key or 0))


def computeStats(
    conn: sqlite3.Connection,
    view: str,
    *,
    modes: Collection[int],
    since: str | None,
    exclude_bots: bool,
) -> StatsTable:
    """切り口(VIEW_...)ごとに集計する。

    modes: 数える試合のモード(Cobalt は除く)。
    since: 開始日時がこの日時(オフセット付きの ISO 8601)以降の試合だけ(None なら全部)。
    exclude_bots: 味方のキャラ、敵のキャラで、bot を除くか。
    """
    if view not in VIEWS:
        raise ValueError(f"知らない切り口です: {view}")
    games = _targetGames(
        conn, modes=modes, since=since, require_participants=view in PARTICIPANT_VIEWS
    )
    overall = StatsRow(key=None, name=None, stats=summarizeRanks(game.my_rank for game in games))
    groups: dict[int | None, list[int]] = defaultdict(list)
    if view in PARTICIPANT_VIEWS:
        relation = "ally" if view == VIEW_ALLY_CHARACTER else "enemy"
        pairs = _characterPairs(conn, relation, exclude_bots=exclude_bots)
        for game in games:
            for character_num in pairs.get(game.game_id, ()):
                groups[character_num].append(game.my_rank)
    else:
        for game in games:
            groups[_groupKey(view, game)].append(game.my_rank)

    names = (
        repo.loadCharacterNames(conn)
        if view in PARTICIPANT_VIEWS or view == VIEW_MY_CHARACTER
        else {}
    )
    rows = [
        StatsRow(
            key=key,
            name=names.get(key) if key is not None else None,
            stats=summarizeRanks(ranks),
            share=len(ranks) / len(games) if view == VIEW_ENEMY_CHARACTER and games else None,
        )
        for key, ranks in groups.items()
    ]
    return StatsTable(view=view, overall=overall, rows=_sortRows(rows))
