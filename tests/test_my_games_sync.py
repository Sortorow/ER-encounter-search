import pytest

from er_encounter_search.api import models, own_stats
from er_encounter_search.api.client import TransportResponse
from er_encounter_search.api.errors import ApiAuthError, ApiResponseError
from er_encounter_search.api.own_stats import OWN_STATS_KEYS
from er_encounter_search.core.my_games_sync import MyNicknameNotFoundError, syncMyGames
from er_encounter_search.store import account_repo, db, game_repo, meta_repo
from er_encounter_search.store.game_filter import GameFilter
from fakes import (
    FAKE_EXCLUDED_FIELDS,
    FAKE_OWN_STATS_SAVED,
    FakeErServer,
    makeClient,
    makeGameRow,
    withOwnStats,
)
from game_data import ACCOUNT_ID, useAccount

MY_NICKNAME = "Me"


def makeGames(first_id: int, count: int) -> list[dict]:
    """新しい順(game_id の降順)に並んだ試合の一覧を作る。"""
    return [makeGameRow(first_id + count - 1 - i, nickname=MY_NICKNAME) for i in range(count)]


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


def readToEnd(conn) -> bool:
    """今の読み方の版で、一覧を最後まで読み終えた記録があるか。"""
    version = f"{models.PARSER_VERSION}.{own_stats.OWN_STATS_KEYS_VERSION}"
    return account_repo.loadAccount(conn, ACCOUNT_ID).list_read_version == version


def storedIds(conn) -> set[int]:
    return {row["game_id"] for row in conn.execute("SELECT game_id FROM games")}


def testInitialSyncReadsAllPages(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 25)})
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME), now=lambda: "T1")

    assert len(result.new_game_ids) == 25
    assert result.pages_read == 3
    assert result.backfill_done and not result.cancelled
    assert storedIds(conn) == set(range(1000000, 1000025))
    assert readToEnd(conn)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).last_sync_at == "T1"
    assert server.countRequests("/v1/user/nickname") == 1
    assert server.countRequests("/v1/user/games/uid/") == 3


def testIncrementalSyncStopsAtFullyKnownPage(conn):
    games = makeGames(1000000, 25)
    server = FakeErServer({MY_NICKNAME: games})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))

    # 新しい試合を3件、先頭に追加する
    games[:0] = makeGames(1000025, 3)
    server.requests.clear()
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))

    assert sorted(result.new_game_ids) == [1000025, 1000026, 1000027]
    # 1ページ目(新規3件+既存7件)、2ページ目(全部既存)で止まる
    assert result.pages_read == 2
    assert server.countRequests("/v1/user/games/uid/") == 2


def testRerunAfterInterruptedInitialSyncFetchesRemainingPages(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 25)})
    first = syncMyGames(
        makeClient(server), conn, useAccount(conn, MY_NICKNAME), should_cancel=lambda: True
    )

    assert first.cancelled
    assert first.pages_read == 1
    assert len(storedIds(conn)) == 10
    assert not readToEnd(conn)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).last_sync_at is None

    # 新しい試合がなくても(1ページ目が全部既存でも)、初回が終わっていなければ最後まで読む
    second = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert second.pages_read == 3
    assert len(second.new_game_ids) == 15
    assert storedIds(conn) == set(range(1000000, 1000025))
    assert second.backfill_done


def testExistingDetailStatusIsNotOverwritten(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 5)})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    conn.execute("UPDATE games SET detail_status = 'complete', detail_attempts = 2")

    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    statuses = {
        (row["detail_status"], row["detail_attempts"])
        for row in conn.execute("SELECT detail_status, detail_attempts FROM games")
    }
    assert statuses == {("complete", 2)}


def testStoresNicknameTeamAndOffsetDatetime(conn):
    game = makeGameRow(1000000, nickname=MY_NICKNAME, teamNumber=7, gameRank=3)
    server = FakeErServer({MY_NICKNAME: [game]})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    row = conn.execute("SELECT * FROM games JOIN account_games USING (game_id)").fetchone()
    assert row["nickname"] == MY_NICKNAME
    assert row["team_number"] == 7
    assert row["game_rank"] == 3
    assert row["start_dtm"].endswith("+09:00")
    assert row["detail_status"] == "none"
    # アカウントの名前は、設定の今の名前になる
    assert account_repo.loadAccount(conn, ACCOUNT_ID).nickname == MY_NICKNAME


