"""成績の集計(core/stats_local.py)のテスト。小さな DB を作り、手で計算した値と比べる。"""

import pytest

from er_encounter_search.core.stats_local import (
    VIEW_ALLY_CHARACTER,
    VIEW_ENEMY_CHARACTER,
    VIEW_HOUR,
    VIEW_MY_CHARACTER,
    VIEW_WEEKDAY,
    RankStats,
    computeStats,
    summarizeRanks,
)
from er_encounter_search.store import db, repo
from game_data import addGame, player

NORMAL_AND_RANK = (2, 3)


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
    """
    addGame(
        conn,
        1,
        "2026-12-10T21:00:00+09:00",
        mode=2,
        my_character=10,
        my_rank=1,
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
    addGame(conn, 4, "2026-12-12T21:59:00+09:00", mode=2, my_character=10, my_rank=6)
    addGame(
        conn,
        5,
        "2026-12-12T10:00:00+09:00",
        mode=2,
        my_character=10,
        my_rank=None,
        participants=[player("E6", "enemy", 1, team=2, character_num=30)],
    )
    addGame(conn, 6, "2026-12-12T11:00:00+09:00", mode=6, my_character=10, my_rank=1)
    addGame(conn, 7, "2026-12-12T13:30:00+00:00", mode=2, my_character=12, my_rank=2)
    with db.transaction(conn):
        repo.replaceGameNames(
            conn, {repo.KIND_CHARACTER: {10: "ビヒョン", 20: "アヤ"}}, "/l10n/x.txt"
        )


def stats(games: int, ranks_sum: int, wins: int, top3: int) -> RankStats:
    return RankStats(
        games=games, avg_rank=ranks_sum / games, win_rate=wins / games, top3_rate=top3 / games
    )


def compute(conn, view, *, modes=NORMAL_AND_RANK, since=None, exclude_bots=True):
    return computeStats(conn, view, modes=modes, since=since, exclude_bots=exclude_bots)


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
        compute(conn, "party")
