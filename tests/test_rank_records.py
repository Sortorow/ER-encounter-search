"""順位の記録(core/rank_records.py)のテスト。偽の値だけを使い、実際の API は呼ばない。"""

import logging
from datetime import datetime, timedelta

import pytest

from er_encounter_search.api.errors import ApiAuthError, ApiResponseError
from er_encounter_search.core.accounts import removeAccount
from er_encounter_search.core.data_deletion import DeletionRange, deleteData, previewDeletion
from er_encounter_search.core.encounter_sync import EncounterProgress
from er_encounter_search.core.rank_records import (
    RANK_FAILED,
    RANK_NO_SEASON,
    RANK_NONE,
    RANK_SAVED,
    RANK_UNCHANGED,
    RankOutcome,
    loadRankHistory,
)
from er_encounter_search.core.sync_all import SeasonsFailed, syncAll
from er_encounter_search.display import (
    describeDeletionConfirmation,
    describeDeletionResult,
    describeDeletionTarget,
)
from er_encounter_search.store import db, rank_repo
from er_encounter_search.store.game_filter import GameFilter
from er_encounter_search.store.rank_repo import RankRecord
from er_encounter_search.sync_text import rankNote
from fakes import (
    FIXTURE_MY_NICKNAME,
    L10N_URL_V1,
    FakeDownloadServer,
    QueuedTransport,
    jsonResponse,
    loadL10nSample,
    makeClient,
    makeFixtureServer,
    privateTexts,
)
from game_data import ACCOUNT_ID, addGame, useAccount

NOW = datetime.fromisoformat("2026-12-20T12:00:00+09:00")
STANDING = {"mmr": 3060, "rank": 54321, "serverRank": 0}


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def server():
    fixture_server = makeFixtureServer(only_detailed=True)
    fixture_server.ranks[FIXTURE_MY_NICKNAME] = dict(STANDING)
    return fixture_server


def runSync(server, conn, *, now=NOW, on_event=None, **kwargs):
    """syncAll を実行し、通知された値の一覧を返す。"""
    useAccount(conn, FIXTURE_MY_NICKNAME)
    events = []

    def handle(event):
        events.append(event)
        if on_event is not None:
            on_event(event)

    downloads = FakeDownloadServer({L10N_URL_V1: loadL10nSample()})
    syncAll(
        makeClient(server),
        conn,
        target_modes=[2, 3],
        full=False,
        session_factory=lambda: downloads,
        on_event=handle,
        now=lambda: now,
        **kwargs,
    )
    return events


def outcomeOf(events) -> RankOutcome:
    [outcome] = [event for event in events if isinstance(event, RankOutcome)]
    return outcome


def records(conn, account_id=ACCOUNT_ID) -> list[RankRecord]:
    return rank_repo.listRankRecords(conn, account_id=account_id, since=None, until=None)


def save(conn, dtm: str, rank: int, *, season_id=9, rp=3000, account_id=ACCOUNT_ID):
    with db.transaction(conn):
        record = RankRecord(f"{dtm}:00:00+09:00", season_id, rp, rank, None)
        rank_repo.saveRankRecord(conn, record, account_id=account_id)


# ---- API の応答 ----


def getRank(response):
    transport = QueuedTransport([response])
    return makeClient(transport).getRank("uid/1+x", 9), transport


def testGetRankReadsTheStandingOfTheSquadRank():
    body = {"code": 200, "userRank": STANDING | {"serverRank": 12, "nickname": "Me"}}
    standing, transport = getRank(jsonResponse(body))
    assert (standing.rp, standing.rank, standing.server_rank) == (3060, 54321, 12)
    assert transport.calls[0][0].endswith("/v1/rank/uid/uid%2F1%2Bx/9/3")


@pytest.mark.parametrize(
    "body",
    [
        {"code": 404},
        {"code": 200},
        {"code": 200, "userRank": None},
        {"code": 200, "userRank": STANDING | {"rank": 0}},
    ],
)
def testNoStanding(body):
    assert getRank(jsonResponse(body))[0] is None