def testNicknameNotFound(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 3)})
    with pytest.raises(MyNicknameNotFoundError):
        syncMyGames(makeClient(server), conn, useAccount(conn, "SomeoneElse"))
    assert storedIds(conn) == set()
    assert account_repo.loadAccount(conn, ACCOUNT_ID).last_sync_at is None


def testApiErrorMidwayKeepsSavedPages(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 25)})
    # 1回目: ニックネーム、2回目: 1ページ目、3回目: 2ページ目で 403
    server.overrides[3] = TransportResponse(403, "")
    with pytest.raises(ApiAuthError):
        syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert len(storedIds(conn)) == 10
    assert not readToEnd(conn)


def testProgressIsReportedPerPage(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 15)})
    progress = []
    syncMyGames(
        makeClient(server), conn, useAccount(conn, MY_NICKNAME), on_progress=progress.append
    )
    assert [(p.pages_read, p.rows_read, p.new_count) for p in progress] == [
        (1, 10, 10),
        (2, 15, 15),
    ]


# ---- 差分(最新の情報を取得)と全体(同期)。削除した範囲の扱い(PLAN.md 13章) ----

# makeGameRow は 2026-12-10 の、game_id % 1440 分の時刻にする。1000000 は 10:40、1分ずつ新しくなる
# この日時より前(1000000〜1000009)を、削除した範囲にする
DELETED_BEFORE = "2026-12-10T10:50:00+09:00"


def deleteOldGames(conn) -> None:
    """データの削除(core/data_deletion.py)の後と同じ状態にする。"""
    with db.transaction(conn):
        game_repo.deleteMyGames(conn, GameFilter(until=DELETED_BEFORE, account_id=ACCOUNT_ID))
        account_repo.setAccountValue(conn, "deleted_before", DELETED_BEFORE, account_id=ACCOUNT_ID)


@pytest.fixture
def synced_then_deleted(conn):
    """25試合を取得した後、古い10試合を削除し、新しい試合を3件増やしたサーバー。"""
    games = makeGames(1000000, 25)
    server = FakeErServer({MY_NICKNAME: games})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    deleteOldGames(conn)
    assert storedIds(conn) == set(range(1000010, 1000025))
    games[:0] = makeGames(1000025, 3)
    server.requests.clear()
    return server


def testUpdateDoesNotRefetchDeletedGames(conn, synced_then_deleted):
    server = synced_then_deleted
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME), now=lambda: "T2")

    assert sorted(result.new_game_ids) == [1000025, 1000026, 1000027]
    # 1ページ目(新規3件+保存済み7件)、2ページ目(保存済み8件+削除した範囲2件)で止まる
    assert result.pages_read == 2
    assert result.skipped_deleted == 2
    assert result.restored_count == 0
    assert storedIds(conn) == set(range(1000010, 1000028))
    # 削除した範囲の記録は残す(次の差分でも取り直さない)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before == DELETED_BEFORE
    assert account_repo.loadAccount(conn, ACCOUNT_ID).last_sync_at == "T2"


def testUpdateStopsAtPageOfOnlyDeletedGames(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 25)})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    # すべて削除した(今より前を削除した範囲にした)ことにする
    with db.transaction(conn):
        game_repo.deleteMyGames(conn, GameFilter(account_id=ACCOUNT_ID))
        account_repo.setAccountValue(
            conn, "deleted_before", "2026-12-15T12:00:00+09:00", account_id=ACCOUNT_ID
        )
    server.requests.clear()

    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    # 1ページ目がすべて削除した範囲なので、そこで止まり、何も保存しない
    assert result.new_game_ids == []
    assert result.pages_read == 1
    assert result.skipped_deleted == 10
    assert storedIds(conn) == set()


