"""方式A の画面(tkinter)。docs/PLAN.md 3章・4.4節、docs/PLAN_STATS.md 2章。

- 画面の真ん中はタブに分ける。上段(設定、取得のボタン、最終同期)と下段(進捗と状態)は、
  すべてのタブで共通。
  - プレイヤー検索(search_tab.py): 入力欄に文字を打つたびに、200ms 待ってから検索する
    (API は呼ばない)。試合を開くと、試合の履歴のタブに移る。
  - 試合の履歴(history_tab.py): 自分の試合の一覧と、選んだ試合の参加者と自分の成績。
    「表示」を「ビルド」にすると、試合ごとのビルドを見比べる表になる(build_panel.py)。
    選んだ試合の全員の成績は、別のウィンドウで比べる(comparison_controller.py)。
  - 成績(stats_tab.py): 切り口(キャラ、時間帯、曜日など)ごとの、自分の順位の集計。
  - ランク(rank_tab.py): Rank の試合の RP の推移のグラフと表。
  - タブの中身は、開いたときと、同期が終わったときに読み直す。開いていないタブは読まない
    (開いたときに読むので)。
- アカウント: 2つ以上あれば、上段に切り替えの欄を出す。試合の履歴、成績、ランクは、選んだ
  アカウントの分だけを出す。プレイヤー検索は、ふだんはすべてのアカウントから探す。
- 取得のボタンは2つ(PLAN.md 13章「データ削除機能で決めたこと」)。
  - [最新の情報を取得]: 自分の試合一覧の新しい分だけを読む(差分)。削除した範囲は取り直さない。
  - [同期]: 自分の試合一覧を直近90日分すべて読み直す(全体)。削除した範囲も取り直す。
  どちらも、すべてのアカウントを順番に行い、名前の確認と試合詳細の取得も続けて行う。以下の「同期」は両方を指す。
- 同期の進行と進捗の表示は sync_controller.py、今の保存先(設定、DB の接続、データの削除、保存先の
  変更)は data_session.py が持つ。ここに残すのは、画面の組み立て、タブの切り替え、設定のウィンドウ、
  終了と、その2つの結果を画面に反映すること。
- 同期中にウィンドウを閉じると、キャンセルして、同期が止まってから閉じる。
- 設定: 「設定」で設定のウィンドウ(settings_dialog.py)を開く。同期中は開けない。
- 起動したときに保存先のデータを開けなければ(新しい版の DB など)、「設定」だけを押せるようにする。
  設定のウィンドウには保存先の欄だけを出し、別の保存先に変えられれば、ふつうに使えるようになる。
- 設定ファイルに不正な項目があれば、その項目だけ既定値にして始め、状態の欄で知らせる。
"""

import ctypes
import logging
import sqlite3
import sys
import tkinter as tk
import traceback
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from types import TracebackType

import requests

