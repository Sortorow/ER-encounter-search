"""GUI の同期スレッド。docs/PLAN.md 3章・4.4節。

Tk には依存しない(テストでは、画面なしで偽のサーバーにつないで動かす)。

- 同期は別のスレッドで行い、進捗はキュー(queue.Queue)で画面に渡す。画面は after() で読みに行く。
- DB の接続は、このスレッドの中で開いて閉じる(接続をスレッドをまたいで共有しない)。
- キャンセルは threading.Event で伝える。同期の区切り(ページや試合の合間)で止まる。
- 最後に、必ず SyncFinished か SyncFailed のどちらかを1つだけキューに入れる。
- 同期のロック(store/sync_lock.py)は、同期の処理が終わったときに、このスレッドで外す。
  画面を待たずに閉じても、API を呼び終わるまでは、別のプロセスが同期を始められない。
"""

import queue
import sys
import threading
import traceback
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiError
from er_encounter_search.config import ApiKeyNotFoundError, ConfigError
from er_encounter_search.core.character_names import DownloadSession
from er_encounter_search.core.my_games_sync import MyNicknameNotFoundError
from er_encounter_search.core.sync_all import (
    SyncAllResult,
    SyncEvent,
    describeSyncError,
    syncAll,
)
from er_encounter_search.store.db import openDb
from er_encounter_search.store.sync_lock import SyncLock, SyncLockedError, acquireSyncLock

# 想定しているエラー。これ以外は、原因を調べられるように端末にトレースバックを出す
EXPECTED_ERRORS = (
    ApiError,
    MyNicknameNotFoundError,
    ConfigError,
    ApiKeyNotFoundError,
    SyncLockedError,
)


@dataclass(frozen=True)
class SyncFinished:
    """同期が終わった(キャンセルで止まった場合を含む)。"""

    result: SyncAllResult


@dataclass(frozen=True)
class SyncFailed:
    """同期がエラーで止まった。message は画面に出す文(APIキーの値は入らない)。"""

    message: str


type WorkerMessage = SyncEvent | SyncFinished | SyncFailed
# 同期の本体。(キャンセルされたか, 進捗の通知先) を受け取り、結果を返す
type SyncJob = Callable[[Callable[[], bool], Callable[[SyncEvent], None]], SyncAllResult]


def makeSyncJob(
    *,
    db_path: Path,
    client_factory: Callable[[], ErApiClient],
    my_nickname: str,
    target_modes: Iterable[int],
    full: bool,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]],
    held_lock: SyncLock | None = None,
) -> SyncJob:
    """同期のスレッドで動かす処理を作る。DB の接続は、そのスレッドの中で開いて閉じる。

    full は syncAll と同じ(True なら同期、False なら最新の情報を取得)。

    held_lock は、画面のスレッドで先に取った同期のロック(取れなかったことを、すぐ画面に
    出すため)。None なら、このスレッドで取る。どちらの場合も、処理の終わりに外す。
    """
    modes = list(target_modes)

    def job(
        should_cancel: Callable[[], bool], on_event: Callable[[SyncEvent], None]
    ) -> SyncAllResult:
        with held_lock if held_lock is not None else acquireSyncLock(db_path):
            conn = openDb(db_path)
            try:
                return syncAll(
                    client_factory(),
                    conn,
                    my_nickname=my_nickname,
                    target_modes=modes,
                    full=full,
                    session_factory=session_factory,
                    should_cancel=should_cancel,
                    on_event=on_event,
                )
            finally:
                conn.close()

    return job


class SyncWorker:
    """同期を1回だけ行うスレッド。画面は messages を読んで進捗を表示する。"""

    def __init__(self, job: SyncJob):
        self.messages: queue.Queue[WorkerMessage] = queue.Queue()
        self._job = job
        self._cancel_event = threading.Event()
        # デーモンにする: 画面が異常終了したとき、見えないまま API を呼び続けないため。
        # ふだんの終了では、画面がこのスレッドの終わりを待つ(DB は1トランザクション単位で安全)
        self._thread = threading.Thread(target=self._run, name="er-sync", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self._cancel_event.set()

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_event.is_set()

    def isAlive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def drainMessages(self) -> list[WorkerMessage]:
        """今キューにあるメッセージを、すべて取り出す(待たない)。"""
        items: list[WorkerMessage] = []
        while True:
            try:
                items.append(self.messages.get_nowait())
            except queue.Empty:
                return items

    def _run(self) -> None:
        final: SyncFinished | SyncFailed | None = None
        try:
            final = SyncFinished(self._job(self._cancel_event.is_set, self.messages.put))
        except Exception as error:
            if not isinstance(error, EXPECTED_ERRORS) and sys.stderr is not None:
                # pythonw で起動したときは sys.stderr が None なので出さない
                traceback.print_exc()
            final = SyncFailed(describeSyncError(error))
        finally:
            # Exception 以外で止まったときも、画面が待ち続けないように終わりを知らせる
            self.messages.put(
                final if final is not None else SyncFailed("同期が予期せず止まりました")
            )
