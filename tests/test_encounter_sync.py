import copy
from datetime import datetime, timedelta

import pytest

from er_encounter_search.api.client import TransportResponse
from er_encounter_search.api.errors import ApiAuthError, ApiError, ApiRateLimitError
from er_encounter_search.api.models import parseUserGameRow
from er_encounter_search.core.encounter_sync import DETAIL_MAX_ATTEMPTS, syncEncounters
from er_encounter_search.store import db, repo
from fakes import FakeErServer, loadFixture, makeClient

MY_NICKNAME = "MyPlayer"
TARGET_MODES = (2, 3)
RANK_GAME_ID = 1003  # 2026-12-07 の Rank(24人)。自分はチーム5
NORMAL_GAME_ID = 1020  # 2026-12-12 の Normal(21人)。自分はチーム3
RANK_ROWS = loadFixture("game_rank.json")["userGames"]
NORMAL_ROWS = loadFixture("game_normal.json")["userGames"]
LIST_ROWS = [
    row
    for name in ("user_games_page1.json", "user_games_page2.json")
    for row in loadFixture(name)["userGames"]
]
# どの試合の開始からも24時間以上たっている時刻(終了済みの試合のテストで使う)
LATE_NOW = datetime.fromisoformat("2026-12-20T00:00:00+09:00")


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


def listRow(game_id: int) -> dict:
    return next(row for row in LIST_ROWS if row["gameId"] == game_id)


def insertMyGames(conn, game_ids) -> None:
    with db.transaction(conn):
        repo.insertMyGames(conn, [parseUserGameRow(listRow(gid)) for gid in game_ids], "T")


def startOf(game_id: int) -> datetime:
    return datetime.fromisoformat(parseUserGameRow(listRow(game_id)).start_dtm)


def runSync(conn, server, now=LATE_NOW, **kwargs):
    return syncEncounters(
        makeClient(server), conn, target_modes=TARGET_MODES, now=lambda: now, **kwargs
    )


def statusOf(conn, game_id: int) -> tuple[str, int]:
    row = conn.execute(
        "SELECT detail_status, detail_attempts FROM my_games WHERE game_id = ?", (game_id,)
    ).fetchone()
    return row["detail_status"], row["detail_attempts"]


def encountersOf(conn, game_id: int) -> dict[str, dict]:
    rows = conn.execute("SELECT * FROM encounters WHERE game_id = ?", (game_id,))
    return {row["nickname"]: dict(row) for row in rows}


def withoutRankOne(rows: list[dict]) -> list[dict]:
    """進行中の試合を模す(1位のチームの行がまだない)。"""
    return [row for row in rows if row["gameRank"] != 1]


def testAlliesAndEnemiesAreStoredAndSelfIsExcluded(conn):
    insertMyGames(conn, [RANK_GAME_ID, NORMAL_GAME_ID])
    server = FakeErServer({}, game_details={RANK_GAME_ID: RANK_ROWS, NORMAL_GAME_ID: NORMAL_ROWS})

    result = runSync(conn, server)

    assert (result.total, result.completed, result.pending, result.failed) == (2, 2, 0, 0)
    assert not result.cancelled
    rank = encountersOf(conn, RANK_GAME_ID)
    assert len(rank) == 23
    assert MY_NICKNAME not in rank
    assert {name for name, row in rank.items() if row["relation"] == "ally"} == {
        "Player09",
        "Player22",
    }
    normal = encountersOf(conn, NORMAL_GAME_ID)
    assert len(normal) == 20
    assert {name for name, row in normal.items() if row["relation"] == "ally"} == {
        "Player25",
        "Player33",
    }
    assert statusOf(conn, RANK_GAME_ID) == ("complete", 0)
    assert statusOf(conn, NORMAL_GAME_ID) == ("complete", 0)


def testParticipantColumnsAndBotValuesAreStored(conn):
    rows = copy.deepcopy(RANK_ROWS)
    source = next(row for row in rows if row["nickname"] == "Player01")
    bot_like = next(row for row in rows if row["nickname"] == "Player02")
    bot_like["mlbot"] = True
    del bot_like["isMLBot"]
    bot_like["botLevel"] = "x"  # 型が想定外なら NULL にする
    insertMyGames(conn, [RANK_GAME_ID])
    runSync(conn, FakeErServer({}, game_details={RANK_GAME_ID: rows}))

    stored = encountersOf(conn, RANK_GAME_ID)
    player01 = stored["Player01"]
    assert player01["nickname_norm"] == "player01"
    assert player01["relation"] == "enemy"
    assert (
        player01["team_number"],
        player01["character_num"],
        player01["game_rank"],
        player01["pre_made"],
        player01["give_up"],
    ) == (
        source["teamNumber"],
        source["characterNum"],
        source["gameRank"],
        source["preMade"],
        source["giveUp"],
    )
    assert (player01["ml_bot"], player01["is_ml_bot"], player01["bot_level"]) == (0, 0, 0)
    player02 = stored["Player02"]
    assert (player02["ml_bot"], player02["is_ml_bot"], player02["bot_level"]) == (1, None, None)


