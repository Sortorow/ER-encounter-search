"""同期の進行。docs/PLAN.md 3章・4.4節。

「同期」と「最新の情報を取得」の、始めるところから終わるところまでを受け持つ。

- 同期は別のスレッド(sync_worker.py)で行う。進捗は after() でキューを読み、下段に出す。
- 同期のロックは、始める前に画面のスレッドで取り、同期のスレッドに渡す。
- ボタンを押せるようにするか、終わった後に何を読み直すかは、画面(app.py)が決める。
"""

import sys
import tkinter as tk
from collections.abc import Callable
from contextlib import AbstractContextManager
from tkinter import ttk
from typing import Protocol

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.config import (
    ApiKeyNotFoundError,
    ConfigError,
    getConfigPath,
    loadConfig,
    resolveApiKey,
)
from er_encounter_search.core.encounter_sync import EncounterProgress
from er_encounter_search.core.game_names import NAMES_UPDATED, DownloadSession
from er_encounter_search.core.my_games_sync import MyGamesProgress
from er_encounter_search.core.sync_all import (
    STEP_COUNT,
    STEP_ENCOUNTERS,
    STEP_GAME_NAMES,
    STEP_MY_GAMES,
    GameNamesOutcome,
    SyncAllResult,
    SyncStepStarted,
    describeSyncError,
    describeUnreadable,
)
from er_encounter_search.display import formatDuration
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.gui.data_session import DataSession
from er_encounter_search.gui.sync_worker import (
    SyncFailed,
    SyncFinished,
    SyncWorker,
    WorkerMessage,
    makeSyncJob,
)
from er_encounter_search.store.sync_lock import SyncLockedError, acquireSyncLock

POLL_INTERVAL_MS = 100
PROGRESS_ANIMATION_MS = 15

STEP_LABELS = {
    STEP_GAME_NAMES: "名前(キャラクター、アイテムなど)を確認しています",
    STEP_ENCOUNTERS: "試合詳細を取得しています",
}
# 手順2は、押したボタンで読み方が違う({全体か: 文})
MY_GAMES_STEP_LABELS = {
    True: f"自分の試合一覧を、直近{API_HISTORY_DAYS}日分すべて読み直しています",
    False: "自分の試合一覧の、新しい分を取得しています",
}
# 状態の欄で使う、押したボタンの操作の名前とボタンの名前({全体か: (操作, ボタン)})
SYNC_ACTIONS = {
    True: ("同期", "同期"),
    False: ("最新の情報の取得", "最新の情報を取得"),
}

# CLI の文面(sync_all.NICKNAME_MISSING_MESSAGE)はコマンドを案内するので、画面では「設定」を案内する
NICKNAME_MISSING_MESSAGE = "「自分のニックネーム」が未設定です。「設定」で設定してください"

type ClientFactory = Callable[[str, TokenBucket], ErApiClient]
type SessionFactory = Callable[[], AbstractContextManager[DownloadSession]]


def defaultClientFactory(api_key: str, rate_limiter: TokenBucket) -> ErApiClient:
    return ErApiClient(api_key, rate_limiter)


class SetStatus(Protocol):
    """状態の欄に文を出す関数。error なら赤字にする。"""

    def __call__(self, text: str, *, error: bool = False) -> None: ...