def testUnfinishedInitialSyncStillSkipsDeletedGames(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 25)})
    # 初回を1ページ目で止め(新しい15件のうち10件を保存)、その後で古い範囲を削除した
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME), should_cancel=lambda: True)
    deleteOldGames(conn)

    # 初回の続きは最後まで読むが、削除した範囲は保存しない
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert result.pages_read == 3
    assert result.backfill_done
    assert result.skipped_deleted == 10
    assert storedIds(conn) == set(range(1000010, 1000025))


def testFullSyncRestoresDeletedGamesAndForgetsTheRange(conn, synced_then_deleted):
    server = synced_then_deleted
    progress = []
    result = syncMyGames(
        makeClient(server),
        conn,
        useAccount(conn, MY_NICKNAME),
        full=True,
        on_progress=progress.append,
    )

    # 新しい試合があってもなくても、最後のページまで読む
    assert result.pages_read == 3
    assert [p.pages_read for p in progress] == [1, 2, 3]
    assert result.restored_count == 10
    assert len(result.new_game_ids) == 13  # 新しい3件+取り直した10件
    assert storedIds(conn) == set(range(1000000, 1000028))
    # 取り直した試合は、試合詳細もこれから取り直す
    restored = conn.execute(
        "SELECT DISTINCT detail_status FROM games WHERE game_id < 1000010"
    ).fetchall()
    assert [row["detail_status"] for row in restored] == [game_repo.DETAIL_NONE]
    # 最後まで読めたので、削除した範囲の記録は消す
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before is None


def testFullSyncWithNothingNewStillReadsAllPages(conn):
    server = FakeErServer({MY_NICKNAME: makeGames(1000000, 25)})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    server.requests.clear()

    result = syncMyGames(
        makeClient(server), conn, useAccount(conn, MY_NICKNAME), full=True, now=lambda: "T3"
    )
    assert result.new_game_ids == []
    assert result.pages_read == 3
    assert server.countRequests("/v1/user/games/uid/") == 3
    assert account_repo.loadAccount(conn, ACCOUNT_ID).last_sync_at == "T3"


def testCancelledFullSyncKeepsTheDeletedRange(conn, synced_then_deleted):
    server = synced_then_deleted
    result = syncMyGames(
        makeClient(server),
        conn,
        useAccount(conn, MY_NICKNAME),
        full=True,
        should_cancel=lambda: True,
    )
    assert result.cancelled
    assert result.pages_read == 1
    # 最後まで読んでいないので、記録は残す(残りは、次の同期で取り直す)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before == DELETED_BEFORE

    rest = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME), full=True)
    assert rest.restored_count == 10
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before is None


# ---- 自分の成績(PLAN_STATS.md 4.2節、4.3節)。成績の値はすべて偽の値 ----


def makeGamesWithStats(first_id: int, count: int) -> list[dict]:
    return [withOwnStats(row) for row in makeGames(first_id, count)]


def statsIds(conn) -> set[int]:
    return {row["game_id"] for row in conn.execute("SELECT game_id FROM account_game_stats")}


def forgetStats(conn) -> None:
    """成績を保存する前の版で同期した DB(バージョン3から上げた DB)と同じ状態にする。"""
    with db.transaction(conn):
        conn.execute("DELETE FROM account_game_stats")
        account_repo.setAccountValue(conn, "list_read_version", None, account_id=ACCOUNT_ID)


def testNewGamesAreSavedWithOwnStats(conn):
    server = FakeErServer({MY_NICKNAME: makeGamesWithStats(1000000, 15)})
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME), now=lambda: "T1")

    assert statsIds(conn) == set(range(1000000, 1000015))
    assert result.stats_filled == 0  # 新しい試合の成績は、埋めた数に入れない
    saved = game_repo.loadMyGameStats(conn, 1000003, account_id=ACCOUNT_ID)
    for key, value in FAKE_OWN_STATS_SAVED.items():
        assert saved[key] == value, key
    # 許可リストの外のキー、文字列、my_games と重なるキーは保存しない
    assert set(saved) <= OWN_STATS_KEYS
    for key in (*FAKE_EXCLUDED_FIELDS, "gameId", "nickname", "startDtm", "characterNum"):
        assert key not in saved, key
    assert readToEnd(conn)


