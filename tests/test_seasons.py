"""シーズンの期間(core/seasons.py、store/season_repo.py)のテスト。実際の API は呼ばない。"""

import pytest

from er_encounter_search.core.seasons import SeasonsError, parseSeasons, refreshSeasons
from er_encounter_search.display import formatSeason
from er_encounter_search.store import db, game_repo, season_repo
from er_encounter_search.store.game_filter import GameFilter
from er_encounter_search.store.season_repo import Season
from fakes import FakeErServer, makeClient, makeSeasonRow
from game_data import ACCOUNT_ID, addGame, useAccount

SEASONS = [
    Season(7, "Season21", "2026-08-13T12:00:00+09:00", "2026-11-12T09:00:00+09:00"),
    Season(8, "Pre-Season22", "2026-11-12T12:00:00+09:00", "2026-11-19T12:00:00+09:00"),
    Season(9, "Season22", "2026-11-19T12:00:00+09:00", "2027-02-18T09:00:00+09:00"),
]


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


def testRefreshSavesAndUpdatesTheTable(conn):
    server = FakeErServer({})
    refreshSeasons(makeClient(server), conn)
    assert season_repo.findSeasonAt(conn, "2026-11-01T00:00:00+09:00") == SEASONS[0]

    # 期間が延びたら新しい値にする。表からなくなったシーズンは残す
    server.game_data["Season"] = [
        makeSeasonRow(8, "Pre-Season22", "2026-11-13 12:00:00", "2026-11-19 12:00:00")
    ]
    refreshSeasons(makeClient(server), conn)
    assert season_repo.findSeasonAt(conn, "2026-11-12T20:00:00+09:00") is None
    assert season_repo.findSeasonAt(conn, "2026-11-01T00:00:00+09:00") == SEASONS[0]


def testUnreadableRowsAreSkipped(conn):
    good = makeSeasonRow(7, "Season21", "2026-08-13 12:00:00", "2026-11-12 09:00:00")
    bad = [
        {},
        good | {"seasonID": "7"},
        good | {"seasonID": True},
        good | {"seasonName": " "},
        good | {"seasonStart": None},
        good | {"seasonEnd": "soon"},
        good | {"seasonEnd": good["seasonStart"]},
    ]
    assert parseSeasons([*bad, good]) == SEASONS[:1]
    # オフセットが付くようになったら、それを使う
    [utc] = parseSeasons([good | {"seasonStart": "2026-08-13T03:00:00+00:00"}])
    assert utc.start_dtm == "2026-08-13T03:00:00+00:00"

    server = FakeErServer({}, game_data={"Season": bad})
    with pytest.raises(SeasonsError):
        refreshSeasons(makeClient(server), conn)


def testGamesBelongToTheSeasonTheyStartedIn(conn):
    """境目の試合が、両方に入ったり、どちらにも入らなかったりしない。"""
    season_repo.saveSeasons(conn, SEASONS)
    starts = {
        1: "2026-11-12T08:59:59+09:00",
        2: "2026-11-12T12:00:00+09:00",
        3: "2026-11-19T11:59:59+09:00",
        4: "2026-11-19T03:00:00+00:00",  # 日本時間の 12:00
    }
    for game_id, start in starts.items():
        addGame(conn, game_id, start)

    def gamesIn(season: Season) -> list[int]:
        game_filter = GameFilter(ACCOUNT_ID, since=season.start_dtm, until=season.end_dtm)
        return [game.game_id for game in game_repo.listMyGames(conn, game_filter)]

    assert [gamesIn(season) for season in SEASONS] == [[1], [3, 2], [4]]


def testPlayedSeasonsAreThoseOfTheAccountNewestFirst(conn):
    season_repo.saveSeasons(conn, SEASONS)
    useAccount(conn, "MySub", 2)
    addGame(conn, 1, "2026-10-01T12:00:00+09:00")
    addGame(conn, 2, "2026-12-01T12:00:00+09:00")
    addGame(conn, 3, "2026-11-12T10:00:00+09:00")  # 切り替わりの空き
    assert season_repo.listPlayedSeasons(conn, account_id=ACCOUNT_ID) == [SEASONS[2], SEASONS[0]]
    assert season_repo.listPlayedSeasons(conn, account_id=2) == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Season22", "シーズン13"),
        ("Pre-Season22", "シーズン13 プレ"),
        ("Season10", "シーズン1"),
        ("Pre-season 2", "Pre-season 2"),
        ("Season9", "Season9"),
        ("Season22 Special", "Season22 Special"),
    ],
)
def testFormatSeason(name, expected):
    assert formatSeason(name) == expected
