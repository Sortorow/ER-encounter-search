"""複数のアカウントの画面(上段の切り替え、検索のタブ、設定の「アカウント」のタブ)のテスト。

ウィンドウは隠したまま動かす。同期は偽のサーバーで行う(実際の API は呼ばない)。
Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import gc
import time
import tkinter as tk
import weakref
from datetime import datetime
from pathlib import Path
from tkinter import font as tkfont

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.core.accounts import addAccount
from er_encounter_search.gui.app import NO_ACCOUNT_MESSAGE, EncounterApp
from er_encounter_search.gui.search_tab import OPEN_GAME_HINT, SHORT_OPEN_GAME_HINT, SORT_NICKNAME
from er_encounter_search.store import account_repo, db, game_repo
from er_encounter_search.store.sync_lock import SYNC_LOCKED_MESSAGE, acquireSyncLock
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
from game_data import ACCOUNT_ID

SUB_ID = 2
SUB_NICKNAME = "Player01"  # Rank のフィクスチャの試合の参加者の1人
SUB_ONLY_GAME_ID = 5001
NOW = datetime.fromisoformat("2026-12-20T12:00:00+09:00")
SYNC_TIMEOUT_SEC = 10


@pytest.fixture
def tk_root():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass  # テストの中で閉じた


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """設定の保存先とアプリのルートを一時フォルダに差し替える(本物のキーのファイルに触れない)。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(config_module, "getAppRoot", lambda: tmp_path / "app")
    monkeypatch.setenv("ER_API_KEY", "accounts-secret-key")
    return tmp_path