def testUpdateFillsStatsOfExistingGamesByReadingToTheEnd(conn):
    games = makeGamesWithStats(1000000, 25)
    server = FakeErServer({MY_NICKNAME: games})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    forgetStats(conn)
    games[:0] = makeGamesWithStats(1000025, 3)
    server.requests.clear()

    progress = []
    result = syncMyGames(
        makeClient(server), conn, useAccount(conn, MY_NICKNAME), on_progress=progress.append
    )
    # 1ページ目に新しい試合が3件あっても、成績を埋めるために最後まで読む
    assert result.pages_read == 3
    assert sorted(result.new_game_ids) == [1000025, 1000026, 1000027]
    assert result.stats_filled == 25
    assert [(p.new_count, p.stats_filled) for p in progress] == [(3, 7), (3, 17), (3, 25)]
    assert statsIds(conn) == set(range(1000000, 1000028))
    assert readToEnd(conn)

    # 埋め終わった後は、今までどおり数ページで止まる
    server.requests.clear()
    again = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert again.pages_read == 1
    assert again.stats_filled == 0


def testCancelledFillContinuesOnTheNextUpdate(conn):
    server = FakeErServer({MY_NICKNAME: makeGamesWithStats(1000000, 25)})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    forgetStats(conn)

    first = syncMyGames(
        makeClient(server), conn, useAccount(conn, MY_NICKNAME), should_cancel=lambda: True
    )
    assert first.cancelled
    assert first.stats_filled == 10
    assert not readToEnd(conn)

    # 1ページ目は埋め終わっているが、読み切るまでは止まらずに続きを埋める
    second = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert second.pages_read == 3
    assert second.stats_filled == 15
    assert statsIds(conn) == set(range(1000000, 1000025))
    assert readToEnd(conn)


def testStatsAreNotSavedForTheDeletedRange(conn):
    server = FakeErServer({MY_NICKNAME: makeGamesWithStats(1000000, 25)})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    deleteOldGames(conn)
    # 試合を削除すると、その成績も消える
    assert statsIds(conn) == set(range(1000010, 1000025))
    forgetStats(conn)

    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert result.pages_read == 3
    assert result.skipped_deleted == 10
    assert result.stats_filled == 15
    assert storedIds(conn) == statsIds(conn) == set(range(1000010, 1000025))


def testFullSyncSavesStatsOfRestoredGames(conn, synced_then_deleted):
    server = synced_then_deleted
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME), full=True)
    assert result.restored_count == 10
    assert result.stats_filled == 0  # 残っていた試合には、成績がもうある
    assert statsIds(conn) == set(range(1000000, 1000028))


def testRowWithoutStatsKeysIsSavedAsEmptyStats(conn):
    # 許可リストのキーが1つもない行も、空の成績として保存する(何度も読み直さないように)
    games = [
        {key: value for key, value in row.items() if key not in OWN_STATS_KEYS}
        for row in makeGames(1000000, 15)
    ]
    server = FakeErServer({MY_NICKNAME: games})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert game_repo.loadMyGameStats(conn, 1000000, account_id=ACCOUNT_ID) == {}

    server.requests.clear()
    again = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert again.pages_read == 1


# ---- API の仕様変更への備え(docs/PLAN_REFACTORING.md の R1) ----


def breakRow(row: dict) -> dict:
    """必須の値(teamNumber)がない、読めない行にする。"""
    return {key: value for key, value in row.items() if key != "teamNumber"}


def testOneUnreadableRowDoesNotStopTheSync(conn):
    games = makeGames(1000000, 30)
    broken_id = games[12]["gameId"]
    games[12] = breakRow(games[12])
    server = FakeErServer({MY_NICKNAME: games})

    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert result.pages_read == 3
    assert result.unreadable_count == 1
    assert result.backfill_done
    assert storedIds(conn) == set(range(1000000, 1000030)) - {broken_id}

    # 読めない行があっても、残りがすべて保存済みなら、差分は1ページ目で止まる
    server.requests.clear()
    assert syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME)).pages_read == 1


