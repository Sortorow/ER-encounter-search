"""成績の集計。docs/PLAN_STATS.md 3.2節と4.5節。

順位の切り口(computeStats)は、自分の順位から試合数、平均順位、1位率、3位以内率を出す。
あわせて、自分の成績(account_game_stats)がある試合だけで、平均のキル、アシスト、デス、ダメージを出す。

- 自分のキャラ、パーティの人数、時間帯、曜日: 自分の順位がある試合を数える。
  パーティの人数は成績の preMade。成績がない試合は、人数が分からない(key が None)。
- 味方のキャラ、敵のキャラ: 参加者を取得済みで、自分の順位がある試合を数える。
  同じ試合に同じキャラが2人以上いても、1試合と数える。bot は exclude_bots に従って除く。
  敵のキャラには、対象の試合のうち、そのキャラが敵にいた試合の割合も出す。
- 1位率は、順位が1の試合の割合(victory は保存していないため)。
- 時刻と曜日は、保存しているオフセットのままの時刻で数える(UTC に直さない)。
- 順位を数えないモード(domain.UNRANKED_MODES。Cobalt)は、絞り込みで選ばれていても除く。

回数の切り口(computeCounts)は、自分が倒したキャラ(killDetails)と、自分を倒したキャラ
(deathDetails)の回数を数える。
- 対象は、自分の成績がある試合(順位は使わない)。bot を倒した分も入る(成績の内訳では見分けられない)。
- 敵にいた試合の数は、対象の試合のうち参加者を取得済みの試合で数える。回数に合わせて bot も含める。
"""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime

from er_encounter_search.domain import RELATION_ALLY, RELATION_ENEMY, TOP_RANKS, UNRANKED_MODES
from er_encounter_search.store import game_repo, name_repo, participant_repo
from er_encounter_search.store.game_filter import GameFilter
from er_encounter_search.store.game_repo import RankedGame

VIEW_MY_CHARACTER = "my_character"
VIEW_ALLY_CHARACTER = "ally_character"
VIEW_ENEMY_CHARACTER = "enemy_character"
VIEW_PARTY = "party"
VIEW_HOUR = "hour"
VIEW_WEEKDAY = "weekday"
VIEW_KILLED = "killed_character"
VIEW_KILLED_BY = "killed_by_character"
# 順位の切り口(computeStats)
VIEWS = (
    VIEW_MY_CHARACTER,
    VIEW_ALLY_CHARACTER,
    VIEW_ENEMY_CHARACTER,
    VIEW_PARTY,
    VIEW_HOUR,
    VIEW_WEEKDAY,
)
# 回数の切り口(computeCounts)と、数える成績のキー
COUNT_VIEWS = {VIEW_KILLED: "killDetails", VIEW_KILLED_BY: "deathDetails"}
# 参加者を使う切り口(対象は、参加者を取得済みの試合)
PARTICIPANT_VIEWS = frozenset({VIEW_ALLY_CHARACTER, VIEW_ENEMY_CHARACTER})
# キャラごとに分ける切り口(名前の辞書を引く)
CHARACTER_VIEWS = frozenset(
    {VIEW_MY_CHARACTER, VIEW_ALLY_CHARACTER, VIEW_ENEMY_CHARACTER, VIEW_KILLED, VIEW_KILLED_BY}
)


@dataclass(frozen=True)
class RankStats:
    """自分の順位の集計。試合が0なら、率と平均は None。"""

    games: int
    avg_rank: float | None
    win_rate: float | None  # 1位の割合(0〜1)
    top3_rate: float | None  # 3位以内の割合(0〜1)


@dataclass(frozen=True)
class OwnAverages:
    """自分の成績の平均(1試合あたり)。games は、そのうち成績がある試合の数。

    平均は、その値がある試合だけで出す。成績がある試合がなければ None。
    """

    games: int
    kills: float | None
    assists: float | None
    deaths: float | None
    damage: float | None


@dataclass(frozen=True)
class StatsRow:
    """集計の1行。

    key は、キャラの切り口ならキャラの番号(分からなければ None)、パーティの人数なら人数
    (分からなければ None)、時間帯なら時(0〜23)、曜日なら 0(月)〜6(日)。全体の行は None。
    """

    key: int | None
    name: str | None  # キャラの名前(名前を取得していなければ None)。キャラの切り口だけ
    stats: RankStats
    share: float | None = None  # 敵のキャラだけ: 対象の試合のうち、そのキャラが敵にいた割合
    averages: OwnAverages | None = None


@dataclass(frozen=True)
class StatsTable:
    view: str
    overall: StatsRow  # 対象の試合すべて(比べる基準)
    rows: list[StatsRow]  # 試合数の多い順。同じなら key の順(None は最後)


@dataclass(frozen=True)
class CountRow:
    """回数の切り口の1行。key はキャラの番号、全体の行は None。

    share は、回数の合計のうち、この行の分の割合。appeared は、対象の試合のうち参加者を
    取得済みの試合で、そのキャラが敵にいた試合の数(全体の行は、参加者を取得済みの試合の数)。
    数える試合がなければ None。
    """

    key: int | None
    name: str | None
    count: int
    share: float | None
    appeared: int | None


@dataclass(frozen=True)
class CountTable:
    view: str
    games: int  # 対象の試合(自分の成績がある試合)の数
    participant_games: int  # そのうち、参加者を取得済みの試合の数
    overall: CountRow
    rows: list[CountRow]  # 回数の多い順。同じなら key の順


