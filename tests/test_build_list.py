"""ビルドの一覧(core/build_list.py)のテスト。名前も成績も、すべて偽の値。実際の API は呼ばない。"""

from er_encounter_search.core.build_list import (
    BuildCharacter,
    listBuildCharacters,
    listBuilds,
)
from er_encounter_search.core.own_stats_view import NameBook
from er_encounter_search.store import db, repo
from game_data import addGame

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
        repo.replaceGameNames(conn, {repo.KIND_CHARACTER: {10: "キャラA", 11: "キャラB"}}, "u")
    return conn


def addSampleGames(conn) -> None:
    """キャラ10: 成績がある3試合(#1、#3、#6)と、成績がない1試合。キャラ11: 成績がある1試合。

    ほかに、キャラ12(名前がない)の Rank の1試合、キャラ11の Cobalt の試合(数えない)、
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


def testCharactersAreOrderedByGamesWithStats():
    conn = makeDb()
    try:
        addSampleGames(conn)
        characters = listBuildCharacters(conn, modes=NORMAL_AND_RANK, since=SINCE)
        # キャラ10は成績がある3試合(成績がない試合と、期間の外の試合は数えない)。
        # 同じ数のキャラ11と12は番号の順。Cobalt の試合は数えない
        assert characters == [
            BuildCharacter(10, "キャラA", 3),
            BuildCharacter(11, "キャラB", 1),
            BuildCharacter(12, None, 1),
        ]
        # 期間を「すべて」にすると、120日前の試合も数える
        assert listBuildCharacters(conn, modes=NORMAL_AND_RANK, since=None)[0].games == 4
        # Rank だけ
        assert [c.character_num for c in listBuildCharacters(conn, modes=(3,), since=SINCE)] == [
            10,
            12,
        ]
        # Cobalt だけを選んでも、数えない
        assert listBuildCharacters(conn, modes=(6,), since=None) == []
    finally:
        conn.close()


def testBuildsAreNewestFirstAndCountGamesWithoutStats():
    conn = makeDb()
    try:
        addSampleGames(conn)
        result = listBuilds(
            conn, 10, modes=NORMAL_AND_RANK, since=SINCE, max_rank=None, names=NAMES
        )
        assert [game.game_id for game in result.games] == [3, 2, 1]
        assert (result.with_stats, result.without_stats) == (3, 1)
        newest = result.games[0]
        assert (newest.start_dtm, newest.matching_mode, newest.game_rank) == (
            "2026-12-12T21:00:00+09:00",
            3,
            6,
        )
        assert newest.build.equipment[:2] == (("武器", "道具A"), ("胴", "胴A"))
        assert newest.build.core_trait == "特性B"
        assert newest.build.weapon == "武器種A Lv20"
        assert newest.build.skills == "T Q"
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
            result = listBuilds(
                conn, 10, modes=NORMAL_AND_RANK, since=SINCE, max_rank=max_rank, names=NAMES
            )
            return [game.game_id for game in result.games], result.with_stats

        # 順位がない試合は、絞り込まなければ出す
        assert gameIds(None) == ([9, 3, 2, 1], 4)
        # 絞り込んでも、成績がある試合の数(順位で絞る前)は変わらない
        assert gameIds(1) == ([2], 4)
        assert gameIds(3) == ([2, 1], 4)
    finally:
        conn.close()


def testEmptyStatsAndUnknownModesGiveDashesOrNothing():
    conn = makeDb()
    try:
        addSampleGames(conn)
        result = listBuilds(conn, 12, modes=(3,), since=None, max_rank=None, names=NAMES)
        # 成績が空(許可リストのキーが1つもない行)でも、試合は出す。値は「—」
        build_view = result.games[0].build
        assert build_view.core_trait == "—"
        assert {name for _slot, name in build_view.equipment} == {"—"}
        assert build_view.skills == "—"

        nothing = listBuilds(conn, 11, modes=(6,), since=None, max_rank=None, names=NAMES)
        assert (nothing.games, nothing.with_stats, nothing.without_stats) == ([], 0, 0)
    finally:
        conn.close()
