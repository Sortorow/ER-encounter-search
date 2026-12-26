"""ビルドの一覧(core/build_list.py)のテスト。名前も成績も、すべて偽の値。実際の API は呼ばない。"""

from er_encounter_search.core.build_list import listBuilds
from er_encounter_search.core.own_stats_view import NameBook
from er_encounter_search.store import db, name_repo
from er_encounter_search.store.game_filter import GameFilter
from game_data import ACCOUNT_ID, addGame

NAMES = NameBook(
    items={101: "道具A", 102: "道具B", 201: "胴A"},
    traits={7000: "特性A", 7001: "特性B"},
    masteries={6: "武器種A"},
    tacticals={30: "戦術A"},
)
NORMAL_AND_RANK = (2, 3)


def build(weapon_item: int, core: int = 7000) -> dict:
    """偽のビルド(成績)。"""
    return {
        "equipment": {"0": weapon_item, "1": 201},
        "traitFirstCore": core,
        "bestWeapon": 6,
        "bestWeaponLevel": 20,
        "skillOrderInfo": {"1": 1010100, "2": 1010200},
    }


def makeDb():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn, {name_repo.KIND_CHARACTER: {10: "キャラA", 11: "キャラB"}}, "u"
        )
    return conn


def addSampleGames(conn) -> None:
    """キャラ10: 成績がある3試合(#1、#3、#6)と、成績がない1試合。キャラ11: 成績がある1試合。

    ほかに、キャラ12(名前がない)の Rank の1試合、キャラ11の Cobalt の試合、
    キャラ10の120日前の試合(期間で除く)。
    """
    addGame(conn, 1, "2026-12-10T21:00:00+09:00", my_character=10, my_rank=3, own_stats=build(101))
    addGame(conn, 2, "2026-12-11T21:00:00+09:00", my_character=10, my_rank=1, own_stats=build(102))
    addGame(
        conn,
        3,
        "2026-12-12T21:00:00+09:00",
        mode=3,
        my_character=10,
        my_rank=6,
        own_stats=build(101, core=7001),
    )
    addGame(conn, 4, "2026-12-13T21:00:00+09:00", my_character=10, my_rank=2)  # 成績がない
    addGame(conn, 5, "2026-12-09T21:00:00+09:00", my_character=11, my_rank=2, own_stats=build(101))
    addGame(conn, 6, "2026-12-08T21:00:00+09:00", mode=3, my_character=12, my_rank=4, own_stats={})
    addGame(conn, 7, "2026-12-14T21:00:00+09:00", mode=6, my_character=11, my_rank=1, own_stats={})
    addGame(conn, 8, "2026-08-01T21:00:00+09:00", my_character=10, my_rank=1, own_stats=build(102))


SINCE = "2026-11-01T00:00:00+09:00"


def builds(conn, *, character_num=10, modes=NORMAL_AND_RANK, since=SINCE, max_rank=None):
    game_filter = GameFilter(
        modes=modes,
        since=since,
        character_num=character_num,
        max_rank=max_rank,
        account_id=ACCOUNT_ID,
    )
    return listBuilds(conn, game_filter, names=NAMES)


def testBuildsAreNewestFirstAndCountGamesWithoutStats():
    conn = makeDb()
    try:
        addSampleGames(conn)
        result = builds(conn)
        assert [game.game_id for game in result.games] == [3, 2, 1]
        assert result.without_stats == 1
        newest = result.games[0]
        assert (newest.start_dtm, newest.matching_mode, newest.game_rank) == (
            "2026-12-12T21:00:00+09:00",
            3,
            6,
        )
        assert (newest.character_num, newest.character_name) == (10, "キャラA")
        assert newest.build.equipment[:2] == (("武器", "道具A"), ("胴", "胴A"))
        assert newest.build.core_trait == "特性B"
        assert newest.build.weapon == "武器種A Lv20"
        assert newest.build.skills == "T Q"
    finally:
        conn.close()


def testAllCharactersAndCobaltAreListedWhenNotFiltered():
    conn = makeDb()
    try:
        addSampleGames(conn)
        # キャラを絞り込まなければ、すべてのキャラの試合を出す。名前がないキャラは None
        result = builds(conn, character_num=None)
        assert [game.game_id for game in result.games] == [3, 2, 1, 5, 6]
        assert result.games[-1].character_name is None
        # Cobalt もほかのモードと同じに出す(試合の履歴の一覧と同じ)
        cobalt = builds(conn, character_num=None, modes=(6,), since=None)
        assert [game.game_id for game in cobalt.games] == [7]
        everything = builds(conn, character_num=None, modes=None, since=None)
        assert [game.game_id for game in everything.games] == [7, 3, 2, 1, 5, 6, 8]
        assert everything.without_stats == 1
    finally:
        conn.close()


def testRankFilterKeepsOnlyTopGames():
    conn = makeDb()
    try:
        addSampleGames(conn)
        addGame(
            conn,
            9,
            "2026-12-15T21:00:00+09:00",
            my_character=10,
            my_rank=None,
            own_stats=build(101),
        )

        def gameIds(max_rank):
            result = builds(conn, max_rank=max_rank)
            return [game.game_id for game in result.games], result.without_stats

        # 順位がない試合は、絞り込まなければ出す
        assert gameIds(None) == ([9, 3, 2, 1], 1)
        # 成績がない試合の数も、順位で絞り込んだ後の数(試合4は2位)
        assert gameIds(1) == ([2], 0)
        assert gameIds(3) == ([2, 1], 1)
    finally:
        conn.close()


def testEmptyStatsAndUnknownModesGiveDashesOrNothing():
    conn = makeDb()
    try:
        addSampleGames(conn)
        result = builds(conn, character_num=12, modes=(3,), since=None)
        # 成績が空(許可リストのキーが1つもない行)でも、試合は出す。値は「—」
        build_view = result.games[0].build
        assert build_view.core_trait == "—"
        assert {name for _slot, name in build_view.equipment} == {"—"}
        assert build_view.skills == "—"

        nothing = builds(conn, character_num=11, modes=(3,), since=None)
        assert (nothing.games, nothing.without_stats) == ([], 0)
        # モードを1つも選ばなければ、何も出さない
        assert builds(conn, modes=()).games == []
    finally:
        conn.close()