# 平均を出す成績のキー(OwnAverages の順)
AVERAGE_KEYS = ("playerKill", "playerAssistant", "playerDeaths", "damageToPlayer")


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


def summarizeOwn(games: Iterable[RankedGame]) -> OwnAverages:
    with_stats = [game for game in games if game.has_stats]
    averages: list[float | None] = []
    for index in range(len(AVERAGE_KEYS)):
        numbers = [game.numbers[index] for game in with_stats]
        values = [number for number in numbers if number is not None]
        averages.append(sum(values) / len(values) if values else None)
    return OwnAverages(len(with_stats), *averages)


def _withoutUnranked(game_filter: GameFilter) -> GameFilter:
    """順位を数えないモードの試合を除く条件にする。"""
    return replace(game_filter, excluded_modes={*game_filter.excluded_modes, *UNRANKED_MODES})


def _groupKey(view: str, game: RankedGame) -> int | None:
    if view == VIEW_MY_CHARACTER:
        return game.my_character_num
    if view == VIEW_PARTY:
        return game.pre_made
    started = datetime.fromisoformat(game.start_dtm)
    if view == VIEW_HOUR:
        return started.hour
    return started.weekday()


def _sortRows(rows: list[StatsRow]) -> list[StatsRow]:
    return sorted(rows, key=lambda row: (-row.stats.games, row.key is None, row.key or 0))


def computeStats(
    conn: sqlite3.Connection, view: str, game_filter: GameFilter, *, exclude_bots: bool
) -> StatsTable:
    """条件に合う試合を、切り口(VIEW_...)ごとに集計する。

    exclude_bots: 味方のキャラ、敵のキャラで、bot を除くか。
    """
    if view not in VIEWS:
        raise ValueError(f"知らない切り口です: {view}")
    game_filter = _withoutUnranked(game_filter)
    games = game_repo.listRankedGames(
        conn,
        game_filter,
        number_keys=AVERAGE_KEYS,
        require_participants=view in PARTICIPANT_VIEWS,
    )
    overall = StatsRow(
        key=None,
        name=None,
        stats=summarizeRanks(game.my_rank for game in games),
        averages=summarizeOwn(games),
    )
    groups: dict[int | None, list[RankedGame]] = defaultdict(list)
    if view in PARTICIPANT_VIEWS:
        relation = RELATION_ALLY if view == VIEW_ALLY_CHARACTER else RELATION_ENEMY
        characters = participant_repo.loadCharactersByGame(
            conn, relation, game_filter, exclude_bots=exclude_bots
        )
        for game in games:
            for character_num in characters.get(game.game_id, ()):
                groups[character_num].append(game)
    else:
        for game in games:
            groups[_groupKey(view, game)].append(game)

    names = name_repo.loadCharacterNames(conn) if view in CHARACTER_VIEWS else {}
    rows = [
        StatsRow(
            key=key,
            name=names.get(key) if key is not None else None,
            stats=summarizeRanks(game.my_rank for game in members),
            share=len(members) / len(games) if view == VIEW_ENEMY_CHARACTER and games else None,
            averages=summarizeOwn(members),
        )
        for key, members in groups.items()
    ]
    return StatsTable(view=view, overall=overall, rows=_sortRows(rows))


def _countsOf(value: object) -> dict[int, int]:
    """保存した内訳(キャラの番号の文字列から回数)を、数値の辞書にする。形が違うものは捨てる。"""
    if not isinstance(value, dict):
        return {}
    counts = {}
    for key, count in value.items():
        if str(key).isascii() and str(key).isdigit() and type(count) is int and count > 0:
            counts[int(key)] = count
    return counts


def computeCounts(conn: sqlite3.Connection, view: str, game_filter: GameFilter) -> CountTable:
    """条件に合う試合で、回数の切り口(COUNT_VIEWS)を数える。"""
    if view not in COUNT_VIEWS:
        raise ValueError(f"知らない切り口です: {view}")
    game_filter = _withoutUnranked(game_filter)
    games = game_repo.listStatValues(conn, game_filter, COUNT_VIEWS[view])
    counts: dict[int, int] = defaultdict(int)
    for game in games:
        for character_num, count in _countsOf(game.value).items():
            counts[character_num] += count
    participant_games = [game.game_id for game in games if game.has_participants]
    appeared: dict[int, int] = defaultdict(int)
    if participant_games:
        characters = participant_repo.loadCharactersByGame(
            conn, RELATION_ENEMY, game_filter, exclude_bots=False
        )
        for game_id in participant_games:
            for character_num in characters.get(game_id, ()):
                appeared[character_num] += 1

    total = sum(counts.values())
    names = name_repo.loadCharacterNames(conn)
    count_rows = [
        CountRow(
            key=key,
            name=names.get(key),
            count=count,
            share=count / total,
            appeared=appeared.get(key, 0) if participant_games else None,
        )
        for key, count in counts.items()
    ]
    count_rows.sort(key=lambda row: (-row.count, row.key))
    overall = CountRow(
        key=None,
        name=None,
        count=total,
        share=1.0 if total else None,
        appeared=len(participant_games),
    )
    return CountTable(
        view=view,
        games=len(games),
        participant_games=len(participant_games),
        overall=overall,
        rows=count_rows,
    )
