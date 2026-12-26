"""RP の推移(core/rp_history.py)と、グラフの座標の計算(gui/rp_chart.py)のテスト。"""

import pytest

from er_encounter_search.core.rp_history import loadRpHistory
from er_encounter_search.gui import rp_chart
from er_encounter_search.store import db
from er_encounter_search.store.game_filter import GameFilter
from game_data import ACCOUNT_ID, addGame


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


def rpStats(before: int, in_game: int, cost: int = -24) -> dict:
    gain = in_game + cost
    return {
        "mmrBefore": before,
        "mmrAfter": before + gain,
        "mmrGain": gain,
        "mmrGainInGame": in_game,
        "mmrLossEntryCost": cost,
    }


def addRank(conn, game_id: int, day: str, stats: dict | None):
    addGame(conn, game_id, f"2026-{day}:00:00+09:00", mode=3, own_stats=stats)


def testHistoryIsOldestFirstAndUsesOnlyRankGames(conn):
    addRank(conn, 3, "12-02T21", rpStats(3030, 4))
    addRank(conn, 1, "12-01T21", rpStats(3000, 54))
    addGame(conn, 2, "2026-12-01T22:00:00+09:00", mode=2, own_stats={"mmrAfter": 9999})
    history = loadRpHistory(conn, GameFilter(account_id=ACCOUNT_ID))
    assert [(p.game.game_id, p.rp) for p in history.points] == [(1, 3030), (3, 3010)]
    game = history.points[0].game
    assert (game.gain, game.gain_in_game, game.entry_cost) == (30, 54, -24)
    assert history.total_gain == 10


def testGamesWithoutRpAreCountedNotFilled(conn):
    addRank(conn, 1, "12-01T21", None)
    addRank(conn, 2, "12-01T22", {"playerKill": 3})
    addRank(conn, 3, "12-01T23", rpStats(3000, 54) | {"mmrAfter": "3030"} | {"mmrAfter": True})
    addRank(conn, 4, "12-02T21", rpStats(3000, 54))
    history = loadRpHistory(conn, GameFilter(account_id=ACCOUNT_ID))
    assert [p.game.game_id for p in history.points] == [4]
    assert history.without_rp == 3


def testLineIsCutWhereRpDoesNotContinue(conn):
    addRank(conn, 1, "12-01T20", rpStats(3000, 54))  # → 3030
    addRank(conn, 2, "12-01T21", rpStats(3030, 4))  # → 3010
    addRank(conn, 3, "12-01T22", rpStats(1500, 54))  # シーズンの切り替わり
    without_before = rpStats(1530, 54)
    del without_before["mmrBefore"]  # 増減から計算できる
    addRank(conn, 4, "12-01T23", without_before)
    history = loadRpHistory(conn, GameFilter(account_id=ACCOUNT_ID))
    assert [p.follows_previous for p in history.points] == [False, True, False, True]
    # 切り替わりで下がった分は、期間の増減に入らない
    assert history.total_gain == 30 - 20 + 30 + 30


def testIdleDaysAreCountedByDate(conn):
    addRank(conn, 1, "12-01T23", rpStats(3000, 24))
    addRank(conn, 2, "12-03T01", rpStats(3000, 24))  # 2日
    addRank(conn, 3, "12-06T00", rpStats(3000, 24))  # 3日
    addRank(conn, 4, "12-16T00", rpStats(3000, 24))
    points = loadRpHistory(conn, GameFilter(account_id=ACCOUNT_ID)).points
    assert [p.idle_days for p in points] == [0, 2, 3, 10]
    assert [p.is_after_break for p in points] == [False, False, True, True]


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        (2990, 3260, [2900, 3000, 3100, 3200, 3300]),
        (3010, 3030, [3010, 3020, 3030]),
        (3000, 3000, [3000, 3010]),
        (0, 7400, [0, 2000, 4000, 6000, 8000]),
        (-5, 12, [-10, 0, 10, 20]),
    ],
)
def testRpTicksAreRoundNumbersCoveringTheRange(low, high, expected):
    assert rp_chart.rpTicks(low, high) == expected


def testGamesAreEvenlySpacedFromLeftToRight():
    assert [rp_chart.gameX(i, 5, 100, 500) for i in range(5)] == [100, 200, 300, 400, 500]
    assert rp_chart.gameX(0, 1, 100, 500) == 300  # 1試合だけなら真ん中


def testNearestGameIsClampedToTheEnds():
    assert [rp_chart.nearestGame(x, 5, 100, 500) for x in (0, 149, 151, 499, 999)] == [
        0, 0, 1, 4, 4,
    ]  # fmt: skip
    assert rp_chart.nearestGame(300, 1, 100, 500) == 0


def testLabelsDoNotOverlapOrStickOut():
    labels = [(10.0, 40.0), (30.0, 40.0), (60.0, 40.0), (90.0, 40.0), (130.0, 40.0), (190.0, 40.0)]
    # 1つ目と最後は端からはみ出す。90 は 30 と重ならないが、60 は重なる
    assert rp_chart.pickLabels(labels, left=0, right=200, gap=10) == [1, 3]


def testDateLabelsMarkTheFirstGameOfEachDay(conn):
    for game_id, day in enumerate(("12-01T20", "12-01T21", "12-03T20"), start=1):
        addRank(conn, game_id, day, rpStats(3000, 24))
    points = loadRpHistory(conn, GameFilter(account_id=ACCOUNT_ID)).points
    assert rp_chart.dateLabels(points) == [(0, "12/01"), (2, "12/03")]
    addGame(conn, 9, "2027-01-02T20:00:00+09:00", mode=3, own_stats=rpStats(3000, 24))
    points = loadRpHistory(conn, GameFilter(account_id=ACCOUNT_ID)).points
    assert rp_chart.dateLabels(points)[-1] == (3, "2027/01/02")
