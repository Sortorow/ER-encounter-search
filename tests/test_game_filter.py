"""自分の試合を絞り込む条件(store/game_filter.py)のテスト。"""

import pytest

from er_encounter_search.core.stats_local import VIEW_MY_CHARACTER, computeStats
from er_encounter_search.domain import MODE_COBALT, MODE_NORMAL, MODE_RANK
from er_encounter_search.store import db
from er_encounter_search.store.game_filter import GameFilter, whereClause
from er_encounter_search.store.game_repo import listMyGames, summarizeGames
from game_data import ACCOUNT_ID, addGame

# シーズンの境目(前のシーズンの終わりと、次のシーズンの始まり)
SEASON_START = "2026-12-01T00:00:00+09:00"
SEASON_END = "2026-12-15T00:00:00+09:00"


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    addGame(connection, 1, "2026-11-30T23:59:59+09:00", mode=MODE_NORMAL, my_rank=1)
    addGame(connection, 2, SEASON_START, mode=MODE_RANK, my_rank=2)
    # 終わりより前(2026-12-14 23:30 +09:00)。文字列として比べると、順番が逆になる
    addGame(connection, 3, "2026-12-14T14:30:00+00:00", mode=MODE_NORMAL, my_rank=8)
    addGame(connection, 4, SEASON_END, mode=MODE_RANK, my_rank=4)
    addGame(connection, 5, "2026-12-10T21:00:00+09:00", mode=MODE_COBALT, my_rank=1)
    addGame(connection, 6, "2026-12-11T21:00:00+09:00", mode=MODE_NORMAL, my_rank=None)
    yield connection
    connection.close()


def ids(conn, **conditions) -> set[int]:
    return {
        game.game_id for game in listMyGames(conn, GameFilter(**conditions, account_id=ACCOUNT_ID))
    }


def testNoConditionsMatchEverything(conn):
    assert GameFilter(account_id=None).toSql() == ([], {})
    assert whereClause([]) == ""
    assert ids(conn) == {1, 2, 3, 4, 5, 6}


def testRangeIncludesTheStartAndExcludesTheEnd(conn):
    """シーズンの境目ちょうどの試合は、始まるほうのシーズンにだけ入る。"""
    assert ids(conn, since=SEASON_START, until=SEASON_END) == {2, 3, 5, 6}
    assert ids(conn, until=SEASON_START) == {1}
    assert ids(conn, since=SEASON_END) == {4}


def testModes(conn):
    assert ids(conn, modes=(MODE_RANK, MODE_COBALT, MODE_RANK)) == {2, 4, 5}
    # 空の組は「どのモードでもない」。絞り込まないのは None
    assert ids(conn, modes=()) == set()
    assert ids(conn, excluded_modes={MODE_COBALT}) == {1, 2, 3, 4, 6}
    assert ids(conn, modes=(MODE_RANK, MODE_COBALT), excluded_modes={MODE_COBALT}) == {2, 4}


def testConditionsAreCombined(conn):
    assert ids(conn, max_rank=2) == {1, 2, 5}
    assert ids(conn, since=SEASON_START, until=SEASON_END, max_rank=2, modes=(MODE_RANK,)) == {2}
    assert ids(conn, character_num=999) == set()


def testStatsUseTheEndOfTheRange(conn):
    """成績でも、始まりと終わりの両方で絞り込める(順位を数えないモードは除く)。"""
    season = GameFilter(since=SEASON_START, until=SEASON_END, account_id=ACCOUNT_ID)
    table = computeStats(conn, VIEW_MY_CHARACTER, season, exclude_bots=True)

    # Cobalt の G5 と、順位がない G6 は数えない
    assert table.overall.stats.games == 2
    assert table.overall.stats.avg_rank == 5


def testSummaryCountsTheFilteredGames(conn):
    summary = summarizeGames(
        conn, GameFilter(until=SEASON_END, account_id=ACCOUNT_ID), older_than=SEASON_START
    )
    assert (summary.game_count, summary.older_than_count) == (5, 1)