from er_encounter_search import config as config_module
from er_encounter_search.app_log import startLogging
from er_encounter_search.config import (
    AppConfig,
    ConfigError,
    describeApiKeyStatus,
    getConfigPath,
    getDefaultDataDir,
    loadConfig,
)
from er_encounter_search.core.accounts import AccountRemoval
from er_encounter_search.core.data_deletion import DeletionRange, DeletionSummary
from er_encounter_search.core.data_move import DataDirChange, describeChange
from er_encounter_search.core.sync_all import (
    describeSyncError,
    describeUnexpectedError,
    logStoppedError,
)
from er_encounter_search.display import (
    describeAccountRemoved,
    describeDeletionResult,
    describeStaleAccounts,
    describeStaleSync,
    formatAccountName,
    formatDtm,
    formatElapsed,
)
from er_encounter_search.gui.comparison_controller import ComparisonController
from er_encounter_search.gui.data_session import DataSession
from er_encounter_search.gui.history_tab import TAB_TITLE as HISTORY_TAB_TITLE
from er_encounter_search.gui.history_tab import HistoryTab
from er_encounter_search.gui.rank_tab import TAB_TITLE as RANK_TAB_TITLE
from er_encounter_search.gui.rank_tab import RankTab
from er_encounter_search.gui.search_tab import TAB_TITLE as SEARCH_TAB_TITLE
from er_encounter_search.gui.search_tab import SearchTab
from er_encounter_search.gui.settings_accounts import AccountActions
from er_encounter_search.gui.settings_dialog import SettingsDialog
from er_encounter_search.gui.stats_tab import TAB_TITLE as STATS_TAB_TITLE
from er_encounter_search.gui.stats_tab import StatsTab
from er_encounter_search.gui.sync_controller import (
    NO_ACCOUNT_MESSAGE as NO_ACCOUNT_MESSAGE,
)
from er_encounter_search.gui.sync_controller import (
    ClientFactory,
    SessionFactory,
    SyncController,
    defaultClientFactory,
)
from er_encounter_search.gui.sync_worker import SyncWorker, WorkerMessage
from er_encounter_search.gui.widgets import Tab, makeChoiceCombo
from er_encounter_search.store import account_repo, meta_repo
from er_encounter_search.store.account_repo import Account
from er_encounter_search.time_util import nowDatetime

WINDOW_TITLE = "ER Encounter"
CLOCK_REFRESH_MS = 60_000
# アカウントの切り替えの欄の幅を決める文字
ACCOUNT_SAMPLE = "WWWWWWWWWWWW"
# 状態の表示に確保する行数
STATUS_LINES = 2

logger = logging.getLogger(__name__)


