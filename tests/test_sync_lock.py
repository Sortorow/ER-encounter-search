"""同期のロック(store/sync_lock.py)のテスト。"""

import subprocess
import sys
import threading
import time

import pytest

from er_encounter_search.store.sync_lock import (
    SYNC_LOCKED_MESSAGE,
    SyncLockedError,
    acquireSyncLock,
    getSyncLockPath,
)

# 異常終了したプロセスのロックを OS が外すまでの待ち時間の上限(Windows はすぐとは限らない)
RELEASE_WAIT_SEC = 5.0
# ロックを取って、標準入力が閉じるまで持ち続ける子プロセス
HOLDER_SCRIPT = """
import sys
from pathlib import Path
from er_encounter_search.store.sync_lock import acquireSyncLock
lock = acquireSyncLock(Path(sys.argv[1]))
print("locked", flush=True)
sys.stdin.read()
"""


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "appdata" / "encounters.db"


def acquireWithin(db_path, timeout: float):
    """ロックが外れるのを少し待ってから取る。"""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return acquireSyncLock(db_path)
        except SyncLockedError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def testLockFileIsCreatedNextToDb(db_path):
    # DB のフォルダがまだなくても作る(初回の同期の前)
    with acquireSyncLock(db_path) as lock:
        assert lock.path == getSyncLockPath(db_path)
        assert lock.path.parent == db_path.parent
        assert lock.path.name == "encounters.db.sync.lock"
        assert lock.path.exists()
    # 外した後もファイルは残す(消すと、別のプロセスが別のファイルをロックできてしまう)
    assert lock.path.exists()


def testSecondAcquireFailsUntilReleased(db_path):
    first = acquireSyncLock(db_path)
    with pytest.raises(SyncLockedError) as caught:
        acquireSyncLock(db_path)
    assert str(caught.value) == SYNC_LOCKED_MESSAGE

    first.release()
    assert not first.held
    # 何度外してもよい
    first.release()
    acquireSyncLock(db_path).release()


def testWithStatementReleasesOnError(db_path):
    with pytest.raises(RuntimeError), acquireSyncLock(db_path):
        raise RuntimeError("同期の途中のエラー")
    acquireSyncLock(db_path).release()


def testDifferentDbsDoNotBlockEachOther(tmp_path):
    with acquireSyncLock(tmp_path / "a.db"), acquireSyncLock(tmp_path / "b.db"):
        pass


def testCanBeReleasedFromAnotherThread(db_path):
    # 画面のスレッドで取り、同期のスレッドで外す使い方
    lock = acquireSyncLock(db_path)
    thread = threading.Thread(target=lock.release)
    thread.start()
    thread.join(5)
    assert not lock.held
    acquireSyncLock(db_path).release()


def testLockHeldByAnotherProcessIsReleasedWhenItDies(db_path):
    db_path.parent.mkdir(parents=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER_SCRIPT, str(db_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        # 別のプロセス(別の画面や CLI)が同期している間は、取れない
        with pytest.raises(SyncLockedError):
            acquireSyncLock(db_path)

        # 異常終了(ロックを外す処理が動かない)しても、OS が外す
        holder.kill()
        holder.wait(timeout=10)
        acquireWithin(db_path, RELEASE_WAIT_SEC).release()
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=10)
        holder.stdin.close()
        holder.stdout.close()