def testDuplicateNicknameKeepsFirstRow(conn):
    rows = copy.deepcopy(RANK_ROWS)
    duplicate = copy.deepcopy(next(row for row in rows if row["nickname"] == "Player01"))
    duplicate["teamNumber"] = 5  # 2つ目の行は自分のチームにしておく
    rows.append(duplicate)
    insertMyGames(conn, [RANK_GAME_ID])
    runSync(conn, FakeErServer({}, game_details={RANK_GAME_ID: rows}))

    stored = encountersOf(conn, RANK_GAME_ID)
    assert len(stored) == 23
    assert stored["Player01"]["relation"] == "enemy"
    assert stored["Player01"]["team_number"] == 2


def testInProgressGameIsPendingThenCompleted(conn):
    insertMyGames(conn, [RANK_GAME_ID])
    server = FakeErServer({}, game_details={RANK_GAME_ID: withoutRankOne(RANK_ROWS)})
    soon = startOf(RANK_GAME_ID) + timedelta(hours=1)

    first = runSync(conn, server, now=soon)
    assert (first.completed, first.pending) == (0, 1)
    assert statusOf(conn, RANK_GAME_ID) == ("pending", 0)
    assert encountersOf(conn, RANK_GAME_ID) == {}

    # 試合が終わった後の同期で、全員分が保存される
    server.game_details[RANK_GAME_ID] = RANK_ROWS
    second = runSync(conn, server, now=soon + timedelta(minutes=30))
    assert (second.completed, second.pending) == (1, 0)
    assert statusOf(conn, RANK_GAME_ID) == ("complete", 0)
    assert len(encountersOf(conn, RANK_GAME_ID)) == 23


def testPendingGameIsCompletedAfter24Hours(conn):
    insertMyGames(conn, [RANK_GAME_ID])
    server = FakeErServer({}, game_details={RANK_GAME_ID: withoutRankOne(RANK_ROWS)})
    start = startOf(RANK_GAME_ID)

    runSync(conn, server, now=start + timedelta(hours=23, minutes=59))
    assert statusOf(conn, RANK_GAME_ID) == ("pending", 0)

    # 24時間たっても1位のチームがいなければ、その時点の行で確定させる
    runSync(conn, server, now=start + timedelta(hours=24))
    assert statusOf(conn, RANK_GAME_ID) == ("complete", 0)
    assert len(encountersOf(conn, RANK_GAME_ID)) == 20  # 24人 - 1位の3人 - 自分


def testRefetchDoesNotConflictWithPrimaryKey(conn):
    insertMyGames(conn, [RANK_GAME_ID])
    server = FakeErServer({}, game_details={RANK_GAME_ID: RANK_ROWS})
    runSync(conn, server)
    conn.execute("UPDATE my_games SET detail_status = 'none'")

    result = runSync(conn, server)
    assert result.completed == 1
    assert len(encountersOf(conn, RANK_GAME_ID)) == 23


def testCancelBetweenGamesAndResume(conn):
    insertMyGames(conn, [RANK_GAME_ID, NORMAL_GAME_ID])
    server = FakeErServer({}, game_details={RANK_GAME_ID: RANK_ROWS, NORMAL_GAME_ID: NORMAL_ROWS})
    answers = iter([False, True])  # 1試合目の前は続行、2試合目の前でキャンセル

    first = runSync(conn, server, should_cancel=lambda: next(answers))
    assert first.cancelled
    assert (first.total, first.completed) == (2, 1)
    # 古い順に処理するので、Rank(12/07)が先
    assert server.requestedGameIds() == [RANK_GAME_ID]
    assert statusOf(conn, NORMAL_GAME_ID) == ("none", 0)

    server.requests.clear()
    second = runSync(conn, server)
    assert not second.cancelled
    assert (second.total, second.completed) == (1, 1)
    assert server.requestedGameIds() == [NORMAL_GAME_ID]


def rankRowsWithoutMe() -> list[dict]:
    return [row for row in RANK_ROWS if row["nickname"] != MY_NICKNAME]