@pytest.mark.parametrize("rank", [[], {}, STANDING | {"rank": "1"}, STANDING | {"mmr": True}])
def testUnexpectedStandingIsAnError(rank):
    with pytest.raises(ApiResponseError):
        getRank(jsonResponse({"code": 200, "userRank": rank}))


# ---- 同期 ----


def testSyncRecordsTheStandingRightAfterTheList(server, conn, caplog):
    with caplog.at_level(logging.INFO):
        events = runSync(server, conn)
    assert outcomeOf(events).status == RANK_SAVED
    assert records(conn) == [RankRecord("2026-12-20T12:00:00+09:00", 9, 3060, 54321, None)]
    # ニックネーム検索は1回だけで、同じ userId を使う。順位は、試合詳細より先に取る
    assert server.countRequests("/v1/user/nickname") == 1
    paths = [url.split("/v1/")[-1] for url in server.requests]
    rank_index = next(i for i, path in enumerate(paths) if path.startswith("rank/"))
    assert paths[rank_index - 1].startswith("user/games/")
    assert paths[rank_index + 1].startswith("games/")
    # userId は DB に残さず、名前と順位はログに書かない
    dump = "\n".join(conn.iterdump())
    assert server.user_ids[FIXTURE_MY_NICKNAME] not in dump
    for text in privateTexts(server, "54321", "3060"):
        assert text not in caplog.text


def testSameValuesAreNotRecordedAgain(server, conn):
    runSync(server, conn)
    assert outcomeOf(runSync(server, conn, now=NOW + timedelta(days=1))).status == RANK_UNCHANGED
    # RP が同じでも、順位が変われば記録する
    server.ranks[FIXTURE_MY_NICKNAME]["rank"] = 54000
    assert outcomeOf(runSync(server, conn, now=NOW + timedelta(days=2))).status == RANK_SAVED
    assert [record.rank for record in records(conn)] == [54321, 54000]


def testNoStandingIsNotAProblem(server, conn):
    server.ranks.clear()
    outcome = outcomeOf(runSync(server, conn))
    assert outcome.status == RANK_NONE and rankNote(outcome) is None
    assert records(conn) == []


def testNoRequestBetweenSeasons(server, conn):
    now = datetime.fromisoformat("2026-11-12T10:00:00+09:00")
    outcome = outcomeOf(runSync(server, conn, now=now))
    assert outcome.status == RANK_NO_SEASON and rankNote(outcome) is None
    assert server.countRequests("/v1/rank/") == 0


def testFailuresAreReportedButDoNotStopTheSync(server, conn):
    server.ranks[FIXTURE_MY_NICKNAME]["rank"] = "?"
    events = runSync(server, conn)
    outcome = outcomeOf(events)
    assert outcome.status == RANK_FAILED
    note = rankNote(outcome)
    assert note is not None and note.startswith("「MyPlayer」の順位を記録できませんでした(")
    assert sum(isinstance(event, EncounterProgress) for event in events) == 2


def testSeasonsFailureKeepsTheSavedOnes(server, conn):
    runSync(server, conn)
    del server.game_data["Season"]
    server.ranks[FIXTURE_MY_NICKNAME]["rank"] = 54000
    events = runSync(server, conn, now=NOW + timedelta(days=1))
    [failed] = [event for event in events if isinstance(event, SeasonsFailed)]
    assert "シーズンの期間を取得できませんでした" in failed.describe()
    assert outcomeOf(events).status == RANK_SAVED


def testAuthErrorAtTheRankStops(server, conn):
    # 名前(1〜3回目)、シーズン、ニックネーム、一覧の次
    server.overrides[7] = jsonResponse({}, status_code=403)
    with pytest.raises(ApiAuthError):
        runSync(server, conn)
    assert server.requests[-1].count("/v1/rank/") == 1


