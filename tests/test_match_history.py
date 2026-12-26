import pytest

from er_encounter_search.core.encounter_sync import DETAIL_MAX_ATTEMPTS
from er_encounter_search.core.match_history import (
    STATUS_COMPLETE,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_NOT_TARGET,
    STATUS_PENDING,
    listParticipants,
    participantStatus,
)
from er_encounter_search.display import describeMissingParticipants
from er_encounter_search.domain import RELATION_SELF
from er_encounter_search.store import db, game_repo, name_repo
from er_encounter_search.store.game_filter import GameFilter
from er_encounter_search.store.game_repo import (
    CharacterCount,
    findMyGame,
    listMyCharacters,
    listMyGames,
)
from game_data import ACCOUNT_ID, MY_NICKNAME, addGame, player

TARGET_MODES = (2, 3)

# 文字列として比べると順番が逆になる日時(G2 が最も新しいが、文字列では G1 より前)
G1_START = "2026-12-10T21:00:00+09:00"  # 12:00 UTC
G2_START = "2026-12-10T13:00:00+00:00"  # 13:00 UTC(最も新しい)
G3_START = "2026-12-10T08:00:00+00:00"  # 08:00 UTC(最も古い)


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


def gameIds(games) -> list[int]:
    return [game.game_id for game in games]


# ---- 試合の一覧 ----


def testListIsNewestFirstComparedAsTimes(conn):
    addGame(conn, 1, G1_START)
    addGame(conn, 2, G2_START)
    addGame(conn, 3, G3_START)

    # 文字列の順ではなく、時刻の順(G2、G1、G3)
    assert gameIds(listMyGames(conn, GameFilter(account_id=ACCOUNT_ID))) == [2, 1, 3]


def testListFiltersByMode(conn):
    addGame(conn, 1, mode=2)
    addGame(conn, 2, mode=3)
    addGame(conn, 3, mode=6)

    assert sorted(
        gameIds(listMyGames(conn, GameFilter(modes=(2, 3), since=None, account_id=ACCOUNT_ID)))
    ) == [1, 2]
    assert gameIds(
        listMyGames(conn, GameFilter(modes=(3,), since=None, account_id=ACCOUNT_ID))
    ) == [2]
    assert gameIds(
        listMyGames(conn, GameFilter(modes=(6,), since=None, account_id=ACCOUNT_ID))
    ) == [3]
    assert sorted(gameIds(listMyGames(conn, GameFilter(account_id=ACCOUNT_ID)))) == [1, 2, 3]
    assert listMyGames(conn, GameFilter(modes=(), since=None, account_id=ACCOUNT_ID)) == []


def testListFiltersBySinceIncludingTheBoundary(conn):
    addGame(conn, 1, "2026-12-01T12:00:00+09:00")
    addGame(conn, 2, "2026-12-08T12:00:00+09:00")  # 境目と同じ時刻(03:00 UTC)
    addGame(conn, 3, "2026-12-09T00:00:00+09:00")

    # 境目は、オフセットが違っても同じ時刻なら含める
    since = "2026-12-08T03:00:00+00:00"
    assert gameIds(
        listMyGames(conn, GameFilter(modes=None, since=since, account_id=ACCOUNT_ID))
    ) == [3, 2]


def testListShowsMyCharacterNameWhenKnown(conn):
    addGame(conn, 1, G1_START, my_character=10)
    addGame(conn, 2, G2_START, my_character=99)
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn, {name_repo.KIND_CHARACTER: {10: "ビヒョン"}}, "/l10n/x.txt"
        )

    games = {game.game_id: game for game in listMyGames(conn, GameFilter(account_id=ACCOUNT_ID))}
    assert games[1].my_character_name == "ビヒョン"
    # 名前を取得していない番号は None(画面では番号を出す)
    assert games[2].my_character_name is None
    assert games[2].my_character_num == 99


def testListFiltersByCharacterAndRank(conn):
    addGame(conn, 1, G1_START, my_character=10, my_rank=1)
    addGame(conn, 2, G2_START, my_character=10, my_rank=4)
    addGame(conn, 3, G3_START, my_character=11, my_rank=3)
    addGame(conn, 4, G3_START, my_character=10, my_rank=None)

    def ids(**filters) -> list[int]:
        return sorted(gameIds(listMyGames(conn, GameFilter(**filters, account_id=ACCOUNT_ID))))

    assert ids(character_num=10) == [1, 2, 4]
    assert ids(character_num=12) == []
    # 順位で絞り込むと、順位がない試合は除く
    assert ids(max_rank=1) == [1]
    assert ids(max_rank=3) == [1, 3]
    assert ids(character_num=10, max_rank=3) == [1]