def describeProblems(problems: tuple[str, ...]) -> str:
    """設定ファイルの直したところを、状態の欄に出す文にする。"""
    return "。".join((*problems, "「設定」で保存し直すと直ります"))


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
        self._now = now
        # None なら、確認のダイアログを出す。テストでは答えを決めておく
        self._confirm = confirm
        self._choose_dir = choose_dir
        self._open_folder = open_folder
        self.session = DataSession(ask=self._ask, now=lambda: self._now())
        self.destroyed = False
        self._closing = False
        self._clock_after_id: str | None = None
        self.settings_dialog: SettingsDialog | None = None
        # 最後に中身を読み直したタブ(タブを切り替えたときだけ読み直すため)
        self._shown_tab: Tab | None = None
        # 切り替えの欄に出しているアカウント(欄の並びの順)
        self._accounts: list[Account] = []

        root.title(WINDOW_TITLE)
        # Tk の既定は端末にトレースバックを出すだけで、exe(端末なし)では何も見えない
        root.report_callback_exception = self.reportCallbackError
        self._buildWidgets()
        self.sync = SyncController(
            root,
            self.session,
            progress=self.progress,
            cancel_button=self.cancel_button,
            set_status=self._setStatus,
            on_names_ready=self.search_tab.refreshNamesHint,
            on_finished=self._onSyncFinished,
            client_factory=client_factory,
            session_factory=session_factory,
        )
        self.comparison = ComparisonController(
            root,
            self.session,
            client_factory=client_factory,
            get_rate_limiter=self.sync.rateLimiterFor,
            set_status=self._setStatus,
            on_busy_changed=self._setFetching,
        )
        root.protocol("WM_DELETE_WINDOW", self.onClose)
        self._openAtStartup()
        self.refreshAll()
        self._clock_after_id = root.after(CLOCK_REFRESH_MS, self._tickClock)
        self.search_tab.query_entry.focus_set()

    # ---- 今の保存先(DataSession が持つ) ----

    @property
    def config(self) -> AppConfig:
        return self.session.config

    @config.setter
    def config(self, config: AppConfig) -> None:
        self.session.config = config

    @property
    def conn(self) -> sqlite3.Connection | None:
        """画面のスレッド用の DB の接続。保存先を開けていなければ None。"""
        return self.session.conn

    @property
    def data_dir(self) -> Path | None:
        return self.session.data_dir

    @property
    def db_path(self) -> Path | None:
        return self.session.db_path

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

        # 上段: 設定、最新の情報を取得、同期、アカウントの切り替え、最終同期。
        # 80日を超えたら、その下に警告
        top = ttk.Frame(root, padding=(8, 8, 8, 4))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(3, weight=1)
        self.settings_button = ttk.Button(top, text="設定", command=self.openSettings)
        self.settings_button.grid(row=0, column=0)
        self.update_button = ttk.Button(top, text="最新の情報を取得", command=self.startUpdate)
        self.update_button.grid(row=0, column=1, padx=(8, 0))
        self.sync_button = ttk.Button(top, text="同期", command=self.startSync)
        self.sync_button.grid(row=0, column=2, padx=(8, 8))
        self.account_frame = ttk.Frame(top)
        self.account_frame.grid(row=0, column=4, padx=(0, 16))
        self.account_frame.grid_remove()
        ttk.Label(self.account_frame, text="アカウント:").grid(row=0, column=0, padx=(0, 4))
        self.account_var = tk.StringVar()
        self.account_combo = makeChoiceCombo(
            self.account_frame,
            self.account_var,
            (ACCOUNT_SAMPLE,),
            column=1,
            on_select=self.onAccountSelect,
        )
        self.last_sync_var = tk.StringVar()
        self.last_sync_label = ttk.Label(top, textvariable=self.last_sync_var)
        self.last_sync_label.grid(row=0, column=5)
        self.sync_warning_var = tk.StringVar()
        self.sync_warning_label = ttk.Label(
            top, textvariable=self.sync_warning_var, style="Error.TLabel"
        )
        self.sync_warning_label.grid(row=1, column=0, columnspan=6, sticky="e", pady=(4, 0))
        self.sync_warning_label.grid_remove()

        # 中段: タブ
        self.notebook = ttk.Notebook(root)
        self.notebook.grid(row=1, column=0, sticky="nsew", padx=8)
        self.search_tab = SearchTab(
            self.notebook,
            get_conn=lambda: self.conn,
            get_account_id=lambda: self.session.account_id,
            get_config=lambda: self.config,
            on_open_game=lambda game_id, account_id: self.openGameInHistory(
                game_id, account_id=account_id
            ),
        )
        self.history_tab = HistoryTab(
            self.notebook,
            get_conn=lambda: self.conn,
            get_account_id=lambda: self.session.account_id,
            get_config=lambda: self.config,
            now=lambda: self._now(),
            on_compare=lambda game: self.comparison.open(game),
        )
        self.stats_tab = StatsTab(
            self.notebook,
            get_conn=lambda: self.conn,
            get_account_id=lambda: self.session.account_id,
            get_config=lambda: self.config,
            now=lambda: self._now(),
        )
        self.rank_tab = RankTab(
            self.notebook,
            get_conn=lambda: self.conn,
            get_account_id=lambda: self.session.account_id,
            now=lambda: self._now(),
            on_open_game=lambda game_id: self.openGameInHistory(game_id, own_stats=True),
        )
        self._tabs: tuple[Tab, ...] = (
            self.search_tab,
            self.history_tab,
            self.stats_tab,
            self.rank_tab,
        )
        self.notebook.add(self.search_tab.frame, text=SEARCH_TAB_TITLE)
        self.notebook.add(self.history_tab.frame, text=HISTORY_TAB_TITLE)
        self.notebook.add(self.stats_tab.frame, text=STATS_TAB_TITLE)
        self.notebook.add(self.rank_tab.frame, text=RANK_TAB_TITLE)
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

        状態の欄に種類と内容を出し、ログに起きた場所を書く。端末があれば(python -m で起動したとき)、
        トレースバックも出す。
        """
        logger.error("画面の処理で想定外のエラーが起きました", exc_info=exc_value)
        if sys.stderr is not None:
            traceback.print_exception(exc_type, exc_value, exc_traceback)
        if self.destroyed:
            return
        try:
            self._setStatus(describeUnexpectedError(exc_value), error=True)
        except tk.TclError:
            # ウィンドウを閉じる途中など、表示できないときは諦める
            pass

    def _openAtStartup(self) -> None:
        """起動したときに、今の保存先を開く。開けなければ、「設定」で保存先だけを変えられる。"""
        usable = self.session.openAtStartup()
        self._setUsable(usable)
        if usable:
            self._showConfigProblems()
        else:
            self._setStatus(
                f"起動できませんでした: {self.session.open_error}。"
                "直らなければ、「設定」の「保存先」で別のフォルダに変えられます",
                error=True,
            )

    def _showConfigProblems(self) -> None:
        if self.config.problems:
            self._setStatus(describeProblems(self.config.problems), error=True)

    def _setUsable(self, usable: bool) -> None:
        """保存先を開けている間だけ、検索や同期を操作できるようにする。[設定] はいつも押せる。"""
        for tab in self._tabs:
            tab.setEnabled(usable)
        self._setSyncButtons("normal" if usable else "disabled")

    def _ask(self, title: str, message: str) -> bool:
        if self._confirm is not None:
            return self._confirm(title, message)
        return messagebox.askyesno(title, message, parent=self.root, icon=messagebox.WARNING)

    # ---- 表示の更新 ----

    def refreshLastSync(self) -> None:
        if self.conn is None:
            self.last_sync_var.set("")
            return
        now = self._now()
        accounts = account_repo.listAccounts(self.conn)
        self._showSyncWarning(describeStaleAccounts(accounts, now))
        value = next(
            (
                account.last_sync_at
                for account in accounts
                if account.account_id == self.session.account_id
            ),
            None,
        )
        if value is None:
            self.last_sync_var.set("最終同期: まだ同期していません")
            self.last_sync_label.configure(style="TLabel")
            return
        last_sync = datetime.fromisoformat(value)
        self.last_sync_var.set(f"最終同期: {formatDtm(value)}({formatElapsed(last_sync, now)})")
        is_stale = describeStaleSync(last_sync, now) is not None
        self.last_sync_label.configure(style="Error.TLabel" if is_stale else "TLabel")

    def _showSyncWarning(self, message: str | None) -> None:
        """最終同期から80日を超えたアカウントがあれば、同期を促す文を出す(PLAN.md 3章)。

        表示していないアカウントのことも知らせる(気づかないうちに、試合を取りこぼさないように)。
        """
        self.sync_warning_var.set(message or "")
        if message is None:
            self.sync_warning_label.grid_remove()
        else:
            self.sync_warning_label.grid()

    def refreshAll(self) -> None:
        """アカウントの切り替え、開いているタブの中身、最終同期を、DB の今の内容で表示し直す。

        開いていないタブは、開いたときに読み直す(onTabChanged)。
        """
        self.refreshAccounts()
        self.refreshCurrentTab()
        self.refreshLastSync()

    def refreshAccounts(self) -> None:
        """アカウントの切り替えの欄を、DB の今の内容にする。2つ以上あるときだけ出す。"""
        self._accounts = [info.account for info in self.session.listAccountInfos()]
        names = [formatAccountName(account.nickname) for account in self._accounts]
        ids = [account.account_id for account in self._accounts]
        self.account_combo.configure(values=names)
        if self.session.account_id in ids:
            self.account_combo.current(ids.index(self.session.account_id))
        if len(self._accounts) > 1:
            self.account_frame.grid()
        else:
            self.account_frame.grid_remove()
        self.search_tab.setAccounts(dict(zip(ids, names, strict=True)))

    def onAccountSelect(self) -> None:
        index = self.account_combo.current()
        if 0 <= index < len(self._accounts):
            self.showAccount(self._accounts[index].account_id)

    def showAccount(self, account_id: int) -> None:
        """表示するアカウントを変える。"""
        if self.conn is None or account_id == self.session.account_id:
            return
        self.session.selectAccount(account_id)
        self.refreshAll()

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

    def openGameInHistory(
        self, game_id: int, *, account_id: int | None = None, own_stats: bool = False
    ) -> None:
        """ほかのタブで選んだ試合を、試合の履歴のタブで開く。

        account_id は、その試合に出ていたアカウント。表示中のものと違えば、表示を切り替える
        (試合の履歴には、表示中のアカウントの試合だけが出るため)。
        右のタブは、own_stats なら「自分の成績」、そうでなければ「参加者」。
        """
        if self.conn is None:
            return
        if account_id is not None and account_id != self.session.account_id:
            self.session.selectAccount(account_id)
            self.refreshAccounts()
            self.refreshLastSync()
        self.notebook.select(self.history_tab.frame)
        # showGame が読み直すので、タブの切り替えのイベントでは読み直さない
        self._shown_tab = self.history_tab
        if not self.history_tab.showGame(game_id, own_stats=own_stats):
            self._setStatus("その試合は見つかりませんでした(削除した後かもしれません)", error=True)

    def _tickClock(self) -> None:
        # 「○分前」を進めるため、1分ごとに表示し直す
        self.refreshLastSync()
        self._clock_after_id = self.root.after(CLOCK_REFRESH_MS, self._tickClock)

    # ---- 設定 ----

    def openSettings(self) -> None:
        """設定のウィンドウを開く。同期中は開かない(同期は始めたときの設定で動いているため)。"""
        if self._fetching or self.settings_dialog is not None or self._closing:
            return
        if self.session.open_error is not None or self.data_dir is None:
            self._openDataDirSettings()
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
            accounts=AccountActions(
                load=self.session.listAccountInfos,
                add=self._addAccount,
                rename=self._renameAccount,
                preview_removal=self.session.previewAccountRemoval,
                remove=self._removeAccount,
            ),
            preview_deletion=self.session.previewDeletion,
            delete_data=self._deleteData,
            change_data_dir=self._changeDataDir,
            confirm=self._confirm,
            choose_dir=self._choose_dir,
            open_folder=self._open_folder,
        )

    def _openDataDirSettings(self) -> None:
        """今の保存先を開けないときの設定のウィンドウ(保存先だけを変えられる)。"""
        self.settings_dialog = SettingsDialog(
            self.root,
            config=AppConfig(),
            data_dir=self.data_dir,
            default_data_dir=getDefaultDataDir(),
            app_dir=config_module.getAppRoot(),
            data_dir_error=self.session.open_error or "",
            on_saved=self._onSettingsSaved,
            on_closed=self._onSettingsClosed,
            change_data_dir=self._changeDataDir,
            confirm=self._confirm,
            choose_dir=self._choose_dir,
            open_folder=self._open_folder,
        )

    def _loadUnknownFields(self) -> dict[str, str]:
        return meta_repo.loadUnknownFields(self.conn) if self.conn is not None else {}

    def _onSettingsSaved(self, config: AppConfig) -> None:
        self.session.useSavedConfig(config)
        self._setStatus("設定を保存しました")
        # bot を除くかどうかや対象モードが変わったかもしれないので、開いているタブを読み直す
        self.refreshCurrentTab()

    def _onSettingsClosed(self) -> None:
        self.settings_dialog = None

    def _addAccount(self, nickname: str) -> None:
        self.session.addAccount(nickname)
        self._setStatus(
            f"「{nickname.strip()}」を追加しました。「最新の情報を取得」を押すと、試合を取得します"
        )
        self.refreshAll()

    def _renameAccount(self, account_id: int, nickname: str) -> None:
        self.session.renameAccount(account_id, nickname)
        self._setStatus(f"アカウントの名前を「{nickname.strip()}」に変えました")
        self.refreshAll()

    def _removeAccount(self, account_id: int) -> AccountRemoval:
        """アカウントとその試合を削除し、表示し直す。"""
        removal = self.session.removeAccount(account_id)
        self.comparison.clear()
        self._setStatus(describeAccountRemoved(removal))
        self.refreshAll()
        return removal

    def _deleteData(self, deletion_range: DeletionRange) -> DeletionSummary:
        """データを削除し、検索結果などを表示し直す。"""
        summary = self.session.deleteData(deletion_range)
        self.comparison.clear()
        self._setStatus(describeDeletionResult(summary))
        self.refreshAll()
        return summary

    def _changeDataDir(self, new_dir: Path, *, move: bool) -> DataDirChange:
        """保存先を変え、新しい保存先の内容で表示し直す。"""
        change = self.session.changeDataDir(new_dir, move=move)
        self.comparison.clear()
        self._setUsable(True)
        self._setStatus(describeChange(change), error=bool(change.remaining))
        self._showConfigProblems()
        self.refreshAll()
        return change

    # ---- 同期 ----

    @property
    def syncing(self) -> bool:
        return self.sync.syncing

    @property
    def _worker(self) -> SyncWorker | None:
        # テストから、同期のスレッドの終わりを待つために使う
        return self.sync.worker

    def _handleWorkerMessage(self, message: WorkerMessage) -> None:
        # テストから、進捗の表示を確かめるために使う
        self.sync.handleMessage(message)

    @property
    def _fetching(self) -> bool:
        """API から取得しているか(同期か、全員の成績の取得)。同時に行うのは1つだけ。"""
        return self.syncing or self.comparison.busy

    def _setSyncButtons(self, state: str) -> None:
        self.update_button.configure(state=state)
        self.sync_button.configure(state=state)

    def _setFetching(self, fetching: bool) -> None:
        """API から取得している間は、ほかの取得と、設定の変更をできないようにする。

        設定を変えられないのは、始めたときの設定で動いているため。
        """
        state = "disabled" if fetching else "normal"
        self._setSyncButtons(state)
        self.settings_button.configure(state=state)
        self.history_tab.setFetching(fetching)

    def startUpdate(self) -> None:
        """[最新の情報を取得]: 自分の試合一覧の新しい分だけを読む(削除した範囲は取り直さない)。"""
        self.startSync(full=False)

    def startSync(self, full: bool = True) -> None:
        """「同期」(full=True): 自分の試合一覧を直近90日分すべて読み直す(削除した範囲も取り直す)。

        full=False は「最新の情報を取得」(startUpdate)。
        """
        if self.settings_dialog is not None or self._closing or self._fetching:
            return
        if self.sync.start(full=full):
            self._setFetching(True)

    def cancelSync(self) -> None:
        self.sync.cancel()

    def _onSyncFinished(self, text: str, error: bool) -> None:
        if self._closing:
            self._destroy()
            return
        self._setFetching(False)
        self._setStatus(text, error=error)
        # 同期で増えた分を、検索結果などに反映する
        self.refreshAll()

    # ---- 終了 ----

    def onClose(self) -> None:
        """ウィンドウを閉じる。同期中なら、キャンセルして止まるのを待ってから閉じる。

        待っている間にもう一度閉じると、待たずに閉じる(同期のスレッドはプロセスと一緒に終わる。
        DB は1トランザクション単位で保存しているので、途中の分は次の同期で取り直す)。
        """
        if not self.syncing or self._closing:
            self._destroy()
            return
        self._closing = True
        self._setSyncButtons("disabled")
        self.sync.cancelForClose()

    def _destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        logger.info("終了します")
        startLogging(None)
        self.search_tab.cancelPending()
        self.sync.stopPolling()
        self.comparison.stopPolling()
        if self._clock_after_id is not None:
            self.root.after_cancel(self._clock_after_id)
        self.session.close()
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
    try:
        EncounterApp(root)
        root.mainloop()
    except Exception as error:
        logStoppedError(error)
        raise
    return 0