def testRecordRemainsWhenCancelledDuringDetails(server, conn):
    cancelled = []

    def cancelAtDetail(event):
        if isinstance(event, EncounterProgress):
            cancelled.append(True)

    runSync(server, conn, on_event=cancelAtDetail, should_cancel=lambda: bool(cancelled))
    assert len(server.requestedGameIds()) == 1
    assert len(records(conn)) == 1


# ---- 終わったシーズンの最後の順位 ----

# シーズン7は 2026-11-12 09:00 まで(fakes.py)
SEASON_7_LAST = "2026-11-12T08:59:59+09:00"
SEASON_7_END = datetime.fromisoformat("2026-11-12T09:00:00+09:00")
FINAL = {"mmr": 2800, "rank": 777, "serverRank": 0}


@pytest.fixture
def played(server, conn):
    """シーズン7に Rank の試合が1件ある DB。"""
    useAccount(conn, FIXTURE_MY_NICKNAME)
    addGame(conn, 900001, "2026-11-01T21:00:00+09:00", mode=3)
    server.past_ranks[7] = dict(FINAL)


def finalOutcomes(events) -> list[str]:
    return [e.status for e in events if isinstance(e, RankOutcome) and e.is_final]


def testFinalRankOfTheEndedSeasonIsRecordedOnce(server, conn, played, caplog):
    with caplog.at_level(logging.INFO):
        events = runSync(server, conn)
    assert finalOutcomes(events) == [RANK_SAVED]
    assert records(conn) == [
        RankRecord(SEASON_7_LAST, 7, 2800, 777, None, is_final=True),
        RankRecord("2026-12-20T12:00:00+09:00", 9, 3060, 54321, None),
    ]
    assert server.countRequests("/v1/user/nickname") == 1
    for text in privateTexts(server, "777", "2800"):
        assert text not in caplog.text
    # 2回目からは、今のシーズンの順位だけを取得する
    server.requests.clear()
    assert finalOutcomes(runSync(server, conn, now=NOW + timedelta(days=1))) == []
    assert server.countRequests("/v1/rank/") == 1
    # シーズンで絞り込むと出る
    season = GameFilter(ACCOUNT_ID, since="2026-08-13T12:00:00+09:00", until=str(SEASON_7_END))
    assert [point.record.rank for point in loadRankHistory(conn, season)] == [777]


def testFinalRankWaitsForADay(server, conn, played):
    early = SEASON_7_END + timedelta(hours=23, minutes=59)
    assert finalOutcomes(runSync(server, conn, now=early)) == []
    # 今のシーズンが分からない間でも、取得する
    assert finalOutcomes(runSync(server, conn, now=SEASON_7_END + timedelta(days=1))) == [
        RANK_SAVED
    ]


@pytest.mark.parametrize("mode", [None, 2])
def testFinalRankIsOnlyForSeasonsWithRankGames(server, conn, mode):
    useAccount(conn, FIXTURE_MY_NICKNAME)
    if mode is not None:
        addGame(conn, 900001, "2026-11-01T21:00:00+09:00", mode=mode)
    assert finalOutcomes(runSync(server, conn)) == []
    assert server.countRequests("/v1/rank/") == 1


def testNoFinalRankIsRememberedButNotShown(server, conn, played):
    server.past_ranks[7]["rank"] = 0
    events = runSync(server, conn)
    assert finalOutcomes(events) == [RANK_NONE]
    assert all(rankNote(e) is None for e in events if isinstance(e, RankOutcome))
    assert [record.season_id for record in records(conn)] == [9]
    assert previewDeletion(conn, DeletionRange(None), NOW).rank_record_count == 1
    assert finalOutcomes(runSync(server, conn)) == []


