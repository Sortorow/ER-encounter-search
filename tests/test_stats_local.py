"""成績の集計(core/stats_local.py)のテスト。小さな DB を作り、手で計算した値と比べる。"""

import pytest

from er_encounter_search.core.stats_local import (
    VIEW_ALLY_CHARACTER,
    VIEW_ENEMY_CHARACTER,
    VIEW_HOUR,
    VIEW_KILLED,
    VIEW_KILLED_BY,
    VIEW_MY_CHARACTER,
    VIEW_PARTY,
    VIEW_WEEKDAY,
    CountRow,
    OwnAverages,
    RankStats,
    computeCounts,
    computeStats,
    summarizeRanks,
)
from er_encounter_search.store import db, name_repo
from er_encounter_search.store.game_filter import GameFilter
from game_data import ACCOUNT_ID, addGame, player

NORMAL_AND_RANK = (2, 3)


# 自分の成績(偽の値)。保存した後の形(内訳は、キャラの番号の文字列から回数への辞書)
STATS_G1 = {
    "playerKill": 4,
    "playerAssistant": 2,
    "playerDeaths": 1,
    "damageToPlayer": 10000,
    "preMade": 2,
    "killDetails": {"30": 2, "40": 1},
    "deathDetails": {"30": 1},
}
STATS_G2 = {
    "playerKill": 2,
    "playerAssistant": 6,
    "playerDeaths": 1,
    "damageToPlayer": 5000,
    "preMade": 1,
    "killDetails": {"30": 1, "50": 1},
    "deathDetails": {"50": 1},
}
# アシストがない(その値だけ、平均から外す)
STATS_G4 = {
    "playerKill": 0,
    "playerDeaths": 2,
    "damageToPlayer": 3000,
    "preMade": 3,
    "killDetails": {},
    "deathDetails": {"30": 1, "60": 1},
}
# 順位がない試合(順位の切り口では数えないが、回数の切り口では数える)
STATS_G5 = {"playerKill": 1, "killDetails": {"30": 1}, "deathDetails": {}}
# Cobalt(どこにも数えない)
STATS_G6 = {"playerKill": 9, "killDetails": {"30": 5}, "deathDetails": {"30": 1}}


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    addSampleGames(connection)
    yield connection
    connection.close()


def addSampleGames(conn) -> None:
    """手で計算しやすい7試合。

    G1 木 21時 Normal 自分10 #1 取得済み 味方20 敵30×2(別のチーム) 敵40(bot)
    G2 金 09時 Rank   自分10 #3 取得済み 味方20 敵30
    G3 金 21時 Normal 自分11 #5 取得済み 味方21 敵40
    G4 土 21時 Normal 自分10 #6 未取得
    G5 土      Normal 自分10 順位なし 取得済み(どこにも数えない)
    G6 土      Cobalt 自分10 #1(どこにも数えない)
    G7 土 13時 Normal 自分12 #2 未取得(UTC のオフセットで保存。+09:00 に直すと22時)

    自分の成績(偽の値)があるのは G1、G2、G4、G5、G6。中身は STATS_G1 などを参照。
    """
    addGame(
        conn,
        1,
        "2026-12-10T21:00:00+09:00",
        mode=2,
        my_character=10,
        my_rank=1,
        own_stats=STATS_G1,
        participants=[
            player("A1", "ally", 1, team=1, character_num=20),
            player("E1", "enemy", 2, team=3, character_num=30),
            player("E2", "enemy", 3, team=4, character_num=30),
            player("E3", "enemy", 4, team=5, character_num=40, ml_bot=True),
        ],
    )
    addGame(
        conn,
        2,
        "2026-12-11T09:30:00+09:00",
        mode=3,
        my_character=10,
        my_rank=3,
        own_stats=STATS_G2,
        participants=[
            player("A2", "ally", 3, team=1, character_num=20),
            player("E4", "enemy", 1, team=2, character_num=30),
        ],
    )
    addGame(
        conn,
        3,
        "2026-12-11T21:10:00+09:00",
        mode=2,
        my_character=11,
        my_rank=5,
        participants=[
            player("A3", "ally", 5, team=1, character_num=21),
            player("E5", "enemy", 1, team=2, character_num=40),
        ],
    )
    addGame(
        conn,
        4,
        "2026-12-12T21:59:00+09:00",
        mode=2,
        my_character=10,
        my_rank=6,
        own_stats=STATS_G4,
    )
    addGame(
        conn,
        5,
        "2026-12-12T10:00:00+09:00",
        mode=2,
        my_character=10,
        my_rank=None,
        own_stats=STATS_G5,
        participants=[player("E6", "enemy", 1, team=2, character_num=30)],
    )
    addGame(
        conn,
        6,
        "2026-12-12T11:00:00+09:00",
        mode=6,
        my_character=10,
        my_rank=1,
        own_stats=STATS_G6,
    )
    addGame(conn, 7, "2026-12-12T13:30:00+00:00", mode=2, my_character=12, my_rank=2)
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn, {name_repo.KIND_CHARACTER: {10: "ビヒョン", 20: "アヤ"}}, "/l10n/x.txt"
        )


