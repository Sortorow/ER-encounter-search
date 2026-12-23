"""方式A の画面(tkinter)。docs/PLAN.md 3章・4.4節、docs/PLAN_STATS.md 2章。

- 画面の真ん中はタブに分ける。上段(設定、取得のボタン、最終同期)と下段(進捗と状態)は、
  すべてのタブで共通。
  - プレイヤー検索(search_tab.py): 入力欄に文字を打つたびに、200ms 待ってから検索する
    (API は呼ばない)。試合を開くと、試合の履歴のタブに移る。
  - 試合の履歴(history_tab.py): 自分の試合の一覧と、選んだ試合の参加者と自分の成績。
    「表示」を「ビルド」にすると、試合ごとのビルドを見比べる表になる(build_panel.py)。
  - 成績(stats_tab.py): 切り口(キャラ、時間帯、曜日など)ごとの、自分の順位の集計。
  - タブの中身は、開いたときと、同期が終わったときに読み直す。開いていないタブは読まない
    (開いたときに読むので)。
- 取得のボタンは2つ(PLAN.md 13章「データ削除機能で決めたこと」)。
  - [最新の情報を取得]: 自分の試合一覧の新しい分だけを読む(差分)。削除した範囲は取り直さない。
  - [同期]: 自分の試合一覧を直近90日分すべて読み直す(全体)。削除した範囲も取り直す。
  どちらも、続けて名前の確認と試合詳細の取得を行う。以下の「同期」は両方を指す。
- 同期: 別のスレッド(sync_worker.py)で行い、進捗は after() でキューを読んで表示する。
  画面のスレッドと同期のスレッドは、それぞれ自分の DB 接続を使う。WAL なので、同期中も検索できる。
- キャンセル: 同期の区切り(ページや試合の合間)で止まる。中断しても、次の同期で続きから取得する。
- 同期中にウィンドウを閉じると、キャンセルして、同期が止まってから閉じる。
- 設定: [設定] で設定のウィンドウ(settings_dialog.py)を開く。同期中は開けない。
  データの削除と保存先の変更も、設定のウィンドウから行う(同期のロックを取ってから行う)。
- 保存先(PLAN.md 13章「保存先を変える機能」): 起動したときに、記録した保存先のフォルダが
  なければ、既定の場所に戻して始めるかを聞く(黙って空の DB を作らない)。
- 最終同期から80日を超えたら、同期を促す警告を出す(API は直近90日分しか返さないため)。
- 同期は、別の画面や CLI と同時には行わない(store/sync_lock.py。A5-1)。
- 画面の処理中の想定外のエラーは、状態の欄に出す(exe には端末がないため。A5-1)。
"""

import ctypes
import sqlite3
import sys
import tkinter as tk
import traceback
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from types import TracebackType

import requests

from er_encounter_search import config as config_module
from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.config import (
    ApiKeyNotFoundError,
    AppConfig,
    ConfigError,
    DataDirMissingError,
    describeApiKeyStatus,
    getConfigPath,
    getDataDir,
    getDbPath,
    getDefaultDataDir,
    loadConfig,
    resolveApiKey,
    saveDataDir,
)
from er_encounter_search.core.data_deletion import (
    DeletionRange,
    DeletionSummary,
    deleteData,
    describeResult,
    previewDeletion,
)
from er_encounter_search.core.data_move import (
    DataDirChange,
    DataMoveError,
    copyData,
    describeChange,
    removeData,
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
    describeUnexpectedError,
    describeUnreadable,
)
from er_encounter_search.display import (
    describeStaleSync,
    formatDtm,
    formatDuration,
    formatElapsed,
)
from er_encounter_search.gui.history_tab import TAB_TITLE as HISTORY_TAB_TITLE
from er_encounter_search.gui.history_tab import HistoryTab
from er_encounter_search.gui.search_tab import TAB_TITLE as SEARCH_TAB_TITLE
from er_encounter_search.gui.search_tab import SearchTab
from er_encounter_search.gui.settings_dialog import SettingsDialog
from er_encounter_search.gui.stats_tab import TAB_TITLE as STATS_TAB_TITLE
from er_encounter_search.gui.stats_tab import StatsTab
from er_encounter_search.gui.sync_worker import (
    SyncFailed,
    SyncFinished,
    SyncWorker,
    WorkerMessage,
    makeSyncJob,
)
from er_encounter_search.gui.widgets import Tab
from er_encounter_search.store import repo
from er_encounter_search.store.db import SchemaVersionError, openDb
from er_encounter_search.store.sync_lock import SyncLockedError, acquireSyncLock
from er_encounter_search.time_util import nowDatetime