def testFailedFinalRankIsRetried(server, conn, played):
    server.past_ranks[7]["rank"] = "?"
    events = runSync(server, conn)
    assert finalOutcomes(events) == [RANK_FAILED]
    [note] = [rankNote(e) for e in events if isinstance(e, RankOutcome) and e.is_final]
    assert note is not None
    assert note.startswith("「MyPlayer」の終わったシーズンの最後の順位を記録できませんでした(")
    # 試合詳細(2件と、足した1件)は続ける
    assert sum(isinstance(event, EncounterProgress) for event in events) == 3
    server.past_ranks[7] = dict(FINAL)
    assert finalOutcomes(runSync(server, conn)) == [RANK_SAVED]


def testCancelBeforeTheFinalRank(server, conn, played):
    cancelled = []

    def cancelAtRank(event):
        if isinstance(event, RankOutcome):
            cancelled.append(True)

    events = runSync(server, conn, on_event=cancelAtRank, should_cancel=lambda: bool(cancelled))
    assert finalOutcomes(events) == []
    assert finalOutcomes(runSync(server, conn)) == [RANK_SAVED]


def testFinalRankIsRecordedForEachAccount(server, conn, played):
    server.addNickname("MySub", [])
    useAccount(conn, "MySub", 2)
    # 試合があるのは1つ目のアカウントだけ
    assert finalOutcomes(runSync(server, conn)) == [RANK_SAVED]
    assert records(conn, 2) == []


# ---- 推移 ----


def testHistoryComparesOnlyWithinTheSeason(conn):
    save(conn, "2026-11-10T21", 900, season_id=7)
    save(conn, "2026-11-20T21", 5000)
    save(conn, "2026-11-21T21", 4800)
    save(conn, "2026-11-25T01", 4900)
    points = loadRankHistory(conn, GameFilter(ACCOUNT_ID))
    assert [point.improvement for point in points] == [None, None, 200, -100]
    assert [point.idle_days for point in points] == [0, 10, 1, 4]
    assert [point.is_after_break for point in points] == [False, True, False, True]


def testHistoryIsLimitedToTheAccountAndThePeriod(conn):
    useAccount(conn, "MySub", 2)
    save(conn, "2026-12-01T12", 1)
    save(conn, "2026-12-02T12", 2)
    save(conn, "2026-12-03T12", 3)
    save(conn, "2026-12-02T12", 99, account_id=2)
    period = GameFilter(
        ACCOUNT_ID, since="2026-12-02T03:00:00+00:00", until="2026-12-03T12:00:00+09:00"
    )
    assert [point.record.rank for point in loadRankHistory(conn, period)] == [2]
    with pytest.raises(ValueError, match="アカウント"):
        loadRankHistory(conn, GameFilter(None))


# ---- 削除 ----


def testDeletionRemovesRecordsInTheSameRange(conn):
    save(conn, "2026-11-19T12", 1)
    save(conn, "2026-12-19T12", 2)
    # 試合がなくても、順位の記録があれば消せる
    summary = previewDeletion(conn, DeletionRange(30), NOW)
    assert (summary.game_count, summary.rank_record_count, summary.is_empty) == (0, 1, False)
    assert describeDeletionTarget(summary).endswith(
        "試合 0 件(参加者 延べ 0 人)と、順位の記録 1 件"
    )
    text = describeDeletionConfirmation(summary)
    assert "順位の記録は、同期しても戻りません。" in text and "取り直せます" not in text
    assert "順位の記録 1 件を削除しました" in describeDeletionResult(
        deleteData(conn, DeletionRange(30), NOW)
    )
    assert [record.rank for record in records(conn)] == [2]
    deleteData(conn, DeletionRange(None), NOW)
    assert records(conn) == []


def testRemovingAnAccountRemovesItsRecords(conn):
    useAccount(conn, FIXTURE_MY_NICKNAME)
    useAccount(conn, "MySub", 2)
    save(conn, "2026-12-01T12", 1)
    save(conn, "2026-12-01T12", 2, account_id=2)
    removeAccount(conn, 2, NOW)
    assert records(conn, 2) == [] and len(records(conn)) == 1
