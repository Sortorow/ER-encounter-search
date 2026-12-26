"""自分のアカウントの追加、名前の変更、削除と、複数のアカウントの同期のテスト。

2つ目のアカウントは、フィクスチャの Rank の試合(MyPlayer も出ていた)の参加者の1人にする。
実際の API は呼ばない。
"""

import json
import logging
from datetime import datetime

import pytest

from er_encounter_search.api.client import TransportResponse
from er_encounter_search.config import AppConfig, loadConfig
from er_encounter_search.core import accounts
from er_encounter_search.core.accounts import (
    AccountError,
    addAccount,
    adoptConfigNickname,
    listAccountInfos,
    listNamedAccounts,
    previewRemoval,
    removeAccount,
    renameAccount,
)
from er_encounter_search.core.data_deletion import DeletionRange, deleteData
from er_encounter_search.core.encounter_sync import syncEncounters
from er_encounter_search.core.my_games_sync import (
    MyGamesProgress,
    MyNicknameNotFoundError,
    syncMyGames,
)
from er_encounter_search.core.search_local import searchPlayers
from er_encounter_search.core.sync_all import (
    AccountNotFound,
    AccountSyncStarted,
    NoAccountError,
    syncAll,
)
from er_encounter_search.display import (
    describeAccountRemoval,
    describeAccountRemoved,
    describeStaleAccounts,
)
from er_encounter_search.store import account_repo, db, game_repo, meta_repo, participant_repo
from er_encounter_search.store.game_filter import GameFilter
from er_encounter_search.sync_text import resultStatus
from fakes import (
    FIXTURE_MY_NICKNAME,
    FIXTURE_RANK_GAME_ID,
    L10N_URL_V1,
    FakeDownloadServer,
    loadL10nSample,
    makeClient,
    makeFixtureServer,
    makeSubAccountRows,
)
from game_data import ACCOUNT_ID, addGame, player

SUB_ID = 2
SUB_NICKNAME = "Player01"  # Rank の試合のチーム2。MyPlayer はチーム5
SUB_ONLY_GAME_ID = 5001
NOW = datetime.fromisoformat("2026-12-20T00:00:00+09:00")


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def server():
    """MyPlayer の2試合と、2つ目のアカウントの2試合(1つは MyPlayer と同じ)を返すサーバー。"""
    server = makeFixtureServer(only_detailed=True)
    server.addNickname(SUB_NICKNAME, makeSubAccountRows(SUB_NICKNAME, SUB_ONLY_GAME_ID))
    return server


@pytest.fixture
def two_accounts(conn):
    addAccount(conn, FIXTURE_MY_NICKNAME)
    addAccount(conn, SUB_NICKNAME)
    return conn


def runSyncAll(server, conn, *, full=True, on_event=None, **kwargs):
    events = []

    def record(event):
        events.append(event)
        if on_event is not None:
            on_event(event)

    result = syncAll(
        makeClient(server),
        conn,
        target_modes=[2, 3],
        full=full,
        session_factory=lambda: FakeDownloadServer({L10N_URL_V1: loadL10nSample()}),
        on_event=record,
        **kwargs,
    )
    return result, events


def nicknamesOf(conn) -> list[str | None]:
    return [account.nickname for account in account_repo.listAccounts(conn)]


def countAll(conn) -> tuple[int, int]:
    return tuple(game_repo.countMyGames(conn, account_id=number) for number in (ACCOUNT_ID, SUB_ID))


def seatNickname(conn, account_id: int, game_id: int) -> str | None:
    row = conn.execute(
        """
        SELECT n.nickname FROM account_games a
          LEFT JOIN participant_names n ON n.game_id = a.game_id AND n.seat = a.seat
        WHERE a.account_id = ? AND a.game_id = ?
        """,
        (account_id, game_id),
    ).fetchone()
    return row["nickname"]


def attemptsOf(conn, game_id: int) -> int:
    row = conn.execute("SELECT detail_attempts FROM games WHERE game_id = ?", (game_id,))
    return row.fetchone()["detail_attempts"]


# ---- 追加と名前の変更 ----


def testFirstNameGoesToTheUnnamedAccount(conn):
    assert listAccountInfos(conn) == []
    assert addAccount(conn, " MyPlayer ") == ACCOUNT_ID
    assert addAccount(conn, "MySub") == SUB_ID
    assert nicknamesOf(conn) == ["MyPlayer", "MySub"]