def stats(games: int, ranks_sum: int, wins: int, top3: int) -> RankStats:
    return RankStats(
        games=games, avg_rank=ranks_sum / games, win_rate=wins / games, top3_rate=top3 / games
    )


def compute(conn, view, *, modes=NORMAL_AND_RANK, since=None, exclude_bots=True):
    return computeStats(
        conn,
        view,
        GameFilter(modes=modes, since=since, account_id=ACCOUNT_ID),
        exclude_bots=exclude_bots,
    )


def rowsByKey(table) -> dict:
    return {row.key: row for row in table.rows}


def testSummarizeRanks():
    assert summarizeRanks([1, 3, 6]) == stats(3, 10, 1, 2)
    assert summarizeRanks([]) == RankStats(games=0, avg_rank=None, win_rate=None, top3_rate=None)


def testMyCharacterCountsGamesWithMyRankExceptCobalt(conn):
    table = compute(conn, VIEW_MY_CHARACTER)

    # 対象: G1、G2、G3、G4、G7(G5 は順位なし、G6 は Cobalt)。順位 1、3、5、6、2
    assert table.overall.stats == stats(5, 17, 1, 3)
    assert [row.key for row in table.rows] == [10, 11, 12]  # 試合数の多い順、同じなら番号の順
    rows = rowsByKey(table)
    assert rows[10].stats == stats(3, 10, 1, 2)
    assert rows[10].name == "ビヒョン"
    assert rows[11].stats == stats(1, 5, 0, 0)
    # 名前を取得していないキャラは None(画面では番号を出す)
    assert rows[11].name is None
    assert rows[12].stats == stats(1, 2, 0, 1)
    assert all(row.share is None for row in table.rows)


def testCobaltIsNotCountedEvenWhenAsked(conn):
    table = compute(conn, VIEW_MY_CHARACTER, modes=(2, 3, 6))
    assert table.overall.stats.games == 5
    empty = compute(conn, VIEW_MY_CHARACTER, modes=(6,))
    assert empty.overall.stats == RankStats(0, None, None, None)
    assert empty.rows == []


def testModeAndSinceFilters(conn):
    assert compute(conn, VIEW_MY_CHARACTER, modes=(3,)).overall.stats == stats(1, 3, 0, 1)
    # 境目と同じ時刻に始まった試合(G2)は数える。G1 は前日なので数えない
    since = "2026-12-11T00:30:00+00:00"  # = 09:30 +09:00(G2 の開始と同じ時刻。オフセットは別)
    table = compute(conn, VIEW_MY_CHARACTER, since=since)
    assert table.overall.stats == stats(4, 3 + 5 + 6 + 2, 0, 2)


def testAllyCharactersCountOnlyGamesWithParticipants(conn):
    table = compute(conn, VIEW_ALLY_CHARACTER)

    # 対象: 参加者を取得済みで、自分の順位がある G1、G2、G3。順位 1、3、5
    assert table.overall.stats == stats(3, 9, 1, 2)
    rows = rowsByKey(table)
    assert rows[20].stats == stats(2, 4, 1, 2)
    assert rows[20].name == "アヤ"
    assert rows[21].stats == stats(1, 5, 0, 0)
    assert [row.key for row in table.rows] == [20, 21]


def testEnemyCharactersCountEachGameOnceAndShowShare(conn):
    table = compute(conn, VIEW_ENEMY_CHARACTER)

    rows = rowsByKey(table)
    # キャラ30は G1 に2人いるが1試合と数える。G1 と G2 の2試合(対象の3試合のうち)
    assert rows[30].stats == stats(2, 4, 1, 2)
    assert rows[30].share == pytest.approx(2 / 3)
    # キャラ40は、G1 では bot なので除く。G3 の1試合だけ
    assert rows[40].stats == stats(1, 5, 0, 0)
    assert rows[40].share == pytest.approx(1 / 3)
    assert table.overall.share is None


def testEnemyCharactersIncludeBotsWhenAsked(conn):
    rows = rowsByKey(compute(conn, VIEW_ENEMY_CHARACTER, exclude_bots=False))
    assert rows[40].stats == stats(2, 6, 1, 1)
    assert rows[40].share == pytest.approx(2 / 3)


