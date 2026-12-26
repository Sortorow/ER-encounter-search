import time

import pytest

from er_encounter_search.api.models import UserGameRow
from er_encounter_search.core.character_match import CharacterChoice
from er_encounter_search.core.search_local import (
    listEncounterCharacters,
    searchPlayers,
)
from er_encounter_search.normalize import normalizeNickname
from er_encounter_search.store import db, game_repo, name_repo, participant_repo
from er_encounter_search.store.participant_repo import (
    SORT_ALLY,
    SORT_ENEMY,
    SORT_LAST_MET,
    SORT_NICKNAME,
    escapeLike,
    listEncounters,
)
from game_data import ACCOUNT_ID, saveOthers

# 文字列として比べると順番が逆になる日時(G2 が最も新しいが、文字列では G1 より前)
G1_START = "2026-12-10T21:00:00+09:00"  # 12:00 UTC
G2_START = "2026-12-10T13:00:00+00:00"  # 13:00 UTC(最も新しい)
G3_START = "2026-12-10T08:00:00+00:00"  # 08:00 UTC(最も古い)


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


def encounter(nickname: str, relation: str = "enemy", **overrides):
    values = {
        "nickname": nickname,
        "nickname_norm": normalizeNickname(nickname),
        "team_number": 1 if relation == "ally" else 2,
        "character_num": 20,
        "game_rank": 5,
        "pre_made": 1,
        "give_up": 0,
        "ml_bot": False,
        "is_ml_bot": False,
        "bot_level": 0,
    }
    values.update(overrides)
    return participant_repo.ParticipantRow(**values)


def addGame(conn, game_id: int, start_dtm: str, rows, *, mode: int = 2, my_rank: int = 4):
    my_row = UserGameRow(
        game_id=game_id,
        nickname="MyPlayer",
        matching_mode=mode,
        matching_team_mode=3,
        season_id=0,
        start_dtm=start_dtm,
        character_num=10,
        game_rank=my_rank,
        team_number=1,
        pre_made=1,
        victory=0,
        give_up=0,
    )
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [my_row], "T", account_id=ACCOUNT_ID)
        saveOthers(conn, game_id, rows)


def enc(nickname: str, relation: str = "enemy", **overrides):
    """addGame に渡す参加者。"""
    return encounter(nickname, relation, **overrides)


def names(results) -> list[str]:
    return [result.nickname for result in results]


def search(conn, query: str, exclude_bots: bool = True, **kwargs) -> list[str]:
    return names(searchPlayers(conn, query, exclude_bots=exclude_bots, **kwargs, account_id=None))


def testPartialMatchIgnoresWidthCaseAndSpaces(conn):
    addGame(conn, 1, G1_START, [enc("Player01"), enc("player02"), enc("Other"), enc("ﾌﾟﾚｲﾔｰ")])

    assert sorted(search(conn, "LAYER")) == ["Player01", "player02"]
    assert search(conn, "ＰＬＡＹＥＲ０１") == ["Player01"]  # 全角
    assert search(conn, " player01 ") == ["Player01"]  # 前後の空白
    assert search(conn, "プレイ") == ["ﾌﾟﾚｲﾔｰ"]  # 半角カタカナで保存された名前
    assert search(conn, "nobody") == []


def testLikeSpecialCharactersAreMatchedLiterally(conn):
    addGame(
        conn,
        1,
        G1_START,
        [enc("100%Win"), enc("1000Win"), enc("a_b"), enc("aXb"), enc("x\\y"), enc("xy")],
    )

    assert search(conn, "%") == ["100%Win"]
    assert search(conn, "0%W") == ["100%Win"]
    assert search(conn, "_") == ["a_b"]
    assert search(conn, "a_b") == ["a_b"]
    assert search(conn, "\\") == ["x\\y"]