WINDOW_TITLE = "ER Encounter"
POLL_INTERVAL_MS = 100
CLOCK_REFRESH_MS = 60_000
PROGRESS_ANIMATION_MS = 15
# 状態の表示に確保する行数
STATUS_LINES = 2

STEP_LABELS = {
    STEP_GAME_NAMES: "名前(キャラクター、アイテムなど)を確認しています",
    STEP_ENCOUNTERS: "試合詳細を取得しています",
}
# 手順2は、押したボタンで読み方が違う({全体か: 文})
MY_GAMES_STEP_LABELS = {
    True: "自分の試合一覧を、直近90日分すべて読み直しています",
    False: "自分の試合一覧の、新しい分を取得しています",
}
# 状態の欄で使う、押したボタンの操作の名前とボタンの名前({全体か: (操作, ボタン)})
SYNC_ACTIONS = {
    True: ("同期", "同期"),
    False: ("最新の情報の取得", "最新の情報を取得"),
}

# CLI の文面(sync_all.NICKNAME_MISSING_MESSAGE)はコマンドを案内するので、画面では [設定] を案内する
NICKNAME_MISSING_MESSAGE = "自分のニックネームが未設定です。[設定] で設定してください"
MISSING_DATA_DIR_TITLE = "保存先が見つかりません"


def describeMissingDataDir(data_dir: Path, default_dir: Path) -> str:
    """起動したときに、記録した保存先がないときの確認の文。"""
    return "\n".join(
        [
            f"保存先のフォルダが見つかりません: {data_dir}",
            "",
            "外付けのドライブなどにあるなら、[いいえ] を押して、つないでから起動し直してください。",
            "",
            f"[はい] を押すと、保存先を既定の場所({default_dir})に戻して始めます。"
            "見つからないフォルダのデータは消しません。後でそのフォルダを保存先に選べば、"
            "またそのデータを使えます。",
        ]
    )


type ClientFactory = Callable[[str, TokenBucket], ErApiClient]
type SessionFactory = Callable[[], AbstractContextManager[DownloadSession]]


def defaultClientFactory(api_key: str, rate_limiter: TokenBucket) -> ErApiClient:
    return ErApiClient(api_key, rate_limiter)


