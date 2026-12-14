"""同期を同時に1つに限るためのロック。docs/PLAN.md A5-1。

画面を2つ開いたり、CLI と画面で同時に同期したりすると、合わせて毎秒の上限を超えてしまう。
DB の横にロック用のファイルを置き、OS のファイルロックで、同じ DB の同期を同時に1つに限る。
データの削除(core/data_deletion.py)も、このロックを取ってから行う(同期と同時に消さない)。

- ロックは、プロセスが異常終了しても OS が外す(ファイルが残っていても、次の同期は始められる)。
- ロック用のファイルは消さない。消すと、ロック中の別のプロセスとは別のファイルを
  ロックできてしまうため。
- ロックはファイルの記述子ごとに持つので、取ったスレッドと別のスレッドから外してよい
  (画面のスレッドで取り、同期のスレッドで外す)。
"""

import os
import sys
import threading
from pathlib import Path
from types import TracebackType

SYNC_LOCK_SUFFIX = ".sync.lock"
# 同期のときにも削除のときにも出すので、どちらにも合う文にする
SYNC_LOCKED_MESSAGE = (
    "別の画面か CLI で、同期かデータの削除をしています。終わってから、もう一度試してください"
)


class SyncLockedError(Exception):
    """別のプロセス(画面か CLI)が、同じ DB を同期しているか、データを削除している。"""


def getSyncLockPath(db_path: Path) -> Path:
    return db_path.with_name(db_path.name + SYNC_LOCK_SUFFIX)


if sys.platform == "win32":
    import msvcrt

    def _lockFile(fd: int) -> None:
        # 先頭の1バイトをロックする。取れなければ待たずに OSError
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlockFile(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lockFile(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlockFile(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class SyncLock:
    """取得済みの同期のロック。release() で外す(何度呼んでもよい)。with でも使える。"""

    def __init__(self, fd: int, path: Path):
        self._fd: int | None = fd
        self._guard = threading.Lock()
        self.path = path

    @property
    def held(self) -> bool:
        return self._fd is not None

    def release(self) -> None:
        with self._guard:
            fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _unlockFile(fd)
        except OSError:
            # 外せなくても、閉じれば OS が外す
            pass
        finally:
            os.close(fd)

    def __enter__(self) -> SyncLock:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


def acquireSyncLock(db_path: Path) -> SyncLock:
    """同期のロックを取る。別のプロセスが持っていれば、待たずに SyncLockedError。

    ロック用のファイルを作れないとき(フォルダに書き込めないなど)は OSError をそのまま送出する。
    """
    path = getSyncLockPath(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        _lockFile(fd)
    except OSError as error:
        os.close(fd)
        raise SyncLockedError(SYNC_LOCKED_MESSAGE) from error
    return SyncLock(fd, path)