def testCountsAndLastMetAreComparedAsTime(conn):
    # 最も新しい試合(G2)を、挿入順の真ん中に置く
    addGame(conn, 1, G1_START, [enc("Player01", "ally")])
    addGame(conn, 2, G2_START, [enc("Player01", "enemy")])
    addGame(conn, 3, G3_START, [enc("Player01", "enemy")])

    for query in ("Player01", "play"):  # 完全一致と部分一致の両方
        [summary] = searchPlayers(conn, query, exclude_bots=True, account_id=None)
        assert (summary.ally_count, summary.enemy_count) == (1, 2)
        assert summary.last_met == G2_START


def testExactMatchComesFirstThenNewestFirst(conn):
    addGame(conn, 1, G3_START, [enc("Ann")])
    addGame(conn, 2, G1_START, [enc("Anna")])
    addGame(conn, 3, G2_START, [enc("Joanne")])

    assert search(conn, "ann") == ["Ann", "Joanne", "Anna"]
    assert search(conn, "an") == ["Joanne", "Anna", "Ann"]


def testLimit(conn):
    addGame(conn, 1, G3_START, [enc("p1")])
    addGame(conn, 2, G1_START, [enc("p2")])
    addGame(conn, 3, G2_START, [enc("p3")])
    assert search(conn, "p", limit=2) == ["p3", "p2"]


@pytest.mark.parametrize("query", ["", "   ", "　"])
def testBlankQueryReturnsNothing(conn, query):
    addGame(conn, 1, G1_START, [enc("Player01")])
    assert search(conn, query) == []


def testExcludeBots(conn):
    addGame(
        conn,
        1,
        G1_START,
        [
            enc("xBotA", ml_bot=True, is_ml_bot=True),
            enc("xBotB", ml_bot=False, is_ml_bot=True),  # どちらか一方が true なら bot
            enc("xHuman", ml_bot=None, is_ml_bot=None),  # 値がなければ bot ではない
            enc("xMixed", "ally", ml_bot=True, is_ml_bot=True),
        ],
    )
    addGame(conn, 2, G2_START, [enc("xMixed", "enemy")])

    assert sorted(search(conn, "x", exclude_bots=True)) == ["xHuman", "xMixed"]
    assert sorted(search(conn, "x", exclude_bots=False)) == ["xBotA", "xBotB", "xHuman", "xMixed"]
    # bot の行だけが除かれ、同じ名前の人間の行は数える
    [mixed] = searchPlayers(conn, "xMixed", exclude_bots=True, account_id=None)
    assert (mixed.ally_count, mixed.enemy_count) == (0, 1)


def testListEncountersNewestFirstWithDetails(conn):
    addGame(
        conn,
        1,
        G1_START,
        [enc("Player01", "ally", character_num=7, game_rank=3, pre_made=2)],
        mode=3,
        my_rank=3,
    )
    addGame(conn, 2, G2_START, [enc("Player01", "enemy")])
    addGame(conn, 3, G3_START, [enc("Player01", "enemy"), enc("Other")])

    details = listEncounters(conn, "Player01", exclude_bots=True, account_id=None)
    assert [detail.game_id for detail in details] == [2, 1, 3]
    first_game = details[1]
    assert (
        first_game.start_dtm,
        first_game.matching_mode,
        first_game.relation,
        first_game.character_num,
        first_game.game_rank,
        first_game.pre_made,
        first_game.my_character_num,
        first_game.my_game_rank,
    ) == (G1_START, 3, "ally", 7, 3, 2, 10, 3)
    # 要約から選んだ名前で引くので、完全一致(大文字と小文字も区別する)
    assert listEncounters(conn, "player01", exclude_bots=True, account_id=None) == []


def testListEncountersExcludesBots(conn):
    addGame(conn, 1, G1_START, [enc("BotA", ml_bot=True, is_ml_bot=True)])
    assert listEncounters(conn, "BotA", exclude_bots=True, account_id=None) == []
    assert len(listEncounters(conn, "BotA", exclude_bots=False, account_id=None)) == 1