def testMyCharactersAreOrderedByGames(conn):
    addGame(conn, 1, "2026-12-10T21:00:00+09:00", my_character=11)
    addGame(conn, 2, "2026-12-11T21:00:00+09:00", my_character=12)
    addGame(conn, 3, "2026-12-12T21:00:00+09:00", my_character=12, mode=3)
    addGame(conn, 4, "2026-12-13T21:00:00+09:00", my_character=10, mode=6)
    addGame(conn, 5, "2026-08-01T21:00:00+09:00", my_character=11)
    addGame(conn, 6, "2026-08-02T21:00:00+09:00", my_character=11)
    with db.transaction(conn):
        name_repo.replaceGameNames(conn, {name_repo.KIND_CHARACTER: {11: "キャラB"}}, "/l10n/x.txt")

    # 試合の多い順。同じ数なら番号の順。名前を取得していない番号は None
    assert listMyCharacters(conn, GameFilter(account_id=ACCOUNT_ID)) == [
        CharacterCount(11, "キャラB", 3),
        CharacterCount(12, None, 2),
        CharacterCount(10, None, 1),
    ]
    since = "2026-12-01T00:00:00+09:00"
    assert listMyCharacters(conn, GameFilter(modes=(2, 3), since=since, account_id=ACCOUNT_ID)) == [
        CharacterCount(12, None, 2),
        CharacterCount(11, "キャラB", 1),
    ]
    assert listMyCharacters(conn, GameFilter(modes=(6,), since=None, account_id=ACCOUNT_ID)) == [
        CharacterCount(10, None, 1)
    ]
    assert listMyCharacters(conn, GameFilter(modes=(), since=None, account_id=ACCOUNT_ID)) == []


def testFindMyGame(conn):
    addGame(conn, 5, my_rank=2)

    found = findMyGame(conn, 5, account_id=ACCOUNT_ID)
    assert found is not None
    assert found.my_game_rank == 2
    assert findMyGame(conn, 6, account_id=ACCOUNT_ID) is None


# ---- 参加者 ----


def testParticipantsIncludeMeAndAreInRankOrder(conn):
    addGame(
        conn,
        1,
        my_rank=2,
        my_team=1,
        participants=[
            player("Enemy1", "enemy", 1, team=3),
            player("Ally1", "ally", 2, team=1, pre_made=2),
            player("Enemy3", "enemy", 3, team=2),
            player("Ally0", "ally", 2, team=1, pre_made=2),
        ],
    )

    participants = listParticipants(conn, 1, account_id=ACCOUNT_ID)
    assert [(p.nickname, p.relation, p.game_rank) for p in participants] == [
        ("Enemy1", "enemy", 1),
        # 同じ順位(同じチーム)の中は、自分、味方の順。味方どうしは名前の順
        (MY_NICKNAME, RELATION_SELF, 2),
        ("Ally0", "ally", 2),
        ("Ally1", "ally", 2),
        ("Enemy3", "enemy", 3),
    ]
    me = participants[1]
    # 自分のパーティの人数は保存していない
    assert me.pre_made is None
    assert not me.is_bot
    assert participants[2].pre_made == 2


def testParticipantsWithoutRankComeLastGroupedByTeam(conn):
    # 24時間を過ぎて確定させた試合など、順位がない行がある場合
    addGame(
        conn,
        1,
        my_rank=None,
        my_team=2,
        participants=[
            player("B-team3", "enemy", None, team=3),
            player("A-team4", "enemy", None, team=4),
            player("C-team3", "enemy", None, team=3),
            player("Winner", "enemy", 1, team=1),
            player("Mate", "ally", None, team=2),
        ],
    )

    assert [p.nickname for p in listParticipants(conn, 1, account_id=ACCOUNT_ID)] == [
        "Winner",
        MY_NICKNAME,
        "Mate",
        "B-team3",
        "C-team3",
        "A-team4",
    ]