class SyncController:
    """同期を始め、進捗を出し、終わりを知らせる。同時に動かす同期は1つだけ。

    progress と cancel_button は、画面の下段の部品。
    on_names_ready は、名前の確認が終わったとき(同期の途中)に呼ぶ。
    on_finished は、同期が終わったとき(キャンセルとエラーを含む)に、(結果の文, エラーか) で呼ぶ。
    """

    def __init__(
        self,
        root: tk.Tk,
        session: DataSession,
        *,
        progress: ttk.Progressbar,
        cancel_button: ttk.Button,
        set_status: SetStatus,
        on_names_ready: Callable[[], None],
        on_finished: Callable[[str, bool], None],
        client_factory: ClientFactory,
        session_factory: SessionFactory,
    ):
        self._root = root
        self._session = session
        self._progress = progress
        self._cancel_button = cancel_button
        self._set_status = set_status
        self._on_names_ready = on_names_ready
        self._on_finished = on_finished
        self._client_factory = client_factory
        self._session_factory = session_factory
        self._worker: SyncWorker | None = None
        self._rate_limiter: TokenBucket | None = None
        self._rate_per_sec = 1.0
        self._full = True
        self._notes: list[str] = []
        self._poll_after_id: str | None = None

    @property
    def worker(self) -> SyncWorker | None:
        """動いている同期のスレッド。同期していなければ None。"""
        return self._worker

    @property
    def syncing(self) -> bool:
        return self._worker is not None

    # ---- 始める、止める ----

    def start(self, *, full: bool) -> bool:
        """同期を始める。始められなければ、理由を状態の欄に出して False を返す。

        full は core/sync_all.py の syncAll と同じ(True なら「同期」、False なら
        「最新の情報を取得」)。
        """
        session = self._session
        if self.syncing or session.conn is None or session.db_path is None:
            return False
        try:
            config = loadConfig(getConfigPath(session.data_dir))
            if not config.my_nickname:
                self._set_status(NICKNAME_MISSING_MESSAGE, error=True)
                return False
            key = resolveApiKey(config)
        except (ConfigError, ApiKeyNotFoundError) as error:
            self._set_status(describeSyncError(error), error=True)
            return False
        # 別の画面や CLI と同時に同期しない。取れなければ、すぐに知らせる。
        # ロックは同期のスレッドに渡し、同期の処理が終わったときに、そのスレッドで外す
        try:
            sync_lock = acquireSyncLock(session.db_path)
        except SyncLockedError as error:
            self._set_status(describeSyncError(error), error=True)
            return False
        except OSError as error:
            self._set_status(f"同期を始められませんでした: {error}", error=True)
            return False

        session.config = config
        rate_limiter = self._rateLimiterFor(config.rate_per_sec)
        client_factory = self._client_factory
        api_key = key.value
        job = makeSyncJob(
            db_path=session.db_path,
            client_factory=lambda: client_factory(api_key, rate_limiter),
            my_nickname=config.my_nickname,
            target_modes=config.target_modes,
            full=full,
            session_factory=self._session_factory,
            held_lock=sync_lock,
        )
        self._full = full
        self._rate_per_sec = config.rate_per_sec
        self._notes = list(config.problems)
        worker = SyncWorker(job)
        try:
            worker.start()
        except BaseException:
            # スレッドが動かなければ、ロックを外す人がいない
            sync_lock.release()
            raise
        self._worker = worker
        self._cancel_button.configure(state="normal")
        self._startIndeterminate()
        self._set_status("同期を始めます" if full else "最新の情報を取得します")
        self._poll_after_id = self._root.after(POLL_INTERVAL_MS, self._poll)
        return True

    def cancel(self) -> None:
        if self._worker is None:
            return
        self._worker.cancel()
        self._cancel_button.configure(state="disabled")
        self._set_status(
            "キャンセルしています。区切りのよいところで止まります"
            "(通信の応答を待っているときは、少しかかります)"
        )

    def cancelForClose(self) -> None:
        """ウィンドウを閉じるために止める。止まったら on_finished を呼ぶ。"""
        if self._worker is None:
            return
        self._worker.cancel()
        self._cancel_button.configure(state="disabled")
        action, _button = SYNC_ACTIONS[self._full]
        self._set_status(
            f"{action}を止めています。止まったらウィンドウを閉じます"
            "(もう一度閉じると、待たずに閉じます)"
        )

    def stopPolling(self) -> None:
        """進捗を読むのをやめる(ウィンドウを閉じるとき)。"""
        if self._poll_after_id is not None:
            self._root.after_cancel(self._poll_after_id)
            self._poll_after_id = None

    def _rateLimiterFor(self, rate_per_sec: float) -> TokenBucket:
        """同期をまたいで同じバケットを使う。続けて同期しても、毎秒の上限を超えないように。"""
        if self._rate_limiter is None:
            self._rate_limiter = TokenBucket(rate_per_sec=rate_per_sec)
        elif self._rate_limiter.rate_per_sec != rate_per_sec:
            # 速さの設定が変わったら作り直す。直前の通信と続かないように、空の状態から始める
            self._rate_limiter = TokenBucket(rate_per_sec=rate_per_sec, initial_tokens=0.0)
        return self._rate_limiter

    # ---- 進捗 ----

    def _poll(self) -> None:
        """同期のスレッドからのメッセージを読んで表示する。同期が終わるまで繰り返す。

        表示の途中で例外が起きても、知らせたうえで読み続ける。ここでやめると、同期が終わっても
        画面が「同期中」のまま戻らないため。
        """
        self._poll_after_id = None
        if self._worker is None:
            return
        for message in self._worker.drainMessages():
            try:
                self.handleMessage(message)
            except Exception:
                self._root.report_callback_exception(*sys.exc_info())
            if self._worker is None:
                # 同期が終わった(閉じる途中なら、ウィンドウはもうない)
                return
        self._poll_after_id = self._root.after(POLL_INTERVAL_MS, self._poll)

    def handleMessage(self, message: WorkerMessage) -> None:
        match message:
            case SyncStepStarted():
                if message.index == STEP_MY_GAMES:
                    label = MY_GAMES_STEP_LABELS[self._full]
                else:
                    label = STEP_LABELS.get(message.index, message.title)
                if message.index == STEP_ENCOUNTERS:
                    self._stopIndeterminate()
                    self._progress.configure(value=0, maximum=1)
                else:
                    self._startIndeterminate()
                self._showProgress(f"[{message.index}/{message.total}] {label}")
            case GameNamesOutcome():
                # 失敗したとき(戦術スキルだけの失敗を含む)と、名前を取り直したとき
                # (ゲームの更新の後など)だけ、最後に出す
                if message.has_warning or message.status == NAMES_UPDATED:
                    self._notes.append(message.describe())
                # 名前は手順1で保存済みなので、同期の途中でも案内を消す(検索でも名前が出る)
                self._on_names_ready()
            case MyGamesProgress():
                filled = (
                    f"、成績を埋めた試合 {message.stats_filled} 件" if message.stats_filled else ""
                )
                self._showProgress(
                    f"[{STEP_MY_GAMES}/{STEP_COUNT}] 自分の試合一覧: "
                    f"{message.pages_read} ページ目まで読みました"
                    f"(新規 {message.new_count} 件{filled})"
                )
            case EncounterProgress():
                self._progress.configure(maximum=message.total, value=message.done)
                remaining = (message.total - message.done) / self._rate_per_sec
                suffix = f"、残り{formatDuration(remaining)}" if remaining > 0 else ""
                self._showProgress(
                    f"[{STEP_ENCOUNTERS}/{STEP_COUNT}] 試合詳細: "
                    f"{message.done} / {message.total} 件{suffix}"
                )
            case SyncFinished():
                self._finish(self._describeResult(message.result))
            case SyncFailed():
                action, _button = SYNC_ACTIONS[self._full]
                self._finish(f"{action}を中断しました。{message.message}", error=True)
            case _:
                # 手順ごとの結果(MyGamesSyncResult など)は、SyncFinished の結果にも入っている
                pass

    def _showProgress(self, text: str) -> None:
        # キャンセルを受け付けた後は、「キャンセルしています」の表示を残す
        if self._worker is not None and self._worker.cancel_requested:
            return
        self._set_status(text)

    def _startIndeterminate(self) -> None:
        self._progress.configure(mode="indeterminate")
        self._progress.start(PROGRESS_ANIMATION_MS)

    def _stopIndeterminate(self) -> None:
        self._progress.stop()
        self._progress.configure(mode="determinate")

    # ---- 終わり ----

    def _finish(self, text: str, *, error: bool = False) -> None:
        worker = self._worker
        self._worker = None
        if worker is not None:
            # 最後のメッセージを入れた直後なので、スレッドはすぐ終わる
            worker.join(timeout=1.0)
        self._stopIndeterminate()
        self._progress.configure(value=0)
        self._cancel_button.configure(state="disabled")
        self._on_finished(text, error)

    def _describeResult(self, result: SyncAllResult) -> str:
        action, button = SYNC_ACTIONS[self._full]
        if result.cancelled:
            lines = [
                f"{action}をキャンセルしました。もう一度「{button}」を押すと、"
                "続きから取得します(取得済みの分は保存済み)"
            ]
        else:
            lines = ["同期が終わりました" if self._full else "最新の情報を取得しました"]
        details: list[str] = []
        my_games = result.my_games
        if my_games is not None:
            restored = (
                f"(うち削除した範囲から {my_games.restored_count} 件)"
                if my_games.restored_count
                else ""
            )
            details.append(f"自分の試合: 新規 {len(my_games.new_game_ids)} 件{restored}")
            if my_games.stats_filled:
                details.append(f"成績を埋めた試合: {my_games.stats_filled} 件")
        encounters = result.encounters
        if encounters is not None:
            if encounters.total == 0:
                details.append("新しく取得する試合詳細はありません")
            else:
                details.append(
                    f"試合詳細: 確定 {encounters.completed} 件、保留 {encounters.pending} 件、"
                    f"失敗 {encounters.failed} 件"
                )
        if details:
            lines.append("、".join(details))
        if encounters is not None and encounters.pending:
            lines.append("保留は進行中の試合です。次回の同期で取り直します")
        unreadable = describeUnreadable(
            my_games.unreadable_count if my_games is not None else 0,
            encounters.unreadable_count if encounters is not None else 0,
        )
        if unreadable is not None:
            lines.append(unreadable)
        lines.extend(self._notes)
        return "\n".join(lines)
