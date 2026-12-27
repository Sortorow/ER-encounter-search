"""1試合の比較(全員の成績)の取得と表示。docs/PLAN_REFACTORING.md の S4。

- 「全員の成績を見る」を押したときに、試合詳細を1回だけ取得し、ウィンドウ(comparison_window.py)に
  出す。画面を止めないように、取得は別のスレッドで行い、結果はキューで受け取る。
- 取得した内容は、メモリにだけ持つ(DB にもログにも書かない)。一度開いた試合は、アプリを閉じるまで
  取り直さない。ただし、終わっていない試合は、開くたびに取り直す。データやアカウントを削除したときと、
  保存先を変えたときは、忘れる(clear)。
- 通信の間隔の決まりを守るため、同期と同じバケット(SyncController.rateLimiterFor)を使い、同期の
  ロックを取る。同期中は始められず、取得中は同期を始められない。
"""

import logging
import queue
import sys
import threading
import tkinter as tk
import traceback
from collections.abc import Callable
from dataclasses import dataclass

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import (
    ApiAuthError,
    ApiError,
    ApiNotFoundError,
    ApiRateLimitError,
)
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.config import (
    ApiKeyNotFoundError,
    ConfigError,
    getConfigPath,
    loadConfig,
    resolveApiKey,
)
from er_encounter_search.core.encounter_sync import MyRowNotFoundError
from er_encounter_search.core.game_comparison import GameComparison, fetchComparison
from er_encounter_search.core.own_stats_view import loadNameBook
from er_encounter_search.core.sync_all import EXPECTED_ERRORS, describeSyncError, logStoppedError
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.gui.comparison_window import ComparisonWindow
from er_encounter_search.gui.data_session import DataSession
from er_encounter_search.gui.sync_controller import POLL_INTERVAL_MS, ClientFactory, SetStatus
from er_encounter_search.store import game_repo, name_repo
from er_encounter_search.store.game_repo import GameListItem
from er_encounter_search.store.sync_lock import SyncLock, SyncLockedError, acquireSyncLock