@pytest.mark.parametrize(
    "text, message", [("  ", "入力してください"), (" MySub ", "もう一覧にあります")]
)
def testUnusableNamesAreRefused(conn, text, message):
    addAccount(conn, "MyPlayer")
    addAccount(conn, "MySub")
    with pytest.raises(AccountError, match=message):
        addAccount(conn, text)
    with pytest.raises(AccountError, match=message):
        renameAccount(conn, ACCOUNT_ID, text)
    assert nicknamesOf(conn) == ["MyPlayer", "MySub"]


def testRenameKeepsTheGames(conn):
    addAccount(conn, "MyPlayer")
    addGame(conn, 1)
    renameAccount(conn, ACCOUNT_ID, "MyPlayer")  # 同じ名前のままでもよい
    renameAccount(conn, ACCOUNT_ID, "NewName")
    [info] = listAccountInfos(conn)
    assert (info.account.nickname, info.game_count) == ("NewName", 1)
    # 試合には、当時の名前が残る
    [me] = participant_repo.loadParticipants(conn, 1, account_id=ACCOUNT_ID)
    assert me.nickname == "MyPlayer"


def testUnnamedAccountWithGamesIsListedButNotSynced(conn):
    addGame(conn, 1)
    assert [info.account.nickname for info in listAccountInfos(conn)] == [None]
    assert listNamedAccounts(conn) == []


# ---- 2つのアカウントが同じ試合にいるとき ----


def testBothAccountsSeeTheSharedGameFromTheirOwnSide(server, two_accounts):
    conn = two_accounts
    result, _events = runSyncAll(server, conn)
    assert countAll(conn) == (2, 2)
    # 同じ試合の詳細は、1回だけ取得する
    assert server.requestedGameIds().count(FIXTURE_RANK_GAME_ID) == 1
    assert result.encounters.total == 3

    for account_id, nickname, team in (
        (ACCOUNT_ID, FIXTURE_MY_NICKNAME, 5),
        (SUB_ID, SUB_NICKNAME, 2),
    ):
        people = participant_repo.loadParticipants(
            conn, FIXTURE_RANK_GAME_ID, account_id=account_id
        )
        assert len(people) == 24
        assert [p.nickname for p in people if p.relation == "self"] == [nickname]
        assert {p.team_number for p in people if p.relation == "ally"} == {team}
        assert team not in {p.team_number for p in people if p.relation == "enemy"}
        assert seatNickname(conn, account_id, FIXTURE_RANK_GAME_ID) == nickname


def testSearchCountsTheSharedGameForEachAccount(server, two_accounts):
    conn = two_accounts
    runSyncAll(server, conn)

    def search(name, account_id):
        found = searchPlayers(conn, name, account_id=account_id, exclude_bots=True, limit=10)
        return [(s.nickname, s.ally_count, s.enemy_count) for s in found if s.nickname == name]

    # Player06 はチーム2。MyPlayer からは敵、2つ目のアカウントからは味方
    assert search("Player06", ACCOUNT_ID) == [("Player06", 0, 1)]
    assert search("Player06", SUB_ID) == [("Player06", 1, 0)]
    assert search("Player06", None) == [("Player06", 1, 1)]
    details = participant_repo.listEncounters(conn, "Player06", account_id=None, exclude_bots=True)
    assert [(d.account_id, d.relation) for d in details] == [(1, "enemy"), (2, "ally")]
    # もう一方の自分のアカウントは、会った人として出る
    assert search(SUB_NICKNAME, ACCOUNT_ID) == [(SUB_NICKNAME, 0, 1)]
    assert search(SUB_NICKNAME, SUB_ID) == []


def testSharedGamesAreCountedOnceWhenDeletingData(server, two_accounts):
    conn = two_accounts
    runSyncAll(server, conn)
    summary = deleteData(conn, DeletionRange(None), NOW)
    assert summary.game_count == 3
    assert countAll(conn) == (0, 0)
    # どのアカウントでも、「最新の情報を取得」では取り直さない
    result, _events = runSyncAll(server, conn, full=False)
    assert [len(games.new_game_ids) for _name, games in result.my_games] == [0, 0]
    assert all(account.deleted_before for account in account_repo.listAccounts(conn))


# ---- 取得済みの試合に、あとからアカウントを足す ----


def testAddedAccountFindsItselfInSavedGames(server, conn):
    addAccount(conn, FIXTURE_MY_NICKNAME)
    runSyncAll(server, conn)
    server.requests.clear()
    addAccount(conn, SUB_NICKNAME)
    runSyncAll(server, conn)
    # 参加者は取得済みなので、取り直さない
    assert FIXTURE_RANK_GAME_ID not in server.requestedGameIds()
    assert seatNickname(conn, SUB_ID, FIXTURE_RANK_GAME_ID) == SUB_NICKNAME
    assert seatNickname(conn, ACCOUNT_ID, FIXTURE_RANK_GAME_ID) == FIXTURE_MY_NICKNAME