def testListEncountersAddsCharacterNameWhenKnown(conn):
    addGame(conn, 1, G1_START, [enc("Player01", character_num=19)])
    addGame(conn, 2, G2_START, [enc("Player01", character_num=93)])
    addGame(conn, 3, G3_START, [enc("Player01", character_num=None)])

    # 名前を取得する前は、すべて None(番号はそのまま)
    details = listEncounters(conn, "Player01", exclude_bots=True, account_id=None)
    assert [(d.character_num, d.character_name) for d in details] == [
        (93, None),
        (19, None),
        (None, None),
    ]

    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {name_repo.KIND_CHARACTER: {19: "エマ", 88: "ビヒョン"}},
            "https://a.invalid/1.txt",
        )
    details = listEncounters(conn, "Player01", exclude_bots=True, account_id=None)
    # 名前がない番号(新しいキャラクターなど)は None のまま。行は減らない
    assert [(d.character_num, d.character_name) for d in details] == [
        (93, None),
        (19, "エマ"),
        (None, None),
    ]


def addCharacterGames(conn) -> None:
    """キャラの絞り込み用の試合。Ann は2つのキャラ(20 と 30)、Bob は 30 だけを使った。"""
    addGame(conn, 1, G1_START, [enc("Ann", "ally", character_num=20), enc("Bob", character_num=30)])
    addGame(conn, 2, G2_START, [enc("Ann", character_num=30), enc("Cat", character_num=40)])
    addGame(conn, 3, G3_START, [enc("Ann", character_num=30)])


def testCharacterFilterCountsOnlyThoseGames(conn):
    addCharacterGames(conn)

    # ニックネームが空でも、キャラだけで探せる(最後に会った日時の新しい順)
    assert search(conn, "", character_nums=[30]) == ["Ann", "Bob"]
    # 回数と最後に会った日時は、そのキャラを使っていた試合だけのもの
    [ann] = searchPlayers(conn, "ann", exclude_bots=True, character_nums=[20], account_id=None)
    assert (ann.ally_count, ann.enemy_count, ann.last_met) == (1, 0, G1_START)
    [ann] = searchPlayers(conn, "ann", exclude_bots=True, character_nums=[30], account_id=None)
    assert (ann.ally_count, ann.enemy_count, ann.last_met) == (0, 2, G2_START)


def testCharacterFilterWithSeveralCharactersAndNickname(conn):
    addCharacterGames(conn)

    assert search(conn, "", character_nums=[20, 40]) == ["Cat", "Ann"]
    # ニックネームとキャラの両方に合う人だけ
    assert search(conn, "a", character_nums=[40]) == ["Cat"]
    assert search(conn, "bob", character_nums=[20]) == []


def testEmptyCharacterFilterReturnsNothing(conn):
    addCharacterGames(conn)
    assert search(conn, "ann", character_nums=[]) == []
    assert search(conn, "", character_nums=()) == []


def testCharacterFilterStillExcludesBots(conn):
    addGame(
        conn,
        1,
        G1_START,
        [enc("BotA", character_num=30, ml_bot=True), enc("Bob", character_num=30)],
    )
    assert search(conn, "", character_nums=[30]) == ["Bob"]
    assert search(conn, "", character_nums=[30], exclude_bots=False) == ["Bob", "BotA"]


def testListEncounterCharactersByNameThenNumber(conn):
    addGame(
        conn,
        1,
        G1_START,
        [
            enc("P1", character_num=30),
            enc("P2", character_num=20),
            enc("P3", character_num=20),  # 同じキャラは1つにまとめる
            enc("P4", character_num=77),  # 名前を取得していない
            enc("P5", character_num=None),  # キャラがない行は候補にしない
            enc("BotA", character_num=50, ml_bot=True),
        ],
    )
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {name_repo.KIND_CHARACTER: {20: "ミジャナ", 30: "アカネ", 50: "カズマ", 60: "サクラ"}},
            "https://a.invalid/1.txt",
        )

    # 参加者が使っていたキャラだけ(60 は出ない)。名前の順、名前がない番号は最後
    assert listEncounterCharacters(conn, exclude_bots=True, account_id=None) == [
        CharacterChoice(30, "アカネ"),
        CharacterChoice(20, "ミジャナ"),
        CharacterChoice(77, "77"),
    ]
    # bot を含めると、bot だけが使っていたキャラも出る
    assert [
        choice.label
        for choice in listEncounterCharacters(conn, exclude_bots=False, account_id=None)
    ] == [
        "アカネ",
        "カズマ",
        "ミジャナ",
        "77",
    ]