class Harness:
    """画面と偽のサーバー。確認には answer で答え、聞かれた文を asked に残す。"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.server = makeFixtureServer(only_detailed=True)
        self.server.addNickname(SUB_NICKNAME, makeSubAccountRows(SUB_NICKNAME, SUB_ONLY_GAME_ID))
        self.answer = True
        self.asked: list[str] = []
        self.start()

    def start(self) -> None:
        self.app = EncounterApp(
            self.root,
            client_factory=lambda _key, _limiter: makeClient(self.server),
            session_factory=lambda: FakeDownloadServer({L10N_URL_V1: loadL10nSample()}),
            now=lambda: NOW,
            confirm=self._confirm,
        )
        self.root.update()

    def _confirm(self, _title: str, message: str) -> bool:
        self.asked.append(message)
        return self.answer

    def sync(self) -> str:
        """同期を終わりまで進め、状態の欄の文を返す。"""
        self.app.startSync()
        deadline = time.monotonic() + SYNC_TIMEOUT_SEC
        while self.app.syncing:
            assert time.monotonic() < deadline, self.app.status_var.get()
            self.root.update()
            time.sleep(0.01)
        return self.app.status_var.get()

    def openAccounts(self):
        """設定のウィンドウを開き(すぐ隠す)、ウィンドウと「アカウント」の欄を返す。"""
        self.app.openSettings()
        dialog = self.app.settings_dialog
        assert dialog is not None and dialog.accounts is not None
        dialog.window.withdraw()
        return dialog, dialog.accounts

    def switcherShown(self) -> bool:
        return bool(self.app.account_frame.winfo_manager())

    def gameIds(self) -> set[str]:
        self.app.notebook.select(self.app.history_tab.frame)
        self.root.update()
        self.app.history_tab.filter_bar.clearRange()
        self.app.history_tab.refresh()
        return set(self.app.history_tab.game_tree.get_children())

    def detailValues(self, column: str) -> list[str]:
        tree = self.app.search_tab.detail_tree
        return [str(tree.set(iid, column)) for iid in tree.get_children()]


def enterName(section, text: str):
    """開いている名前のウィンドウに名前を入れて、決定する。"""
    dialog = section.name_dialog
    dialog.window.withdraw()
    dialog.name_var.set(text)
    dialog.submit()
    return dialog


def rowsOf(section) -> list[tuple[str, ...]]:
    tree = section.tree
    return [tuple(str(v) for v in tree.item(iid, "values")) for iid in tree.get_children()]


@pytest.fixture
def harness(isolated, tk_root):
    """アカウントを1つも足していない画面。"""
    return Harness(tk_root)


@pytest.fixture
def two(isolated, tk_root):
    """2つのアカウントを同期した画面。"""
    data_dir = config_module.getDataDir()
    data_dir.mkdir(parents=True)
    conn = db.openDb(config_module.getDbPath(data_dir))
    addAccount(conn, FIXTURE_MY_NICKNAME)
    addAccount(conn, SUB_NICKNAME)
    conn.close()
    harness = Harness(tk_root)
    harness.sync()
    return harness


# ---- 上段の切り替え ----


def testSwitcherIsShownOnlyWithTwoAccounts(harness):
    app = harness.app
    assert not harness.switcherShown()
    app._addAccount("MyPlayer")
    assert not harness.switcherShown()
    assert not app.search_tab.only_current_check.winfo_manager()
    assert app.search_tab.open_hint_var.get() == OPEN_GAME_HINT
    app._addAccount("MySub")
    assert harness.switcherShown()
    assert app.search_tab.only_current_check.winfo_manager()
    assert app.search_tab.open_hint_var.get() == SHORT_OPEN_GAME_HINT
    assert app.account_combo["values"] == ("MyPlayer", "MySub")
    assert app.account_var.get() == "MyPlayer"
    # 1つに戻れば、欄も消える
    app._removeAccount(SUB_ID)
    assert not harness.switcherShown()
    assert not app.search_tab.only_current_check.winfo_manager()


def testWindowWidthDoesNotChangeWithTheSecondAccount(harness, tk_root):
    app = harness.app
    app._addAccount("MyPlayer")
    tk_root.update_idletasks()
    before = tk_root.winfo_reqwidth()
    nickname_width = app.search_tab.summary_tree.column(SORT_NICKNAME, "width")
    app._addAccount("MySub")
    tk_root.update_idletasks()
    assert tk_root.winfo_reqwidth() <= before
    app._removeAccount(SUB_ID)
    tk_root.update_idletasks()
    assert tk_root.winfo_reqwidth() == before
    assert app.search_tab.summary_tree.column(SORT_NICKNAME, "width") == nickname_width


def testWindowWidthIsTheSameWhenStartedWithTwoAccounts(two, tk_root):
    app = two.app
    tab = app.search_tab

    def widthAfterRestart() -> int:
        app.search_tab.cancelPending()
        app.session.close()
        for child in tk_root.winfo_children():
            child.destroy()
        two.start()
        tk_root.update_idletasks()
        return tk_root.winfo_reqwidth()

    # 左の表の上に出す文が、狭くした左の表より長いと、起動したときに幅が広がる
    text_font = tkfont.nametofont("TkDefaultFont")
    with_two = widthAfterRestart()
    app = two.app
    tab = app.search_tab
    left_width = tab.summary_tree.master.winfo_reqwidth()
    tab.query_var.set("player")
    tab.character_var.set(tab.characterSuggestions("")[0])
    tab.runSearch()
    assert "回数はそのキャラ" in tab.result_var.get()
    assert text_font.measure(tab.result_var.get()) < left_width
    app._removeAccount(SUB_ID)
    assert with_two <= widthAfterRestart()


def testSwitchingShowsOnlyThatAccountAndIsRemembered(two):
    app = two.app
    mine = two.gameIds()
    assert len(mine) == 2
    app.account_combo.current(1)
    app.onAccountSelect()
    assert app.session.account_id == SUB_ID
    assert two.gameIds() == {str(FIXTURE_RANK_GAME_ID), str(SUB_ONLY_GAME_ID)}
    assert account_repo.loadSelectedAccountId(app.conn) == SUB_ID
    # 閉じて開き直しても、選んだアカウントのまま
    app.search_tab.cancelPending()
    app.session.close()
    two.start()
    assert two.app.account_var.get() == SUB_NICKNAME
    assert two.app.session.account_id == SUB_ID


def testLastSyncFollowsTheAccountAndWarningCoversAll(two):
    app = two.app
    with db.transaction(app.conn):
        for account_id, value in (
            (1, "2026-12-20T10:00:00+09:00"),
            (2, "2026-09-20T10:00:00+09:00"),
        ):
            account_repo.setAccountValue(app.conn, "last_sync_at", value, account_id=account_id)
    app.refreshLastSync()
    assert app.last_sync_var.get() == "最終同期: 2026-12-20 10:00(2時間前)"
    assert str(app.last_sync_label["style"]) == "TLabel"
    # 表示していないアカウントのことも知らせる
    assert app.sync_warning_var.get().startswith(f"{SUB_NICKNAME}: ")
    assert app.sync_warning_label.winfo_manager()
    app.showAccount(SUB_ID)
    assert "2026-09-20" in app.last_sync_var.get()
    assert str(app.last_sync_label["style"]) == "Error.TLabel"


# ---- 検索のタブ ----


def testSearchCoversAllAccountsUnlessLimited(two):
    tab = two.app.search_tab
    tab.query_var.set("Player06")
    tab.runSearch()
    # MyPlayer からは敵、もう1つのアカウントからは味方
    assert tab.summary_tree.item("0", "values")[1:3] == ("1", "1")
    assert two.detailValues("account") == [FIXTURE_MY_NICKNAME, SUB_NICKNAME]
    assert two.detailValues("relation") == ["敵", "味方"]
    assert tab.detail_tree["displaycolumns"][0] == "account"

    tab.only_current_check.invoke()
    assert two.detailValues("account") == [FIXTURE_MY_NICKNAME]
    # アカウントを切り替えると、検索の結果も切り替わる
    two.app.showAccount(SUB_ID)
    assert two.detailValues("account") == [SUB_NICKNAME]


def testCharacterSuggestionsFollowTheAccount(two):
    tab = two.app.search_tab
    everyone = tab.characterSuggestions("")
    tab.only_current_check.invoke()
    mine = tab.characterSuggestions("")
    two.app.showAccount(SUB_ID)
    sub = tab.characterSuggestions("")
    assert set(everyone) == set(mine) | set(sub)
    # 2つ目のアカウントは Rank の1試合だけ、MyPlayer は Normal の試合もある
    assert len(sub) < len(mine)


def testOpeningAnotherAccountsGameSwitchesTheAccount(two):
    app = two.app
    tab = app.search_tab
    tab.query_var.set("Player06")
    tab.runSearch()
    tab.detail_tree.selection_set("1")  # 2つ目のアカウントから見た行
    tab.onDetailActivate()
    two.root.update()
    assert app.session.account_id == SUB_ID
    assert app.account_var.get() == SUB_NICKNAME
    assert app.notebook.select() == str(app.history_tab.frame)
    assert app.history_tab.game_tree.selection() == (str(FIXTURE_RANK_GAME_ID),)
    people = app.history_tab.participant_tree
    rows = [people.item(iid, "values") for iid in people.get_children()]
    assert [row[2] for row in rows if row[1] == "自分"] == [SUB_NICKNAME]


# ---- 設定の「アカウント」のタブ ----


def testFirstAccountIsAddedFromTheSettings(harness):
    harness.app.startSync()
    assert harness.app.status_var.get() == NO_ACCOUNT_MESSAGE
    dialog, section = harness.openAccounts()
    assert [dialog.notebook.tab(tab, "text") for tab in dialog.notebook.tabs()] == [
        "アカウント",
        "基本",
        "データ",
    ]
    assert rowsOf(section) == []
    assert str(section.remove_button["state"]) == str(section.rename_button["state"]) == "disabled"
    section.openAdd()
    enterName(section, f" {FIXTURE_MY_NICKNAME} ")
    assert section.name_dialog is None
    assert rowsOf(section) == [(FIXTURE_MY_NICKNAME, "0", "まだ")]
    assert section.message_var.get() == f"「{FIXTURE_MY_NICKNAME}」を追加しました"
    dialog.close()
    assert "新規 2 件" in harness.sync()


def testUnusableNameKeepsTheNameWindowOpen(two):
    _dialog, section = two.openAccounts()
    section.openAdd()
    name_dialog = enterName(section, SUB_NICKNAME)
    assert name_dialog.error_var.get() == f"「{SUB_NICKNAME}」は、もう一覧にあります"
    assert section.name_dialog is name_dialog
    enterName(section, "")
    assert name_dialog.error_var.get() == "ニックネームを入力してください"
    name_dialog.close()
    assert section.name_dialog is None
    assert len(rowsOf(section)) == 2


def testRenamingUpdatesTheSwitcher(two):
    _dialog, section = two.openAccounts()
    section.select(SUB_ID)
    section.openRename()
    assert section.name_dialog.name_var.get() == SUB_NICKNAME
    enterName(section, "NewName")
    assert [row[:2] for row in rowsOf(section)] == [(FIXTURE_MY_NICKNAME, "2"), ("NewName", "2")]
    assert two.app.account_combo["values"] == (FIXTURE_MY_NICKNAME, "NewName")
    # 名前を変えたアカウントを選んだまま
    assert section.selected().account.account_id == SUB_ID


def testRemovingTheShownAccountShowsTheOther(two):
    app = two.app
    app.showAccount(SUB_ID)
    _dialog, section = two.openAccounts()
    section.select(SUB_ID)
    two.answer = False
    section.removeSelected()
    assert len(rowsOf(section)) == 2
    two.answer = True
    section.removeSelected()
    assert "1 件は、ほかのアカウントも出ていた試合" in two.asked[-1]
    assert [row[0] for row in rowsOf(section)] == [FIXTURE_MY_NICKNAME]
    assert "削除しました" in section.message_var.get()
    assert app.session.account_id == ACCOUNT_ID
    assert not two.switcherShown()
    assert len(two.gameIds()) == 2


def testRemovingAnotherAccountKeepsTheShownOne(two):
    two.app.showAccount(SUB_ID)
    two.app._removeAccount(ACCOUNT_ID)
    assert two.app.session.account_id == SUB_ID
    assert account_repo.loadSelectedAccountId(two.app.conn) == SUB_ID


def testRemovalIsRefusedWhileAnotherProcessSyncs(two):
    _dialog, section = two.openAccounts()
    section.select(SUB_ID)
    with acquireSyncLock(two.app.db_path):
        section.removeSelected()
    assert section.message_var.get() == SYNC_LOCKED_MESSAGE
    assert str(section.message_label["style"]) == "Error.TLabel"
    assert game_repo.countMyGames(two.app.conn, account_id=SUB_ID) == 2


def testDeletingDataUpdatesTheAccountList(two):
    dialog, section = two.openAccounts()
    dialog.deletion_mode_var.set("all")
    dialog.deleteSelected()
    assert [row[1] for row in rowsOf(section)] == ["0", "0"]


@pytest.mark.parametrize("name_window_open", [False, True])
def testClosedAccountWindowsDisappearAtOnce(two, name_window_open):
    # 残ると、後で同期のスレッドで片付けられて、同期が止まることがある
    gc.collect()
    gc.disable()
    try:
        dialog, section = two.openAccounts()
        section.select(SUB_ID)
        section.openRename()
        name_dialog = section.name_dialog
        left = [weakref.ref(item) for item in (dialog, section, name_dialog, name_dialog.name_var)]
        if not name_window_open:
            name_dialog.close()
            del name_dialog
            two.root.update()
            assert [ref() for ref in left[2:]] == [None, None]
        dialog.close()
        name_dialog = None
        del dialog, section
        two.root.update()
        assert [ref() for ref in left] == [None] * 4
    finally:
        gc.enable()


# ---- 同期 ----


def testMissingAccountIsShownAfterSync(two):
    two.app._renameAccount(SUB_ID, "GonePlayer")
    text = two.sync()
    assert "「GonePlayer」は見つかりませんでした" in text
    assert str(two.app.status_label["style"]) == "Error.TLabel"
    # 次の同期で見つかれば、赤字は消える
    two.app._renameAccount(SUB_ID, SUB_NICKNAME)
    assert "見つかりません" not in two.sync()
    assert str(two.app.status_label["style"]) == "TLabel"


def testOldConfigNicknameBecomesTheAccount(isolated, tk_root):
    data_dir: Path = config_module.getDataDir()
    data_dir.mkdir(parents=True)
    config_path = config_module.getConfigPath(data_dir)
    config_path.write_text(f'{{"my_nickname": "{FIXTURE_MY_NICKNAME}"}}', encoding="utf-8")
    harness = Harness(tk_root)
    assert "my_nickname" not in config_path.read_text(encoding="utf-8")
    assert "新規 2 件" in harness.sync()
    # 設定を保存しても、名前は書き戻さない
    dialog, section = harness.openAccounts()
    assert rowsOf(section)[0][0] == FIXTURE_MY_NICKNAME
    dialog.save()
    assert "my_nickname" not in config_path.read_text(encoding="utf-8")