@pytest.mark.parametrize(
    "rank_detail",
    [
        None,  # 本文の code 404(ApiNotFoundError)
        [],  # userGames が空(ApiResponseError)
        [{"nickname": "Broken"}],  # 必須フィールドがない(ApiResponseError)
        rankRowsWithoutMe(),  # 自分の行がない
    ],
    ids=["not-found", "empty", "broken-row", "my-row-missing"],
)
def testPerGameErrorMarksFailedAndContinues(conn, rank_detail):
    insertMyGames(conn, [RANK_GAME_ID, NORMAL_GAME_ID])
    details = {NORMAL_GAME_ID: NORMAL_ROWS}
    if rank_detail is not None:
        details[RANK_GAME_ID] = rank_detail
    server = FakeErServer({}, game_details=details)

    result = runSync(conn, server)

    assert (result.completed, result.failed) == (1, 1)
    assert statusOf(conn, RANK_GAME_ID) == ("failed", 1)
    assert encountersOf(conn, RANK_GAME_ID) == {}
    assert statusOf(conn, NORMAL_GAME_ID) == ("complete", 0)


def testGameFailingMaxAttemptsIsNoLongerFetched(conn):
    insertMyGames(conn, [RANK_GAME_ID])
    server = FakeErServer({})  # 試合詳細はすべて 404
    for _ in range(DETAIL_MAX_ATTEMPTS):
        runSync(conn, server)
    assert statusOf(conn, RANK_GAME_ID) == ("failed", DETAIL_MAX_ATTEMPTS)

    server.requests.clear()
    result = runSync(conn, server)
    assert result.total == 0
    assert server.requestedGameIds() == []


def testFailedGameSucceedsOnRetry(conn):
    insertMyGames(conn, [RANK_GAME_ID])
    server = FakeErServer({})
    runSync(conn, server)
    assert statusOf(conn, RANK_GAME_ID) == ("failed", 1)

    server.game_details[RANK_GAME_ID] = RANK_ROWS
    runSync(conn, server)
    assert statusOf(conn, RANK_GAME_ID)[0] == "complete"
    assert len(encountersOf(conn, RANK_GAME_ID)) == 23


@pytest.mark.parametrize(
    ("responses", "expected_error"),
    [
        ([TransportResponse(403, "")], ApiAuthError),
        ([TransportResponse(503, "")], ApiError),
        ([TransportResponse(429, "")] * 4, ApiRateLimitError),
    ],
    ids=["403", "503", "429-limit"],
)
def testFatalErrorStopsSyncWithoutChangingStatus(conn, responses, expected_error):
    insertMyGames(conn, [RANK_GAME_ID, NORMAL_GAME_ID])
    server = FakeErServer({}, game_details={RANK_GAME_ID: RANK_ROWS, NORMAL_GAME_ID: NORMAL_ROWS})
    # 1回目(Rank)は成功、2回目以降(Normal とその再試行)はエラー
    for offset, response in enumerate(responses):
        server.overrides[2 + offset] = response

    with pytest.raises(expected_error):
        runSync(conn, server)

    assert statusOf(conn, RANK_GAME_ID) == ("complete", 0)
    assert statusOf(conn, NORMAL_GAME_ID) == ("none", 0)
    assert encountersOf(conn, NORMAL_GAME_ID) == {}


def testProgressIsReportedPerGame(conn):
    insertMyGames(conn, [RANK_GAME_ID, NORMAL_GAME_ID])
    server = FakeErServer({}, game_details={NORMAL_GAME_ID: NORMAL_ROWS})
    progress = []
    runSync(conn, server, on_progress=progress.append)
    assert [(p.done, p.total, p.game_id, p.outcome) for p in progress] == [
        (1, 2, RANK_GAME_ID, "failed"),
        (2, 2, NORMAL_GAME_ID, "complete"),
    ]


def testSelectDetailTargets(conn):
    all_ids = [row["gameId"] for row in LIST_ROWS]
    insertMyGames(conn, all_ids)
    cobalt_ids = {row["gameId"] for row in LIST_ROWS if row["matchingMode"] == 6}
    assert cobalt_ids  # フィクスチャに Cobalt が1件ある
    conn.executemany(
        "UPDATE my_games SET detail_status = ?, detail_attempts = ? WHERE game_id = ?",
        [
            ("complete", 0, 1001),
            ("failed", DETAIL_MAX_ATTEMPTS, 1002),
            ("failed", DETAIL_MAX_ATTEMPTS - 1, 1003),
            ("pending", 0, 1004),
        ],
    )

    targets = repo.selectDetailTargets(conn, TARGET_MODES, DETAIL_MAX_ATTEMPTS)
    target_ids = [target.game_id for target in targets]

    expected = set(all_ids) - cobalt_ids - {1001, 1002}
    assert set(target_ids) == expected
    assert {1003, 1004} <= set(target_ids)
    # 古い順(開始時刻の昇順)
    starts = [datetime.fromisoformat(target.start_dtm) for target in targets]
    assert starts == sorted(starts)
    assert all(target.my_nickname == MY_NICKNAME for target in targets)
    assert repo.selectDetailTargets(conn, (), DETAIL_MAX_ATTEMPTS) == []


def testNoTargets(conn):
    result = runSync(conn, FakeErServer({}))
    assert (result.total, result.completed, result.cancelled) == (0, 0, False)