@pytest.fixture
def without_sub_row(server, conn):
    """2つ目のアカウントの行を読めないまま取得した試合に、そのアカウントを足した DB。"""
    rows = server.game_details[FIXTURE_RANK_GAME_ID]
    server.game_details[FIXTURE_RANK_GAME_ID] = [
        {**row, "nickname": ""} if row["nickname"] == SUB_NICKNAME else row for row in rows
    ]
    addAccount(conn, FIXTURE_MY_NICKNAME)
    runSyncAll(server, conn)
    addAccount(conn, SUB_NICKNAME)
    syncMyGames(makeClient(server), conn, account_repo.loadAccount(conn, SUB_ID))
    assert attemptsOf(conn, FIXTURE_RANK_GAME_ID) == game_repo.DETAIL_ATTEMPTS_SEAT_MISSING
    server.requests.clear()
    return rows


def syncDetails(server, conn):
    return syncEncounters(makeClient(server), conn, target_modes=[3], now=lambda: NOW)


def testMissingRowIsFetchedAgain(server, conn, without_sub_row):
    server.game_details[FIXTURE_RANK_GAME_ID] = without_sub_row
    syncDetails(server, conn)
    assert server.requestedGameIds().count(FIXTURE_RANK_GAME_ID) == 1
    assert seatNickname(conn, SUB_ID, FIXTURE_RANK_GAME_ID) == SUB_NICKNAME
    assert seatNickname(conn, ACCOUNT_ID, FIXTURE_RANK_GAME_ID) == FIXTURE_MY_NICKNAME


@pytest.mark.parametrize("fails", [False, True])
def testMissingRowIsFetchedAgainOnlyOnce(server, conn, without_sub_row, fails):
    if fails:
        del server.game_details[FIXTURE_RANK_GAME_ID]
    for _ in range(2):
        syncDetails(server, conn)
    assert server.requestedGameIds().count(FIXTURE_RANK_GAME_ID) == 1
    assert attemptsOf(conn, FIXTURE_RANK_GAME_ID) == game_repo.DETAIL_ATTEMPTS_PARTIAL
    # 前に保存した参加者は残り、2つ目のアカウントからも試合を開ける
    people = participant_repo.loadParticipants(conn, FIXTURE_RANK_GAME_ID, account_id=SUB_ID)
    assert people[0].nickname == SUB_NICKNAME
    assert len(people) == 24


# ---- 同期 ----


def testSyncGoesThroughAllAccounts(server, two_accounts):
    result, events = runSyncAll(server, two_accounts)
    assert [event for event in events if isinstance(event, AccountSyncStarted)] == [
        AccountSyncStarted(1, 2, ACCOUNT_ID, FIXTURE_MY_NICKNAME),
        AccountSyncStarted(2, 2, SUB_ID, SUB_NICKNAME),
    ]
    assert all(account.last_sync_at for account in account_repo.listAccounts(two_accounts))
    text = resultStatus(result, True)
    assert "自分の試合: 新規 4 件(MyPlayer 2 件、Player01 2 件)" in text


@pytest.mark.parametrize("gone_id", [ACCOUNT_ID, SUB_ID])
def testMissingAccountDoesNotStopTheOthers(server, two_accounts, gone_id, caplog):
    conn = two_accounts
    renameAccount(conn, gone_id, "GonePlayer")
    with caplog.at_level(logging.INFO):
        result, events = runSyncAll(server, conn)
    assert result.missing == ("GonePlayer",)
    assert [event for event in events if isinstance(event, AccountNotFound)] == [
        AccountNotFound("GonePlayer")
    ]
    assert sorted(countAll(conn)) == [0, 2]
    # 見つかったアカウントの試合詳細も取得する
    assert result.encounters.completed > 0
    text = resultStatus(result, True)
    assert "「GonePlayer」は見つかりませんでした" in text
    assert "「設定」の「アカウント」" in text
    # 名前はログに書かない
    assert "見つかりません" in caplog.text
    assert not any(name in caplog.text for name in ("GonePlayer", "MyPlayer", SUB_NICKNAME))


def testAllAccountsMissingIsAnError(server, two_accounts):
    renameAccount(two_accounts, ACCOUNT_ID, "Gone1")
    renameAccount(two_accounts, SUB_ID, "Gone2")
    with pytest.raises(MyNicknameNotFoundError):
        runSyncAll(server, two_accounts)
    assert server.countRequests("/v1/games/") == 0


