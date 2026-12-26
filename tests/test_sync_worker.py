"""GUI の同期スレッド(gui/sync_worker.py)のテスト。画面は使わず、実際の API も呼ばない。"""

import threading

import pytest

from er_encounter_search.api.client import TransportResponse
from er_encounter_search.core.encounter_sync import EncounterProgress, EncounterSyncResult
from er_encounter_search.core.sync_all import GameNamesOutcome, SyncStepStarted
from er_encounter_search.gui.sync_worker import (
    SyncFailed,
    SyncFinished,
    SyncWorker,
    makeSyncJob,
)
from er_encounter_search.store import db, participant_repo
from er_encounter_search.store.sync_lock import (
    SYNC_LOCKED_MESSAGE,
    SyncLockedError,
    acquireSyncLock,
)
from fakes import (
    FIXTURE_MY_NICKNAME,
    L10N_URL_V1,
    TEST_API_KEY,
    FakeDownloadServer,
    HookedTransport,
    loadL10nSample,
    makeClient,
    makeFixtureServer,
)
from game_data import useAccount

JOIN_TIMEOUT_SEC = 10


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "encounters.db"


def makeJob(db_path, transport, thread_ids=None, held_lock=None):
    conn = db.openDb(db_path, lock_held=True)
    useAccount(conn, FIXTURE_MY_NICKNAME)
    conn.close()
    downloads = FakeDownloadServer({L10N_URL_V1: loadL10nSample()})

    def clientFactory():
        if thread_ids is not None:
            thread_ids.append(threading.get_ident())
        return makeClient(transport)

    return makeSyncJob(
        db_path=db_path,
        client_factory=clientFactory,
        target_modes=[2, 3],
        full=True,
        session_factory=lambda: downloads,
        held_lock=held_lock,
    )


def runToEnd(worker: SyncWorker) -> list:
    worker.start()
    worker.join(JOIN_TIMEOUT_SEC)
    assert not worker.isAlive()
    return worker.drainMessages()


def testRunsSyncInAnotherThreadAndEndsWithFinished(db_path):
    server = makeFixtureServer()
    thread_ids = []
    messages = runToEnd(SyncWorker(makeJob(db_path, server, thread_ids)))

    # 同期は画面のスレッドではなく、別のスレッドで動く
    assert thread_ids and thread_ids[0] != threading.get_ident()
    # 進捗が順に届き、最後に1つだけ SyncFinished が届く
    assert isinstance(messages[0], SyncStepStarted)
    assert isinstance(messages[1], GameNamesOutcome)
    assert sum(isinstance(message, EncounterProgress) for message in messages) == 19
    assert isinstance(messages[-2], EncounterSyncResult)
    assert isinstance(messages[-1], SyncFinished)
    assert sum(isinstance(message, SyncFinished | SyncFailed) for message in messages) == 1
    result = messages[-1].result
    assert result.cancelled is False
    assert result.encounters.completed == 2
    assert TEST_API_KEY not in repr(messages)

    # スレッドの中で開いた接続に書いた内容が、別の接続から読める
    conn = db.openDb(db_path)
    try:
        assert participant_repo.countEncounters(conn) == 43
    finally:
        conn.close()


def testClosesItsConnectionWhenDone(db_path):
    runToEnd(SyncWorker(makeJob(db_path, makeFixtureServer(only_detailed=True))))
    # Windows では、開いたままの DB は消せない。消せるならスレッドの接続は閉じている
    db_path.unlink()
    for suffix in ("-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)


def testCancelStopsAtNextGame(db_path):
    server = makeFixtureServer()
    worker: SyncWorker | None = None

    def cancelAtFirstGame(url: str) -> None:
        # 最初の試合詳細を取りに行くところで、キャンセルボタンが押されたことにする
        if "/v1/games/" in url:
            worker.cancel()

    worker = SyncWorker(makeJob(db_path, HookedTransport(server, cancelAtFirstGame)))
    messages = runToEnd(worker)

    assert worker.cancel_requested
    final = messages[-1]
    assert isinstance(final, SyncFinished)
    assert final.result.cancelled is True
    # 取得中だった1試合は処理を終えてから止まる(その試合は保存される)
    assert len(server.requestedGameIds()) == 1


def testApiErrorIsReportedAsFailed(db_path, capsys):
    server = makeFixtureServer()
    server.overrides[1] = TransportResponse(403, "")
    messages = runToEnd(SyncWorker(makeJob(db_path, server)))

    # 手順1を始めたところで止まり、最後に SyncFailed が届く
    assert [type(message) for message in messages] == [SyncStepStarted, SyncFailed]
    assert messages[-1].message.startswith("認証エラー: 403")
    # 想定しているエラーなので、トレースバックは出さない
    assert "Traceback" not in capsys.readouterr().err


def testUnexpectedErrorIsReportedWithTraceback(capsys):
    def brokenJob(should_cancel, on_event):
        raise RuntimeError("boom")

    messages = runToEnd(SyncWorker(brokenJob))
    assert messages == [SyncFailed("予期しないエラー(RuntimeError): boom")]
    # 原因を調べられるように、端末にはトレースバックを出す
    assert "Traceback" in capsys.readouterr().err


# わざとスレッドの中で SystemExit を起こすので、pytest の「スレッドの例外」の警告は出てよい
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def testAlwaysSendsFinalMessage():
    # Exception 以外で止まっても、画面が待ち続けないように終わりを知らせる
    def exitingJob(should_cancel, on_event):
        raise SystemExit

    messages = runToEnd(SyncWorker(exitingJob))
    assert messages == [SyncFailed("同期が予期せず止まりました")]


def testDrainMessagesDoesNotWait():
    worker = SyncWorker(lambda should_cancel, on_event: None)
    assert worker.drainMessages() == []


def testJobDoesNotSyncWhileAnotherSyncHoldsTheLock(db_path, capsys):
    server = makeFixtureServer()
    with acquireSyncLock(db_path):
        messages = runToEnd(SyncWorker(makeJob(db_path, server)))
    assert messages == [SyncFailed(SYNC_LOCKED_MESSAGE)]
    assert server.requests == []
    # 想定しているエラーなので、トレースバックは出さない
    assert "Traceback" not in capsys.readouterr().err


def testLockIsHeldDuringSyncAndReleasedAfterwards(db_path):
    server = makeFixtureServer(only_detailed=True)
    blocked: list[bool] = []

    def tryToStartAnotherSync(url: str) -> None:
        # 同期の最中に、別の画面や CLI が同期を始めようとしたことにする
        try:
            acquireSyncLock(db_path).release()
            blocked.append(False)
        except SyncLockedError:
            blocked.append(True)

    held_lock = acquireSyncLock(db_path)
    job = makeJob(db_path, HookedTransport(server, tryToStartAnotherSync), held_lock=held_lock)
    messages = runToEnd(SyncWorker(job))

    assert isinstance(messages[-1], SyncFinished)
    assert blocked and all(blocked)
    # 画面のスレッドで取ったロックを、同期のスレッドが終わりに外している
    assert not held_lock.held
    acquireSyncLock(db_path).release()


def testLockIsReleasedWhenSyncFails(db_path):
    server = makeFixtureServer()
    server.overrides[1] = TransportResponse(403, "")
    held_lock = acquireSyncLock(db_path)
    messages = runToEnd(SyncWorker(makeJob(db_path, server, held_lock=held_lock)))
    assert isinstance(messages[-1], SyncFailed)
    assert not held_lock.held
    acquireSyncLock(db_path).release()