def testHourUsesTheStoredOffset(conn):
    table = compute(conn, VIEW_HOUR)

    rows = rowsByKey(table)
    # 21時: G1、G3、G4。G7 は保存したオフセット(+00:00)のまま13時(22時にはしない)
    assert rows[21].stats == stats(3, 12, 1, 1)
    assert rows[9].stats == stats(1, 3, 0, 1)
    assert rows[13].stats == stats(1, 2, 0, 1)
    assert 22 not in rows
    assert [row.key for row in table.rows] == [21, 9, 13]
    assert all(row.name is None for row in table.rows)


def testWeekdayIsMondayZero(conn):
    table = compute(conn, VIEW_WEEKDAY)

    rows = rowsByKey(table)
    # 2026-12-10 は木曜日(3)。金曜日は G2、G3。土曜日は G4、G7
    assert rows[3].stats == stats(1, 1, 1, 1)
    assert rows[4].stats == stats(2, 8, 0, 1)
    assert rows[5].stats == stats(2, 8, 0, 1)
    assert [row.key for row in table.rows] == [4, 5, 3]


def testUnknownCharacterIsListedLast(conn):
    addGame(conn, 8, "2026-12-13T21:00:00+09:00", mode=2, my_character=None, my_rank=4)
    addGame(conn, 9, "2026-12-13T22:00:00+09:00", mode=2, my_character=None, my_rank=4)
    addGame(conn, 10, "2026-12-13T23:00:00+09:00", mode=2, my_character=11, my_rank=4)

    keys = [row.key for row in compute(conn, VIEW_MY_CHARACTER).rows]
    # 試合数は 10 が3、11 と None が2。同じ数なら、番号がない行を後に
    assert keys == [10, 11, None, 12]


def testEmptyDb():
    connection = db.openDb(":memory:")
    try:
        table = compute(connection, VIEW_ENEMY_CHARACTER)
        assert table.overall.stats.games == 0
        assert table.rows == []
    finally:
        connection.close()


def testUnknownViewIsRejected(conn):
    with pytest.raises(ValueError):
        compute(conn, "unknown")
    # 回数の切り口は computeCounts で数える(逆も同じ)
    with pytest.raises(ValueError):
        compute(conn, VIEW_KILLED)
    with pytest.raises(ValueError):
        computeCounts(
            conn, VIEW_PARTY, GameFilter(modes=NORMAL_AND_RANK, since=None, account_id=ACCOUNT_ID)
        )


# ---- 自分の成績を使う集計(PLAN_STATS.md 4.5節) ----


def testMyCharacterAveragesUseOnlyGamesWithStats(conn):
    table = compute(conn, VIEW_MY_CHARACTER)

    # 対象の G1、G2、G3、G4、G7 のうち、成績があるのは G1、G2、G4(どれもキャラ10)
    # アシストは G4 にないので、G1 と G2 だけで出す
    expected = OwnAverages(games=3, kills=6 / 3, assists=8 / 2, deaths=4 / 3, damage=18000 / 3)
    assert table.overall.averages == expected
    rows = rowsByKey(table)
    assert rows[10].averages == expected
    # 成績がないキャラは、平均を出さない
    assert rows[11].averages == OwnAverages(0, None, None, None, None)


def testPartyUsesSavedPreMadeAndUnknownWithoutStats(conn):
    table = compute(conn, VIEW_PARTY)

    rows = rowsByKey(table)
    assert rows[1].stats == stats(1, 3, 0, 1)  # G2
    assert rows[2].stats == stats(1, 1, 1, 1)  # G1
    assert rows[3].stats == stats(1, 6, 0, 0)  # G4
    # 成績がない G3(#5)と G7(#2)は、人数が分からない
    assert rows[None].stats == stats(2, 7, 0, 1)
    assert all(row.name is None for row in table.rows)
    assert table.overall.stats.games == 5


def testPartyIgnoresUnexpectedPreMade(conn):
    # 0(bot の値)、小数、真偽値(json_extract では 1 になる)、文字列は、人数が分からない扱い
    unexpected = [0, 2.5, True, "2"]
    for offset, value in enumerate(unexpected):
        addGame(
            conn,
            8 + offset,
            f"2026-12-13T{20 + offset}:00:00+09:00",
            mode=2,
            my_rank=4,
            own_stats={"preMade": value},
        )

    rows = rowsByKey(compute(conn, VIEW_PARTY))
    assert rows[None].stats.games == 2 + len(unexpected)
    assert rows[1].stats.games == 1  # True を1人と数えていない