FETCHING_STATUS = "この試合の、全員の成績を取得しています"
FETCHED_STATUS = "全員の成績を取得しました"
FAILED_PREFIX = "全員の成績を取得できませんでした"
# 試合の詳細も、一覧と同じく直近90日分しか返らない(PLAN_REFACTORING.md の S4)
NOT_FOUND_MESSAGE = (
    f"この試合の詳細は、API にありません(API が返すのは、直近{API_HISTORY_DAYS}日の試合だけです)"
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Failed:
    """取得できなかった。message は画面に出す文。"""

    message: str


@dataclass(frozen=True)
class _Request:
    """取得を頼んだ試合。"""

    game: GameListItem
    account_id: int


def describeFetchError(error: Exception) -> str:
    """取得できなかった理由(APIキーの値は入らない)。"""
    if isinstance(error, ApiNotFoundError):
        return NOT_FOUND_MESSAGE
    if isinstance(error, MyRowNotFoundError):
        return "試合の詳細に、自分の行がありません"
    if isinstance(error, ApiError) and not isinstance(error, ApiAuthError | ApiRateLimitError):
        return f"API エラー: {error}"
    return describeSyncError(error)


class ComparisonController:
    """比較の取得を始め、終わったらウィンドウに出す。同時に取得するのは1試合だけ。

    get_rate_limiter は、同期と共有するバケットを返す関数(引数は毎秒の回数)。
    on_busy_changed は、取得を始めたときに True、終わったときに False で呼ぶ。
    """

    def __init__(
        self,
        root: tk.Tk,
        session: DataSession,
        *,
        client_factory: ClientFactory,
        get_rate_limiter: Callable[[float], TokenBucket],
        set_status: SetStatus,
        on_busy_changed: Callable[[bool], None],
    ):
        self._root = root
        self._session = session
        self._client_factory = client_factory
        self._get_rate_limiter = get_rate_limiter
        self._set_status = set_status
        self._on_busy_changed = on_busy_changed
        self._results: queue.Queue[GameComparison | _Failed] = queue.Queue()
        self._request: _Request | None = None
        self._poll_after_id: str | None = None
        # 取得した内容。キーは (アカウント, 試合)。味方と敵は、アカウントから見て決めるため
        self._cache: dict[tuple[int, int], GameComparison] = {}
        self.window: ComparisonWindow | None = None

    @property
    def busy(self) -> bool:
        return self._request is not None

    def open(self, game: GameListItem) -> None:
        """この試合の全員の成績を出す。まだ取得していなければ、取得してから出す。"""
        if self.busy or self._session.conn is None:
            return
        request = _Request(game, self._session.account_id)
        cached = self._cache.get((request.account_id, game.game_id))
        if cached is not None:
            self._show(game, cached)
        else:
            self._start(request)

    def clear(self) -> None:
        """持っている内容を忘れ、ウィンドウを閉じる。"""
        self._cache.clear()
        if self.window is not None:
            self.window.close()

    def stopPolling(self) -> None:
        """結果を待つのをやめる(アプリを閉じるとき)。スレッドは、プロセスと一緒に終わる。"""
        if self._poll_after_id is not None:
            self._root.after_cancel(self._poll_after_id)
            self._poll_after_id = None

    # ---- 取得 ----

    def _start(self, request: _Request) -> None:
        session = self._session
        if session.conn is None or session.db_path is None:
            return
        game_id = request.game.game_id
        my_nickname = game_repo.loadMyNickname(session.conn, game_id, account_id=request.account_id)
        if my_nickname is None:
            self._fail("その試合は見つかりませんでした(削除した後かもしれません)")
            return
        try:
            config = loadConfig(getConfigPath(session.data_dir))
            key = resolveApiKey(config)
            sync_lock = acquireSyncLock(session.db_path)
        except (ConfigError, ApiKeyNotFoundError, SyncLockedError) as error:
            self._fail(describeSyncError(error))
            return
        except OSError as error:
            self._fail(str(error))
            return
        try:
            rate_limiter = self._get_rate_limiter(config.rate_per_sec)
            client = self._client_factory(key.value, rate_limiter)
            # デーモンにする: 画面を閉じたら、応答を待たずに終わるため(DB には書かない)
            thread = threading.Thread(
                target=self._run,
                args=(client, game_id, my_nickname, sync_lock),
                name="er-comparison",
                daemon=True,
            )
            thread.start()
        except BaseException:
            # スレッドが動かなければ、ロックを外す人がいない
            sync_lock.release()
            raise
        self._request = request
        self._set_status(FETCHING_STATUS)
        self._on_busy_changed(True)
        self._poll_after_id = self._root.after(POLL_INTERVAL_MS, self._poll)

    def _run(
        self, client: ErApiClient, game_id: int, my_nickname: str, sync_lock: SyncLock
    ) -> None:
        """取得のスレッド。必ず、結果を1つだけキューに入れる。"""
        result: GameComparison | _Failed = _Failed("取得が予期せず止まりました")
        try:
            with sync_lock:
                result = fetchComparison(client, game_id, my_nickname=my_nickname)
            logger.info("試合 %d の全員の成績を取得しました: %d 人", game_id, len(result.players))
        except MyRowNotFoundError as error:
            logger.warning("全員の成績を取得できませんでした: %s", error)
            result = _Failed(describeFetchError(error))
        except Exception as error:
            logStoppedError(error)
            if not isinstance(error, EXPECTED_ERRORS) and sys.stderr is not None:
                traceback.print_exc()
            result = _Failed(describeFetchError(error))
        finally:
            self._results.put(result)

    def _poll(self) -> None:
        self._poll_after_id = None
        try:
            result = self._results.get_nowait()
        except queue.Empty:
            self._poll_after_id = self._root.after(POLL_INTERVAL_MS, self._poll)
            return
        request = self._request
        self._request = None
        self._on_busy_changed(False)
        if request is None:
            return
        if isinstance(result, _Failed):
            self._fail(result.message)
            return
        if result.is_finished:
            self._cache[(request.account_id, request.game.game_id)] = result
        self._set_status(FETCHED_STATUS)
        self._show(request.game, result)

    def _fail(self, message: str) -> None:
        self._set_status(f"{FAILED_PREFIX}。{message}", error=True)

    # ---- 表示 ----

    def _show(self, game: GameListItem, comparison: GameComparison) -> None:
        conn = self._session.conn
        if conn is None:
            return
        if self.window is None:
            self.window = ComparisonWindow(self._root, on_closed=self._onWindowClosed)
        self.window.show(
            game,
            comparison,
            characters=name_repo.loadCharacterNames(conn),
            names=loadNameBook(conn),
        )
        self.window.focus()

    def _onWindowClosed(self) -> None:
        self.window = None