def testParticipantsMarkBotsEvenWhenOnlyOneFlagIsSet(conn):
    addGame(
        conn,
        1,
        participants=[
            player("Human", "enemy", 1, team=2),
            player("BotA", "enemy", 3, team=3, ml_bot=True),
            player("BotB", "enemy", 5, team=4, is_ml_bot=True),
            player("Unknown", "enemy", 6, team=5, ml_bot=None, is_ml_bot=None),
        ],
    )

    bots = {p.nickname: p.is_bot for p in listParticipants(conn, 1, account_id=ACCOUNT_ID)}
    # bot も除かずに出す(印を付ける)。値がない行は bot ではないとみなす
    assert bots == {
        "Human": False,
        MY_NICKNAME: False,
        "BotA": True,
        "BotB": True,
        "Unknown": False,
    }


def testParticipantsShowCharacterNames(conn):
    addGame(conn, 1, my_character=10, participants=[player("P", "enemy", 1, team=2)])
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn, {name_repo.KIND_CHARACTER: {10: "ビヒョン", 20: "アヤ"}}, "/l10n/x.txt"
        )

    names = {p.nickname: p.character_name for p in listParticipants(conn, 1, account_id=ACCOUNT_ID)}
    assert names == {"P": "アヤ", MY_NICKNAME: "ビヒョン"}


def testParticipantsOfUnknownGameAreEmpty(conn):
    assert listParticipants(conn, 404, account_id=ACCOUNT_ID) == []


def testParticipantsOfGameWithoutDetailsAreOnlyMe(conn):
    addGame(conn, 1)

    assert [p.relation for p in listParticipants(conn, 1, account_id=ACCOUNT_ID)] == [RELATION_SELF]


def testMyPartySizeComesFromSavedStats(conn):
    # 成績の値は偽のもの
    addGame(conn, 1, own_stats={"preMade": 2, "playerKill": 1})
    addGame(conn, 2)  # 成績がない(90日より前の試合など)
    addGame(conn, 3, own_stats={"preMade": 2.5})  # 想定外の形

    assert listParticipants(conn, 1, account_id=ACCOUNT_ID)[0].pre_made == 2
    assert listParticipants(conn, 2, account_id=ACCOUNT_ID)[0].pre_made is None
    assert listParticipants(conn, 3, account_id=ACCOUNT_ID)[0].pre_made is None


# ---- 参加者の状態と、出せない理由 ----


@pytest.mark.parametrize(
    ("mode", "status", "failures", "expected", "reason_part"),
    [
        (2, game_repo.DETAIL_COMPLETE, 0, STATUS_COMPLETE, None),
        (2, None, 0, STATUS_NONE, "まだ取得していません"),
        (6, None, 0, STATUS_NOT_TARGET, "Cobalt は「設定」の「対象モード」に"),
        (2, game_repo.DETAIL_PENDING, 0, STATUS_PENDING, "保留"),
        (2, None, 1, STATUS_FAILED, "失敗しました(1 回)。次の同期で取り直します"),
        (
            2,
            None,
            DETAIL_MAX_ATTEMPTS,
            STATUS_FAILED,
            f"{DETAIL_MAX_ATTEMPTS} 回失敗しました。「同期」を押すと、もう一度取り直します",
        ),
    ],
)
def testStatusAndReason(conn, mode, status, failures, expected, reason_part):
    addGame(conn, 1, mode=mode, status=status, failures=failures)
    game = findMyGame(conn, 1, account_id=ACCOUNT_ID)
    assert game is not None

    assert participantStatus(game, TARGET_MODES) == expected
    reason = describeMissingParticipants(game, TARGET_MODES)
    if reason_part is None:
        assert reason is None
    else:
        assert reason is not None
        assert reason_part in reason


def testCompletedGameStaysCompleteAfterModeIsRemovedFromTargets(conn):
    addGame(conn, 1, mode=2, participants=[player("P", "enemy", 1, team=2)])
    game = findMyGame(conn, 1, account_id=ACCOUNT_ID)
    assert game is not None

    # 対象モードから外しても、取得済みの参加者は出す
    assert participantStatus(game, (3,)) == STATUS_COMPLETE
    assert describeMissingParticipants(game, (3,)) is None
    # 未取得の試合は、対象モードから外すと「対象外」になる
    addGame(conn, 2, mode=2)
    other = findMyGame(conn, 2, account_id=ACCOUNT_ID)
    assert other is not None
    assert participantStatus(other, (3,)) == STATUS_NOT_TARGET