def testCancelDuringTheFirstAccountSkipsTheRest(server, two_accounts):
    cancelled = []

    def onEvent(event):
        if isinstance(event, MyGamesProgress):
            cancelled.append(True)

    result, events = runSyncAll(
        server, two_accounts, on_event=onEvent, should_cancel=lambda: bool(cancelled)
    )
    assert result.cancelled is True
    assert len(result.my_games) == 1
    assert sum(isinstance(event, AccountSyncStarted) for event in events) == 1
    assert countAll(two_accounts) == (2, 0)


def testApiErrorAtTheSecondAccountKeepsTheFirst(server, two_accounts):
    def failSecondSearch(event):
        if isinstance(event, AccountSyncStarted) and event.index == 2:
            server.overrides[len(server.requests) + 1] = TransportResponse(403, "")

    with pytest.raises(Exception, match="403"):
        runSyncAll(server, two_accounts, on_event=failSecondSearch)
    assert countAll(two_accounts) == (2, 0)


def testSyncWithoutAccountsMakesNoRequests(server, conn):
    with pytest.raises(NoAccountError):
        runSyncAll(server, conn)
    assert server.requests == []


# ---- 削除 ----


def testRemovalKeepsTheSharedGameOfTheOtherAccount(server, two_accounts):
    conn = two_accounts
    runSyncAll(server, conn)
    before = participant_repo.loadParticipants(conn, FIXTURE_RANK_GAME_ID, account_id=ACCOUNT_ID)
    preview = previewRemoval(conn, SUB_ID, NOW)
    assert (preview.nickname, preview.game_count, preview.shared_count) == (SUB_NICKNAME, 2, 1)
    assert countAll(conn) == (2, 2)

    account_repo.saveSelectedAccountId(conn, SUB_ID)
    assert removeAccount(conn, SUB_ID, NOW) == preview
    assert nicknamesOf(conn) == [FIXTURE_MY_NICKNAME]
    assert countAll(conn) == (2, 0)
    assert account_repo.loadSelectedAccountId(conn) == ACCOUNT_ID
    saved = {row["game_id"] for row in conn.execute("SELECT game_id FROM games")}
    assert len(saved) == 2 and SUB_ONLY_GAME_ID not in saved
    after = participant_repo.loadParticipants(conn, FIXTURE_RANK_GAME_ID, account_id=ACCOUNT_ID)
    assert after == before
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def testRemovingTheLastAccountStartsOver(conn):
    addAccount(conn, "MyPlayer")
    addGame(conn, 1, participants=[player("Someone", "enemy", 1, 2)])
    removeAccount(conn, ACCOUNT_ID, NOW)
    assert listAccountInfos(conn) == []
    assert participant_repo.countEncounters(conn) == 0
    # また足せる
    account_id = addAccount(conn, "MyPlayer")
    assert account_repo.loadSelectedAccountId(conn) == account_id
    assert len(listAccountInfos(conn)) == 1


def testRemovedNamesAndTheBackupAreGoneFromTheFolder(tmp_path):
    path = tmp_path / "encounters.db"
    conn = db.openDb(path)
    addAccount(conn, "MyPlayer")
    addAccount(conn, "RemovedAccountName")
    addGame(conn, 1, participants=[player("MetPlayerName", "enemy", 1, 2)])
    with db.transaction(conn):
        conn.execute("UPDATE account_games SET account_id = 2, nickname = 'RemovedAccountName'")
    db.getBackupPath(path).write_bytes(b"old data")
    assert previewRemoval(conn, SUB_ID, NOW).has_backup is True
    removeAccount(conn, SUB_ID, NOW)
    assert not db.getBackupPath(path).exists()
    data = b"".join(file.read_bytes() for file in tmp_path.iterdir())
    conn.close()
    assert b"MyPlayer" in data
    assert b"RemovedAccountName" not in data and b"MetPlayerName" not in data


def testRemovalTexts(conn):
    addAccount(conn, "MyPlayer")
    assert describeAccountRemoval(previewRemoval(conn, ACCOUNT_ID, NOW)) == (
        "「MyPlayer」を一覧から削除します。保存した試合はありません。"
    )
    addGame(conn, 1)
    addGame(conn, 2, "2026-01-10T21:00:00+09:00")
    text = describeAccountRemoval(previewRemoval(conn, ACCOUNT_ID, NOW))
    assert "「MyPlayer」と、その試合 2 件を削除します" in text
    assert "1 件は90日より前の試合" in text
    assert "ほかのアカウント" not in text and "控え" not in text
    removed = removeAccount(conn, ACCOUNT_ID, NOW)
    assert describeAccountRemoved(removed) == "「MyPlayer」と、その試合 2 件を削除しました"