class EncounterApp:
    """検索と同期の画面。root(tk.Tk)の中に部品を並べる。

    テストでは client_factory と session_factory を偽物にして、実際の API を呼ばずに動かす。
    confirm は、確認(データの削除、保存先の変更、起動したときに保存先がない)に答える関数
    (テストで、ダイアログを出さないため)。None なら確認のダイアログを出す。
    choose_dir と open_folder は、設定のウィンドウの保存先のフォルダを選ぶ関数と、
    エクスプローラーで開く関数(テストで差し替える)。
    """

    def __init__(
        self,
        root: tk.Tk,
        *,
        client_factory: ClientFactory = defaultClientFactory,
        session_factory: SessionFactory = requests.Session,
        now: Callable[[], datetime] = nowDatetime,
        confirm: Callable[[str, str], bool] | None = None,
        choose_dir: Callable[[Path], Path | None] | None = None,
        open_folder: Callable[[Path], None] | None = None,
    ):
        self.root = root
        self._client_factory = client_factory
        self._session_factory = session_factory
        self._now = now
        # None なら、確認のダイアログを出す。テストでは答えを決めておく
        self._confirm = confirm
        self._choose_dir = choose_dir
        self._open_folder = open_folder
        self.config = AppConfig()
        self.conn: sqlite3.Connection | None = None
        self.data_dir: Path | None = None
        self.db_path: Path | None = None
        self.destroyed = False
        self._worker: SyncWorker | None = None
        self._rate_limiter: TokenBucket | None = None
        self._sync_rate_per_sec = 1.0
        self._sync_full = True
        self._sync_notes: list[str] = []
        self._closing = False
        self._poll_after_id: str | None = None
        self._clock_after_id: str | None = None
        self.settings_dialog: SettingsDialog | None = None
        # 最後に中身を読み直したタブ(タブを切り替えたときだけ読み直すため)
        self._shown_tab: Tab | None = None

        root.title(WINDOW_TITLE)
        # Tk の既定は端末にトレースバックを出すだけで、exe(端末なし)では何も見えない
        root.report_callback_exception = self.reportCallbackError
        self._buildWidgets()
        root.protocol("WM_DELETE_WINDOW", self.onClose)
        self._openDatabase()
        self.refreshAll()
        self._clock_after_id = root.after(CLOCK_REFRESH_MS, self._tickClock)
        self.search_tab.query_entry.focus_set()

    # ---- 画面の部品 ----

    def _buildWidgets(self) -> None:
        root = self.root
        default_font = tkfont.nametofont("TkDefaultFont")
        style = ttk.Style(root)
        # 行の高さを文字の大きさに合わせる(高 DPI の画面で文字が欠けないように)
        style.configure("Treeview", rowheight=default_font.metrics("linespace") + 6)
        style.configure("Error.TLabel", foreground="#b00020")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        # 上段: 設定、最新の情報を取得、同期、最終同期。80日を超えたら、その下に警告
        top = ttk.Frame(root, padding=(8, 8, 8, 4))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(3, weight=1)
        self.settings_button = ttk.Button(top, text="設定", command=self.openSettings)
        self.settings_button.grid(row=0, column=0)
        self.update_button = ttk.Button(top, text="最新の情報を取得", command=self.startUpdate)
        self.update_button.grid(row=0, column=1, padx=(8, 0))
        self.sync_button = ttk.Button(top, text="同期", command=self.startSync)
        self.sync_button.grid(row=0, column=2, padx=(8, 8))
        self.last_sync_var = tk.StringVar()
        self.last_sync_label = ttk.Label(top, textvariable=self.last_sync_var)
        self.last_sync_label.grid(row=0, column=4)
        self.sync_warning_var = tk.StringVar()
        self.sync_warning_label = ttk.Label(
            top, textvariable=self.sync_warning_var, style="Error.TLabel"
        )
        self.sync_warning_label.grid(row=1, column=0, columnspan=5, sticky="e", pady=(4, 0))
        self.sync_warning_label.grid_remove()

        # 中段: タブ
        self.notebook = ttk.Notebook(root)
        self.notebook.grid(row=1, column=0, sticky="nsew", padx=8)
        self.search_tab = SearchTab(
            self.notebook,
            get_conn=lambda: self.conn,
            get_config=lambda: self.config,
            on_open_game=self.openGameInHistory,
        )
        self.history_tab = HistoryTab(
            self.notebook,
            get_conn=lambda: self.conn,
            get_config=lambda: self.config,
            now=lambda: self._now(),
        )
        self.stats_tab = StatsTab(
            self.notebook,
            get_conn=lambda: self.conn,
            get_config=lambda: self.config,
            now=lambda: self._now(),
        )
        self._tabs: tuple[Tab, ...] = (self.search_tab, self.history_tab, self.stats_tab)
        self.notebook.add(self.search_tab.frame, text=SEARCH_TAB_TITLE)
        self.notebook.add(self.history_tab.frame, text=HISTORY_TAB_TITLE)
        self.notebook.add(self.stats_tab.frame, text=STATS_TAB_TITLE)
        self.notebook.bind("<<NotebookTabChanged>>", self.onTabChanged)

        # 下段: 進捗バー、状態、キャンセル
        bottom = ttk.Frame(root, padding=(8, 4, 8, 8))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(1, weight=1)
        # 状態は2行になることがあるので、はじめから2行分の高さにする(ウィンドウの高さを変えない)
        bottom.rowconfigure(0, minsize=default_font.metrics("linespace") * STATUS_LINES + 4)
        self.progress = ttk.Progressbar(bottom, length=200, mode="determinate")
        self.progress.grid(row=0, column=0, padx=(0, 8))
        self.status_var = tk.StringVar()
        self.status_label = ttk.Label(
            bottom,
            textvariable=self.status_var,
            justify="left",
            wraplength=default_font.measure("あ") * 60,
        )
        self.status_label.grid(row=0, column=1, sticky="w")
        self.cancel_button = ttk.Button(
            bottom, text="キャンセル", command=self.cancelSync, state="disabled"
        )
        self.cancel_button.grid(row=0, column=2, padx=(8, 0))

    def _setStatus(self, text: str, *, error: bool = False) -> None:
        self.status_var.set(text)
        self.status_label.configure(style="Error.TLabel" if error else "TLabel")

    def reportCallbackError(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_traceback: TracebackType | None,
    ) -> None:
        """画面の処理(ボタンや after の呼び出し)の中で起きた、想定外のエラーを知らせる。

        状態の欄に種類と内容を出す。端末があれば(python -m で起動したとき)、トレースバックも出す。
        """
        if sys.stderr is not None:
            traceback.print_exception(exc_type, exc_value, exc_traceback)
        if self.destroyed:
            return
        try:
            self._setStatus(describeUnexpectedError(exc_value), error=True)
        except tk.TclError:
            # ウィンドウを閉じる途中など、表示できないときは諦める
            pass

    def _openDatabase(self, *, ask_missing: bool = True) -> None:
        """画面のスレッド用の DB 接続を、今の保存先で開く。同期のスレッドは、自分で別の接続を開く。

        ask_missing: 記録した保存先がないときに、既定の場所に戻して始めるかを聞くか。
        """
        try:
            self.data_dir = self._resolveDataDir(ask_missing=ask_missing)
            self.config = loadConfig(getConfigPath(self.data_dir))
            self.db_path = getDbPath(self.data_dir)
            self.conn = openDb(self.db_path)
        except (ConfigError, SchemaVersionError, sqlite3.Error, OSError) as error:
            self.conn = None
            self.search_tab.disable()
            self.history_tab.disable()
            self.stats_tab.disable()
            self._setSyncButtons("disabled")
            self.settings_button.configure(state="disabled")
            self._setStatus(f"起動できませんでした: {error}", error=True)

    def _resolveDataDir(self, *, ask_missing: bool) -> Path:
        try:
            return getDataDir()
        except DataDirMissingError as error:
            default_dir = getDefaultDataDir()
            message = describeMissingDataDir(error.data_dir, default_dir)
            if not ask_missing or not self._ask(MISSING_DATA_DIR_TITLE, message):
                raise
            saveDataDir(default_dir)
            return getDataDir()

    def _ask(self, title: str, message: str) -> bool:
        if self._confirm is not None:
            return self._confirm(title, message)
        return messagebox.askyesno(title, message, parent=self.root, icon=messagebox.WARNING)

    def _closeDatabase(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    # ---- 表示の更新 ----

    def refreshLastSync(self) -> None:
        if self.conn is None:
            self.last_sync_var.set("")
            return
        value = repo.getMeta(self.conn, repo.META_LAST_SYNC_AT)
        if value is None:
            self.last_sync_var.set("最終同期: まだ同期していません")
            self._showSyncWarning(None)
            return
        last_sync, now = datetime.fromisoformat(value), self._now()
        self.last_sync_var.set(f"最終同期: {formatDtm(value)}({formatElapsed(last_sync, now)})")
        self._showSyncWarning(describeStaleSync(last_sync, now))

    def _showSyncWarning(self, message: str | None) -> None:
        """80日を超えたら、最終同期を赤字にし、その下に同期を促す文を出す(PLAN.md 3章)。"""
        self.last_sync_label.configure(style="TLabel" if message is None else "Error.TLabel")
        self.sync_warning_var.set(message or "")
        if message is None:
            self.sync_warning_label.grid_remove()
        else:
            self.sync_warning_label.grid()

    def refreshAll(self) -> None:
        """開いているタブの中身と最終同期を、DB の今の内容で表示し直す。

        開いていないタブは、開いたときに読み直す(onTabChanged)。
        """
        self.refreshCurrentTab()
        self.refreshLastSync()

    def _currentTab(self) -> Tab | None:
        selected = self.notebook.select()
        for tab in self._tabs:
            if str(tab.frame) == selected:
                return tab
        return None

    def refreshCurrentTab(self) -> None:
        tab = self._currentTab()
        self._shown_tab = tab
        if tab is not None:
            tab.refresh()

    def onTabChanged(self, _event: object = None) -> None:
        """タブを開いたときに、その中身を読み直す(開いていない間の同期や削除を反映する)。

        起動したときにも最初のタブでこのイベントが来るが、そのタブは読み直したばかりなので読まない。
        """
        if self._currentTab() is not self._shown_tab:
            self.refreshCurrentTab()

    def openGameInHistory(self, game_id: int) -> None:
        """プレイヤー検索のタブで選んだ試合を、試合の履歴のタブで開く(右のタブは「参加者」)。"""
        if self.conn is None:
            return
        self.notebook.select(self.history_tab.frame)
        # showGame が読み直すので、タブの切り替えのイベントでは読み直さない
        self._shown_tab = self.history_tab
        if not self.history_tab.showGame(game_id):
            self._setStatus("その試合は見つかりませんでした(削除した後かもしれません)", error=True)

    def _tickClock(self) -> None:
        # 「○分前」を進めるため、1分ごとに表示し直す
        self.refreshLastSync()
        self._clock_after_id = self.root.after(CLOCK_REFRESH_MS, self._tickClock)

    # ---- 設定 ----

    def openSettings(self) -> None:
        """設定のウィンドウを開く。同期中は開かない(同期は始めたときの設定で動いているため)。"""
        if self._worker is not None or self.settings_dialog is not None or self._closing:
            return
        if self.data_dir is None:
            return
        try:
            config = loadConfig(getConfigPath(self.data_dir))
        except ConfigError as error:
            self._setStatus(describeSyncError(error), error=True)
            return
        self.settings_dialog = SettingsDialog(
            self.root,
            config=config,
            data_dir=self.data_dir,
            default_data_dir=getDefaultDataDir(),
            # テストで差し替えられるように、モジュールから引く
            app_dir=config_module.getAppRoot(),
            # キーの値は渡さない。見つかった場所の説明だけ
            api_key_status=describeApiKeyStatus(config),
            unknown_fields=self._loadUnknownFields(),
            on_saved=self._onSettingsSaved,
            on_closed=self._onSettingsClosed,
            preview_deletion=self._previewDeletion,
            delete_data=self._deleteData,
            change_data_dir=self._changeDataDir,
            confirm=self._confirm,
            choose_dir=self._choose_dir,
            open_folder=self._open_folder,
        )

    def _loadUnknownFields(self) -> dict[str, str]:
        return repo.loadUnknownFields(self.conn) if self.conn is not None else {}

    def _onSettingsSaved(self, config: AppConfig) -> None:
        self.config = config
        self._setStatus("設定を保存しました")
        # bot を除くかどうかや対象モードが変わったかもしれないので、開いているタブを読み直す
        self.refreshCurrentTab()

    def _onSettingsClosed(self) -> None:
        self.settings_dialog = None

    # ---- データの削除(設定のウィンドウから呼ぶ) ----

    def _requireDb(self) -> tuple[sqlite3.Connection, Path]:
        if self.conn is None or self.db_path is None:
            # 起動時に DB を開けなければ [設定] を押せないので、ふつうは起きない
            raise sqlite3.ProgrammingError("DB を開いていません")
        return self.conn, self.db_path

    def _previewDeletion(self, deletion_range: DeletionRange) -> DeletionSummary:
        conn, _db_path = self._requireDb()
        return previewDeletion(conn, deletion_range, self._now())

    def _deleteData(self, deletion_range: DeletionRange) -> DeletionSummary:
        """試合とその参加者を消し、検索結果などを表示し直す。

        同期と同時には消さない。別の画面か CLI が同期していれば SyncLockedError を送出する
        (設定のウィンドウを開いている間は、この画面では同期を始められない)。
        """
        conn, db_path = self._requireDb()
        with acquireSyncLock(db_path):
            summary = deleteData(conn, deletion_range, self._now())
        self._setStatus(describeResult(summary))
        self.refreshAll()
        return summary

    # ---- 保存先の変更(設定のウィンドウから呼ぶ) ----

    def _changeDataDir(self, new_dir: Path, *, use_existing: bool) -> DataDirChange:
        """保存先を new_dir に変え、DB を開き直す(PLAN.md 13章「保存先を変える機能」)。

        use_existing なら、new_dir にあるデータを使う(今のデータは移さず、残す)。そうでなければ、
        今のデータを new_dir に写し、保存先を書き換えてから、元のフォルダのファイルを消す。
        同期と同時には行わない。別の画面か CLI が同期していれば SyncLockedError、移せなければ
        DataMoveError を送出する(どちらも、保存先は元のまま)。
        """
        if self.data_dir is None or self.db_path is None:
            raise DataMoveError("保存先を開いていません")
        old_dir = self.data_dir
        with acquireSyncLock(self.db_path):
            if not use_existing:
                copyData(old_dir, new_dir)
            try:
                saveDataDir(new_dir)
            except OSError as error:
                if not use_existing:
                    removeData(new_dir)
                raise DataMoveError(f"保存先を記録できませんでした: {error}") from error
            self._closeDatabase()
        self._openDatabase(ask_missing=False)
        remaining = () if use_existing else removeData(old_dir)
        change = DataDirChange(new_dir=new_dir, moved=not use_existing, remaining=remaining)
        if self.conn is not None:
            self._setStatus(describeChange(change), error=bool(remaining))
        self.refreshAll()
        return change

    # ---- 同期 ----

    @property
    def syncing(self) -> bool:
        return self._worker is not None

    def _rateLimiterFor(self, rate_per_sec: float) -> TokenBucket:
        """同期をまたいで同じバケットを使う。続けて同期しても、毎秒の上限を超えないように。"""
        if self._rate_limiter is None:
            self._rate_limiter = TokenBucket(rate_per_sec=rate_per_sec)
        elif self._rate_limiter.rate_per_sec != rate_per_sec:
            # 速さの設定が変わったら作り直す。直前の通信と続かないように、空の状態から始める
            self._rate_limiter = TokenBucket(rate_per_sec=rate_per_sec, initial_tokens=0.0)
        return self._rate_limiter

    def _setSyncButtons(self, state: str) -> None:
        self.update_button.configure(state=state)
        self.sync_button.configure(state=state)

    def startUpdate(self) -> None:
        """[最新の情報を取得]: 自分の試合一覧の新しい分だけを読む(削除した範囲は取り直さない)。"""
        self.startSync(full=False)

    def startSync(self, full: bool = True) -> None:
        """[同期](full=True): 自分の試合一覧を直近90日分すべて読み直す(削除した範囲も取り直す)。

        full=False は [最新の情報を取得](startUpdate)。
        """
        if (
            self._worker is not None
            or self.settings_dialog is not None
            or self.conn is None
            or self.db_path is None
            or self._closing
        ):
            return
        try:
            config = loadConfig(getConfigPath(self.data_dir))
            if not config.my_nickname:
                self._setStatus(NICKNAME_MISSING_MESSAGE, error=True)
                return
            key = resolveApiKey(config)
        except (ConfigError, ApiKeyNotFoundError) as error:
            self._setStatus(describeSyncError(error), error=True)
            return
        # 別の画面や CLI と同時に同期しない。取れなければ、すぐに知らせる。
        # ロックは同期のスレッドに渡し、同期の処理が終わったときに、そのスレッドで外す
        try:
            sync_lock = acquireSyncLock(self.db_path)
        except SyncLockedError as error:
            self._setStatus(describeSyncError(error), error=True)
            return
        except OSError as error:
            self._setStatus(f"同期を始められませんでした: {error}", error=True)
            return

        self.config = config
        rate_limiter = self._rateLimiterFor(config.rate_per_sec)
        client_factory = self._client_factory
        api_key = key.value
        job = makeSyncJob(
            db_path=self.db_path,
            client_factory=lambda: client_factory(api_key, rate_limiter),
            my_nickname=config.my_nickname,
            target_modes=config.target_modes,
            full=full,
            session_factory=self._session_factory,
            held_lock=sync_lock,
        )
        self._sync_full = full
        self._sync_rate_per_sec = config.rate_per_sec
        self._sync_notes = []
        worker = SyncWorker(job)
        try:
            worker.start()
        except BaseException:
            # スレッドが動かなければ、ロックを外す人がいない
            sync_lock.release()
            raise
        self._worker = worker
        self._setSyncButtons("disabled")
        # 同期は始めたときの設定で動くので、終わるまで設定を変えられないようにする
        self.settings_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self._startIndeterminate()
        self._setStatus("同期を始めます" if full else "最新の情報を取得します")
        self._poll_after_id = self.root.after(POLL_INTERVAL_MS, self.pollWorker)

    def pollWorker(self) -> None:
        """同期のスレッドからのメッセージを読んで表示する。同期が終わるまで繰り返す。"""
        self._poll_after_id = None
        if self._worker is None:
            return
        for message in self._worker.drainMessages():
            self._handleWorkerMessage(message)
            if self._worker is None:
                # 同期が終わった(閉じる途中なら、ウィンドウはもうない)
                return
        self._poll_after_id = self.root.after(POLL_INTERVAL_MS, self.pollWorker)

    def _handleWorkerMessage(self, message: WorkerMessage) -> None:
        match message:
            case SyncStepStarted():
                if message.index == STEP_MY_GAMES:
                    label = MY_GAMES_STEP_LABELS[self._sync_full]
                else:
                    label = STEP_LABELS.get(message.index, message.title)
                if message.index == STEP_ENCOUNTERS:
                    self._stopIndeterminate()
                    self.progress.configure(value=0, maximum=1)
                else:
                    self._startIndeterminate()
                self._showProgress(f"[{message.index}/{message.total}] {label}")
            case GameNamesOutcome():
                # 失敗したとき(戦術スキルだけの失敗を含む)と、名前を取り直したとき
                # (ゲームの更新の後など)だけ、最後に出す
                if message.has_warning or message.status == NAMES_UPDATED:
                    self._sync_notes.append(message.describe())
                # 名前は手順1で保存済みなので、同期の途中でも案内を消す(検索でも名前が出る)
                self.search_tab.refreshNamesHint()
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
                self.progress.configure(maximum=message.total, value=message.done)
                remaining = (message.total - message.done) / self._sync_rate_per_sec
                suffix = f"、残り{formatDuration(remaining)}" if remaining > 0 else ""
                self._showProgress(
                    f"[{STEP_ENCOUNTERS}/{STEP_COUNT}] 試合詳細: "
                    f"{message.done} / {message.total} 件{suffix}"
                )
            case SyncFinished():
                self._finishSync(message.result, None)
            case SyncFailed():
                self._finishSync(None, message.message)
            case _:
                # 手順ごとの結果(MyGamesSyncResult など)は、SyncFinished の結果にも入っている
                pass

    def _showProgress(self, text: str) -> None:
        # キャンセルを受け付けた後は、「キャンセルしています」の表示を残す
        if self._worker is not None and self._worker.cancel_requested:
            return
        self._setStatus(text)

    def _startIndeterminate(self) -> None:
        self.progress.configure(mode="indeterminate")
        self.progress.start(PROGRESS_ANIMATION_MS)

    def _stopIndeterminate(self) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate")

    def _finishSync(self, result: SyncAllResult | None, error_message: str | None) -> None:
        worker = self._worker
        self._worker = None
        if worker is not None:
            # 最後のメッセージを入れた直後なので、スレッドはすぐ終わる
            worker.join(timeout=1.0)
        self._stopIndeterminate()
        self.progress.configure(value=0)
        self.cancel_button.configure(state="disabled")
        if self._closing:
            self._destroy()
            return
        self._setSyncButtons("normal")
        self.settings_button.configure(state="normal")
        if error_message is not None:
            action, _button = SYNC_ACTIONS[self._sync_full]
            self._setStatus(f"{action}を中断しました。{error_message}", error=True)
        elif result is not None:
            self._setStatus(self._describeResult(result))
        # 同期で増えた分を、検索結果などに反映する
        self.refreshAll()

    def _describeResult(self, result: SyncAllResult) -> str:
        action, button = SYNC_ACTIONS[self._sync_full]
        if result.cancelled:
            lines = [
                f"{action}をキャンセルしました。もう一度 [{button}] を押すと、"
                "続きから取得します(取得済みの分は保存済み)"
            ]
        else:
            lines = ["同期が終わりました" if self._sync_full else "最新の情報を取得しました"]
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
        lines.extend(self._sync_notes)
        return "\n".join(lines)

    def cancelSync(self) -> None:
        if self._worker is None:
            return
        self._worker.cancel()
        self.cancel_button.configure(state="disabled")
        self._setStatus(
            "キャンセルしています。区切りのよいところで止まります"
            "(通信の応答を待っているときは、少しかかります)"
        )

    # ---- 終了 ----

    def onClose(self) -> None:
        """ウィンドウを閉じる。同期中なら、キャンセルして止まるのを待ってから閉じる。

        待っている間にもう一度閉じると、待たずに閉じる(同期のスレッドはプロセスと一緒に終わる。
        DB は1トランザクション単位で保存しているので、途中の分は次の同期で取り直す)。
        """
        if self._worker is None or self._closing:
            self._destroy()
            return
        self._closing = True
        self._worker.cancel()
        self._setSyncButtons("disabled")
        self.cancel_button.configure(state="disabled")
        action, _button = SYNC_ACTIONS[self._sync_full]
        self._setStatus(
            f"{action}を止めています。止まったらウィンドウを閉じます"
            "(もう一度閉じると、待たずに閉じます)"
        )

    def _destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        self.search_tab.cancelPending()
        for after_id in (self._poll_after_id, self._clock_after_id):
            if after_id is not None:
                self.root.after_cancel(after_id)
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        self.root.destroy()


def enableDpiAwareness() -> None:
    """Windows の高 DPI の画面で、文字がぼやけないようにする。Tk を作る前に呼ぶ。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except AttributeError, OSError:
        pass


def main() -> int:
    enableDpiAwareness()
    root = tk.Tk()
    EncounterApp(root)
    root.mainloop()
    return 0