def testAveragesIgnoreValuesThatAreNotNumbers(conn):
    addGame(
        conn,
        8,
        "2026-12-13T21:00:00+09:00",
        mode=2,
        my_rank=4,
        my_character=20,
        own_stats={"playerKill": True, "playerAssistant": "3", "playerDeaths": 2.5},
    )

    rows = rowsByKey(compute(conn, VIEW_MY_CHARACTER))
    # 真偽値(json_extract では 1 になる)と文字列は平均に入れない。小数はそのまま使う
    assert rows[20].averages == OwnAverages(1, None, None, 2.5, None)


def countRows(table) -> dict:
    return {row.key: row for row in table.rows}


def testKilledCharactersCountKillDetails(conn):
    table = computeCounts(
        conn, VIEW_KILLED, GameFilter(modes=NORMAL_AND_RANK, since=None, account_id=ACCOUNT_ID)
    )

    # 対象: 成績がある G1、G2、G4、G5(順位がなくても数える)。G6 は Cobalt なので数えない
    assert (table.games, table.participant_games) == (4, 3)  # G4 は参加者が未取得
    # 30 は G1 で2回、G2 と G5 で1回ずつ。40 は G1 の bot(内訳では見分けられないので数える)
    assert [row.key for row in table.rows] == [30, 40, 50]  # 回数の多い順、同じなら番号の順
    rows = countRows(table)
    # 敵にいた試合は、参加者を取得済みの G1、G2、G5 で数える。bot も含める
    assert rows[30] == CountRow(30, None, 4, pytest.approx(4 / 6), 3)
    assert rows[40] == CountRow(40, None, 1, pytest.approx(1 / 6), 1)
    # 敵にいたことがない(参加者を取得していない試合で倒した、など)なら 0
    assert rows[50].appeared == 0
    assert table.overall == CountRow(None, None, 6, 1.0, 3)


def testKilledByCharactersCountDeathDetails(conn):
    table = computeCounts(
        conn, VIEW_KILLED_BY, GameFilter(modes=NORMAL_AND_RANK, since=None, account_id=ACCOUNT_ID)
    )

    rows = countRows(table)
    assert [row.key for row in table.rows] == [30, 50, 60]
    assert (rows[30].count, rows[50].count, rows[60].count) == (2, 1, 1)
    assert rows[30].share == pytest.approx(2 / 4)
    assert table.overall.count == 4


def testCountsUseModeAndSinceFilters(conn):
    rank_only = computeCounts(
        conn, VIEW_KILLED, GameFilter(modes=(3,), since=None, account_id=ACCOUNT_ID)
    )
    assert {row.key: row.count for row in rank_only.rows} == {30: 1, 50: 1}
    assert rank_only.games == 1

    since = "2026-12-12T00:00:00+09:00"  # G4 と G5 だけ
    recent = computeCounts(
        conn, VIEW_KILLED, GameFilter(modes=NORMAL_AND_RANK, since=since, account_id=ACCOUNT_ID)
    )
    assert {row.key: row.count for row in recent.rows} == {30: 1}
    assert (recent.games, recent.participant_games) == (2, 1)


def testCountsIgnoreUnexpectedDetails(conn):
    details = {"x": 1, "31": "2", "32": 0, "33": True, "34": 2}
    addGame(conn, 8, "2026-12-13T21:00:00+09:00", own_stats={"killDetails": details})
    addGame(conn, 9, "2026-12-13T22:00:00+09:00", own_stats={"killDetails": [30]})

    rows = countRows(
        computeCounts(
            conn, VIEW_KILLED, GameFilter(modes=NORMAL_AND_RANK, since=None, account_id=ACCOUNT_ID)
        )
    )
    assert rows[34].count == 2
    assert not {31, 32, 33} & set(rows)


def testCountsWithoutParticipantsOrStats():
    connection = db.openDb(":memory:")
    try:
        empty = computeCounts(
            connection,
            VIEW_KILLED,
            GameFilter(modes=NORMAL_AND_RANK, since=None, account_id=ACCOUNT_ID),
        )
        assert (empty.games, empty.rows) == (0, [])
        assert empty.overall == CountRow(None, None, 0, None, 0)

        # 成績はあるが、参加者を取得した試合がない: 敵にいた試合は出せない
        addGame(connection, 1, own_stats={"killDetails": {"30": 1}})
        table = computeCounts(
            connection,
            VIEW_KILLED,
            GameFilter(modes=NORMAL_AND_RANK, since=None, account_id=ACCOUNT_ID),
        )
        assert table.rows[0].appeared is None
        assert table.overall.appeared == 0
    finally:
        connection.close()