# ---- 80日の警告 ----


def testStaleWarningNamesTheAccounts(conn):
    def setLastSync(account_id, value):
        account_repo.setAccountValue(conn, "last_sync_at", value, account_id=account_id)
        return describeStaleAccounts(account_repo.listAccounts(conn), NOW)

    addAccount(conn, "MyPlayer")
    alone = setLastSync(ACCOUNT_ID, "2026-09-20T00:00:00+09:00")
    assert alone is not None and "MyPlayer" not in alone
    addAccount(conn, "MySub")
    # 2つ以上なら、どのアカウントのことかを書く。まだ同期していないアカウントは含めない
    assert setLastSync(ACCOUNT_ID, "2026-09-20T00:00:00+09:00") == f"MyPlayer: {alone}"
    # 日数の文は、いちばん古いものに合わせる
    assert setLastSync(SUB_ID, "2026-09-25T00:00:00+09:00") == f"MyPlayer、MySub: {alone}"
    setLastSync(ACCOUNT_ID, "2026-12-19T00:00:00+09:00")
    assert setLastSync(SUB_ID, "2026-12-19T00:00:00+09:00") is None


# ---- 選んだアカウント ----


def testSelectedAccountFallsBackToTheFirst(two_accounts):
    conn = two_accounts
    assert account_repo.loadSelectedAccountId(conn) == ACCOUNT_ID
    account_repo.saveSelectedAccountId(conn, SUB_ID)
    assert account_repo.loadSelectedAccountId(conn) == SUB_ID
    account_repo.saveSelectedAccountId(conn, 99)
    assert account_repo.loadSelectedAccountId(conn) == ACCOUNT_ID


# ---- 前の版の設定ファイルの名前 ----


def writeOldConfig(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"my_nickname": "OldName", "rate_per_sec": 0.5}', encoding="utf-8")
    return path


def testConfigNicknameMovesToTheAccountOnce(conn, tmp_path):
    path = writeOldConfig(tmp_path)
    # 前の版の DB には、最後に同期したときの名前がある。設定ファイルのほうが新しい
    account_repo.setAccountValue(conn, "nickname", "OlderName", account_id=ACCOUNT_ID)
    config = loadConfig(path)
    adoptConfigNickname(conn, config, path)
    assert nicknamesOf(conn) == ["OldName"]
    assert config.legacy_nickname is None
    assert json.loads(path.read_text(encoding="utf-8")) == {"rate_per_sec": 0.5}

    # 名前を変えた後に、前の版の設定ファイルを置いても、名前は戻らない
    renameAccount(conn, ACCOUNT_ID, "NewName")
    writeOldConfig(tmp_path)
    adoptConfigNickname(conn, loadConfig(path), path)
    assert nicknamesOf(conn) == ["NewName"]
    assert "my_nickname" not in path.read_text(encoding="utf-8")


def testConfigNicknameMovesEvenIfTheFileCannotBeWritten(conn, tmp_path, monkeypatch, caplog):
    path = writeOldConfig(tmp_path)

    def refuse(_path):
        raise PermissionError(f"OldName {tmp_path}")

    monkeypatch.setattr(accounts, "dropLegacyNickname", refuse)
    with caplog.at_level(logging.INFO):
        adoptConfigNickname(conn, loadConfig(path), path)
    assert nicknamesOf(conn) == ["OldName"]
    assert "消せませんでした" in caplog.text
    assert "OldName" not in caplog.text and str(tmp_path) not in caplog.text


def testNothingIsMovedWithoutAConfigNickname(conn, tmp_path):
    adoptConfigNickname(conn, AppConfig(), tmp_path / "config.json")
    assert nicknamesOf(conn) == [None]
    assert meta_repo.getMeta(conn, meta_repo.META_CONFIG_NICKNAME_MOVED) is None
    assert list(tmp_path.iterdir()) == []


def testGameFilterLimitsToOneAccount(server, two_accounts):
    runSyncAll(server, two_accounts)

    def count(account_id):
        game_filter = GameFilter(account_id=account_id)
        return game_repo.summarizeGames(
            two_accounts, game_filter, older_than=NOW.isoformat()
        ).game_count

    assert [count(ACCOUNT_ID), count(SUB_ID), count(None)] == [2, 2, 3]