def testNewParserVersionReadsSkippedGamesAgain(conn, monkeypatch):
    games = makeGames(1000000, 30)
    fixed = games[25]
    games[25] = breakRow(fixed)
    server = FakeErServer({MY_NICKNAME: games})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    games[25] = fixed  # 直した版のアプリで読めるようになったのと同じ状態

    # 版が同じなら、差分は1ページ目で止まるので、3ページ目の試合には届かない
    assert syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME)).new_game_ids == []
    monkeypatch.setattr(models, "PARSER_VERSION", models.PARSER_VERSION + 1)
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert result.new_game_ids == [fixed["gameId"]]
    assert result.pages_read == 3
    assert syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME)).pages_read == 1


def testPageOfOnlyUnreadableRowsDoesNotHideOlderGames(conn):
    # 新しいモード(読めない行)だけを、10試合続けて遊んだ場合
    games = makeGames(1000000, 25)
    server = FakeErServer({MY_NICKNAME: games})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    games[:0] = [
        *(breakRow(row) for row in makeGames(1000030, 10)),
        *makeGames(1000025, 5),
    ]
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert sorted(result.new_game_ids) == list(range(1000025, 1000030))
    assert result.unreadable_count == 10


@pytest.mark.parametrize(("count", "pages"), [(45, 3), (15, 2), (3, 1)])
def testListWithoutAnyReadableRowIsAnError(conn, count, pages):
    games = [breakRow(row) for row in makeGames(1000000, count)]
    server = FakeErServer({MY_NICKNAME: games})
    with pytest.raises(ApiResponseError, match="1行も読めませんでした.*teamNumber"):
        syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    # 全部のページを読む前に止める。終わったことにはしない
    assert server.countRequests("/v1/user/games/uid/") == pages
    assert not readToEnd(conn)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).last_sync_at is None


def testNewStatsKeysAreFilledIntoSavedGames(conn, monkeypatch):
    server = FakeErServer({MY_NICKNAME: makeGamesWithStats(1000000, 25)})
    syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert "unknownFutureKey" not in game_repo.loadMyGameStats(conn, 1000000, account_id=ACCOUNT_ID)

    monkeypatch.setattr(
        own_stats, "OWN_STATS_KEYS", own_stats.OWN_STATS_KEYS | {"unknownFutureKey"}
    )
    monkeypatch.setattr(own_stats, "OWN_STATS_KEYS_VERSION", own_stats.OWN_STATS_KEYS_VERSION + 1)
    result = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert result.pages_read == 3
    assert result.stats_filled == 25
    saved = game_repo.loadMyGameStats(conn, 1000000, account_id=ACCOUNT_ID)
    assert saved["unknownFutureKey"] == 1
    assert saved["playerKill"] == FAKE_OWN_STATS_SAVED["playerKill"]

    again = syncMyGames(makeClient(server), conn, useAccount(conn, MY_NICKNAME))
    assert (again.pages_read, again.stats_filled) == (1, 0)


def testUnknownFieldNamesAreRecordedWithoutValues(conn):
    games = [
        withOwnStats(row, futureText="SecretPlayerName", futureList=[1])
        for row in makeGames(1000000, 15)
    ]
    # キーの形が想定外のもの(キーに名前が入っているなど)は、名前も残さない
    games[0]["ある人の名前"] = 1
    syncMyGames(makeClient(FakeErServer({MY_NICKNAME: games})), conn, useAccount(conn, MY_NICKNAME))

    assert meta_repo.loadUnknownFields(conn) == {
        "unknownFutureKey": "int",
        "futureText": "str",
        "futureList": "list",
    }
    dump = "\n".join(conn.iterdump())
    assert "SecretPlayerName" not in dump
    assert "ある人の名前" not in dump