def addSortGames(conn) -> None:
    """並べ替え用の試合。最後に会った日時は Bea、Ann、cid、Dan の新しい順。

    回数: Ann は味方2・敵0、Bea は味方0・敵1、cid は味方1・敵1、Dan は味方1・敵0。
    """
    addGame(conn, 1, "2026-12-01T21:00:00+09:00", [enc("Dan", "ally"), enc("cid", "ally")])
    addGame(conn, 2, "2026-12-02T21:00:00+09:00", [enc("Ann", "ally"), enc("cid", "enemy")])
    addGame(conn, 3, "2026-12-03T21:00:00+09:00", [enc("Ann", "ally")])
    addGame(conn, 4, "2026-12-04T21:00:00+09:00", [enc("Bea", "enemy")])


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ((SORT_LAST_MET, True), ["Bea", "Ann", "cid", "Dan"]),
        ((SORT_LAST_MET, False), ["Dan", "cid", "Ann", "Bea"]),
        # 名前は、大文字と小文字を区別せずに比べる
        ((SORT_NICKNAME, False), ["Ann", "Bea", "cid", "Dan"]),
        ((SORT_NICKNAME, True), ["Dan", "cid", "Bea", "Ann"]),
        # 回数が同じ人は、最後に会った日時の新しい順
        ((SORT_ALLY, True), ["Ann", "cid", "Dan", "Bea"]),
        ((SORT_ALLY, False), ["Bea", "cid", "Dan", "Ann"]),
        ((SORT_ENEMY, True), ["Bea", "cid", "Ann", "Dan"]),
    ],
)
def testSortByColumn(conn, sort, expected):
    addSortGames(conn)
    assert search(conn, "", character_nums=[20], sort=sort) == expected


def testSortIsAppliedBeforeLimit(conn):
    addSortGames(conn)
    # 古い順なら、上限の中に、いちばん前に会った人が入る(表示中の人だけを並べ替えるのではない)
    assert search(conn, "", character_nums=[20], sort=(SORT_LAST_MET, False), limit=2) == [
        "Dan",
        "cid",
    ]


def testExactMatchStaysFirstWhenSorted(conn):
    addSortGames(conn)
    addGame(conn, 5, "2026-12-05T21:00:00+09:00", [enc("Anna", "ally"), enc("Anna2", "enemy")])
    # 「ann」と完全に一致する Ann は、どの並べ方でも先頭
    assert search(conn, "ann", sort=(SORT_LAST_MET, True)) == ["Ann", "Anna", "Anna2"]
    assert search(conn, "ann", sort=(SORT_NICKNAME, True)) == ["Ann", "Anna2", "Anna"]
    assert search(conn, "ann", sort=(SORT_ENEMY, True), limit=1) == ["Ann"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("abc", "abc"), ("100%", "100\\%"), ("a_b", "a\\_b"), ("x\\y", "x\\\\y")],
)
def testEscapeLike(raw, expected):
    assert escapeLike(raw) == expected


def testSearchWorksWhileAnotherConnectionIsWriting(tmp_path):
    """GUI では、同期のスレッドが書き込み中でも、画面の接続で検索できる(WAL。PLAN.md 2.3節)。"""
    path = tmp_path / "encounters.db"
    writer = db.openDb(path)
    reader = db.openDb(path)
    try:
        assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        addGame(writer, 1, G1_START, [enc("Player01")])
        # 同期のスレッドが、トランザクションを開いたまま書いている途中
        writer.execute("BEGIN IMMEDIATE")
        try:
            saveOthers(writer, 1, [encounter("Player01"), encounter("Player02")])
            started = time.monotonic()
            # 確定済みの内容で、待たずに答える(busy_timeout の5秒を待っていない)
            assert search(reader, "player") == ["Player01"]
            assert time.monotonic() - started < 1.0
        finally:
            writer.execute("ROLLBACK")
    finally:
        reader.close()
        writer.close()
