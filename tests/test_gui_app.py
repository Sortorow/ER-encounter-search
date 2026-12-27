"""画面(gui/app.py)のテスト。ウィンドウは隠したまま動かす。実際の API は呼ばない。

Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import gc
import json
import sys
import threading
import time
import tkinter as tk
import weakref
from collections.abc import Callable
from datetime import datetime, timedelta
from tkinter import ttk
from urllib.parse import urlsplit

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.api.client import TransportResponse
from er_encounter_search.app_log import LOG_FILE_NAME
from er_encounter_search.config import (
    AppConfig,
    getConfigPath,
    getDataDir,
    loadConfig,
    saveConfig,
)
from er_encounter_search.core.my_games_sync import MyGamesProgress
from er_encounter_search.gui.app import NO_ACCOUNT_MESSAGE, EncounterApp
from er_encounter_search.gui.search_tab import (
    EMPTY_QUERY_MESSAGE,
    NAMES_MISSING_MESSAGE,
    NO_DATA_MESSAGE,
    NO_SELECTION_MESSAGE,
)
from er_encounter_search.store import account_repo, db, game_repo
from er_encounter_search.store.sync_lock import (
    SYNC_LOCKED_MESSAGE,
    SyncLockedError,
    acquireSyncLock,
)
from er_encounter_search.time_util import nowDatetime
from fakes import (
    FIXTURE_MY_NICKNAME,
    FIXTURE_RANK_GAME_ID,
    L10N_URL_V1,
    SAMPLE_NAME_COUNTS_TEXT,
    FakeDownloadServer,
    HookedTransport,
    loadL10nSample,
    makeClient,
    makeFixtureServer,
    privateTexts,
)
from game_data import ACCOUNT_ID

SECRET = "gui-secret-key-value"
PUMP_TIMEOUT_SEC = 10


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
    monkeypatch.delenv("ER_API_KEY", raising=False)
    return tmp_path


@pytest.fixture
def configured(isolated, monkeypatch):
    """自分のニックネームとキーを設定した状態。"""
    saveConfig(AppConfig(legacy_nickname=FIXTURE_MY_NICKNAME), getConfigPath())
    monkeypatch.setenv("ER_API_KEY", SECRET)
    return isolated


class Harness:
    """画面と、偽のサーバー・ダウンロード先をまとめたもの。"""

    def __init__(
        self,
        root: tk.Tk,
        server,
        transport=None,
        now_offset=timedelta(hours=2),
        *,
        now=None,
        confirm=None,
    ):
        self.root = root
        self.server = server
        self.downloads = FakeDownloadServer({L10N_URL_V1: loadL10nSample()})
        self.received_keys: list[str] = []
        self.rate_limiters: list = []
        transport = transport if transport is not None else server

        def clientFactory(api_key, rate_limiter):
            self.received_keys.append(api_key)
            self.rate_limiters.append(rate_limiter)
            return makeClient(transport)

        # 最終同期の「○時間前」を確かめるため、画面の時計だけ進める(既定は2時間)
        self.app = EncounterApp(
            root,
            client_factory=clientFactory,
            session_factory=lambda: self.downloads,
            now=now if now is not None else (lambda: nowDatetime() + now_offset),
            confirm=confirm,
        )

    def openSettings(self):
        """設定のウィンドウを開く。テスト中に画面に出ないように、すぐ隠す。"""
        self.app.openSettings()
        dialog = self.app.settings_dialog
        assert dialog is not None
        dialog.window.withdraw()
        return dialog

    def pumpUntil(self, condition: Callable[[], bool]) -> None:
        """条件を満たすまで、Tk のイベント(after の呼び出しなど)を処理する。"""
        deadline = time.monotonic() + PUMP_TIMEOUT_SEC
        while not condition():
            if time.monotonic() > deadline:
                raise AssertionError("時間内に条件を満たしませんでした")
            try:
                self.root.update()
            except tk.TclError:
                # 画面がウィンドウを閉じた
                if condition():
                    return
                raise
            time.sleep(0.01)

    def syncToEnd(self) -> None:
        self.app.startSync()
        assert self.app.syncing
        self.pumpUntil(lambda: not self.app.syncing)

    def search(self, query: str) -> None:
        self.app.search_tab.query_var.set(query)
        # 入力の200ms 後に走る検索を、待たずに実行する
        self.app.search_tab.runSearch()

    def summaryRows(self) -> list[tuple[str, ...]]:
        tree = self.app.search_tab.summary_tree
        return [tuple(str(v) for v in tree.item(iid, "values")) for iid in tree.get_children()]

    def detailRows(self) -> list[tuple[str, ...]]:
        """右の表の行。末尾の「アカウント」の列は除く(アカウントが1つなら画面に出ない)。"""
        tree = self.app.search_tab.detail_tree
        return [tuple(str(v) for v in tree.item(iid, "values"))[:-1] for iid in tree.get_children()]

    def texts(self) -> list[str]:
        app = self.app
        return [
            var.get()
            for var in (
                app.status_var,
                app.search_tab.result_var,
                app.last_sync_var,
                app.search_tab.detail_title_var,
                app.search_tab.names_hint_var,
            )
        ]


def widgetTexts(widget: tk.Misc) -> list[str]:
    """ウィンドウの中のラベルの文字と入力欄の中身を、すべて集める。

    textvariable で文字を出すラベルは、その変数の中身を集める。
    """
    texts = []
    for child in widget.winfo_children():
        if isinstance(child, ttk.Entry):
            texts.append(child.get())
        else:
            try:
                variable = str(child.cget("textvariable"))
                texts.append(str(child.getvar(variable)) if variable else str(child.cget("text")))
            except tk.TclError:
                pass  # text を持たない部品(Frame など)
        texts.extend(widgetTexts(child))
    return texts


def setLastSync(app, days_ago: int) -> None:
    value = (nowDatetime() - timedelta(days=days_ago)).replace(microsecond=0).isoformat()
    with db.transaction(app.conn):
        account_repo.setAccountValue(app.conn, "last_sync_at", value, account_id=ACCOUNT_ID)
    app.refreshLastSync()


class Gate:
    """同期のスレッドを、指定した URL の手前で止めておくための仕掛け。"""

    def __init__(self, url_part: str):
        self.url_part = url_part
        self.reached = threading.Event()
        self.released = threading.Event()

    def __call__(self, url: str) -> None:
        if self.url_part in url and not self.released.is_set():
            self.reached.set()
            assert self.released.wait(PUMP_TIMEOUT_SEC)


def testStartupWithoutDataShowsGuidance(isolated, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    app = harness.app
    assert app.search_tab.result_var.get() == NO_DATA_MESSAGE
    assert app.last_sync_var.get() == "最終同期: まだ同期していません"
    assert app.search_tab.names_hint_var.get() == NAMES_MISSING_MESSAGE
    assert app.search_tab.detail_title_var.get() == NO_SELECTION_MESSAGE
    assert str(app.update_button["state"]) == "normal"
    assert str(app.sync_button["state"]) == "normal"
    assert str(app.cancel_button["state"]) == "disabled"


def testSearchIsInItsOwnTab(isolated, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    app = harness.app
    # 真ん中はタブ(docs/PLAN_STATS.md 2章)。試合の履歴のタブは test_gui_history.py で確かめる
    tabs = app.notebook.tabs()
    assert [app.notebook.tab(tab, "text") for tab in tabs] == [
        "プレイヤー検索",
        "試合の履歴",
        "成績",
        "ランク",
    ]
    assert str(app.search_tab.frame) == tabs[0]
    # 検索欄はタブの中にあり、上段(取得のボタンの並び)にはない
    assert str(app.search_tab.query_entry).startswith(str(app.search_tab.frame))
    top = app.settings_button.master
    assert not any(isinstance(child, ttk.Entry) for child in top.winfo_children())


def testSyncThenSearchShowsGamesWithCharacterNames(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    app = harness.app
    harness.syncToEnd()

    status = app.status_var.get()
    assert status.startswith("同期が終わりました")
    assert "自分の試合: 新規 20 件" in status
    assert "試合詳細: 確定 2 件、保留 0 件、失敗 17 件" in status
    # 名前を取り直したときは、種類ごとの件数を出す
    assert f"名前: 更新しました({SAMPLE_NAME_COUNTS_TEXT})" in status
    assert app.last_sync_var.get().endswith("(2時間前)")
    assert app.search_tab.names_hint_var.get() == ""
    assert str(app.sync_button["state"]) == "normal"
    assert str(app.cancel_button["state"]) == "disabled"
    assert harness.received_keys == [SECRET]

    # 入力欄が空なら、入力を促す
    assert app.search_tab.result_var.get() == EMPTY_QUERY_MESSAGE

    # 1人だけ見つかったときは、その人を選んで試合の一覧を出す
    harness.search("player11")
    assert app.search_tab.result_var.get() == "1 人(bot を除く。完全一致の名前が先頭)"
    assert harness.summaryRows() == [("Player11", "1", "0", "2026-12-08 21:00")]
    assert app.search_tab.detail_title_var.get() == "Player11 と同じだった試合(1 件、新しい順)"
    assert harness.detailRows() == [
        ("2026-12-08 21:00", "Rank", "味方", "テストキャラ88", "#6", "#6", "ソロ")
    ]

    # キーの値は、画面のどこにも出さない
    assert not any(SECRET in text for text in harness.texts())


def testSelectingAnotherPlayerShowsTheirGames(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    harness.syncToEnd()
    harness.search("player0")
    app = harness.app
    assert len(harness.summaryRows()) == 9
    # 複数見つかったときは、選ぶまで試合の一覧を出さない
    assert harness.detailRows() == []
    assert app.search_tab.detail_title_var.get() == NO_SELECTION_MESSAGE

    app.search_tab.summary_tree.selection_set("0")
    harness.pumpUntil(lambda: harness.detailRows() != [])
    nickname = harness.summaryRows()[0][0]
    assert app.search_tab.detail_title_var.get().startswith(f"{nickname} と同じだった試合")

    # 選んだ人が検索結果に残っていれば、選んだままにする
    harness.search(nickname)
    assert harness.detailRows() != []
    assert app.search_tab.detail_title_var.get().startswith(f"{nickname} と同じだった試合")


def testSearchWaitsUntilTypingPauses(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer(only_detailed=True))
    app = harness.app
    calls = []
    app.search_tab.runSearch = lambda: calls.append(app.search_tab.query_var.get())

    for text in ("p", "pl", "pla"):
        app.search_tab.query_var.set(text)
    started = time.monotonic()
    harness.pumpUntil(lambda: time.monotonic() - started > 0.5)
    # 続けて打った3文字に対して、検索は最後の1回だけ
    assert calls == ["pla"]


def testSearchWorksDuringSyncAndCancelStopsIt(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    # 1回目: そのまま最後まで同期する
    gate.released.set()
    harness.syncToEnd()

    # 2回目: 自分の試合一覧を取りに行くところで、同期のスレッドを止めておく
    gate.released.clear()
    gate.reached.clear()
    server.requests.clear()
    app.startSync()
    harness.pumpUntil(gate.reached.is_set)
    harness.pumpUntil(lambda: app.status_var.get().startswith("[2/3]"))
    assert app.syncing

    # 同期中でも、画面は固まらずに検索できる
    harness.search("player11")
    assert harness.summaryRows()[0][0] == "Player11"
    assert harness.detailRows() != []

    app.cancelSync()
    assert app.status_var.get().startswith("キャンセルしています")
    assert str(app.cancel_button["state"]) == "disabled"
    gate.released.set()
    harness.pumpUntil(lambda: not app.syncing)

    assert app.status_var.get().startswith("同期をキャンセルしました")
    # キャンセルしたので、試合詳細は取りに行かない
    assert server.countRequests("/v1/games/") == 0
    assert str(app.sync_button["state"]) == "normal"
    # 続けて同期しても、同じレート制限のバケットを使う(毎秒の上限を超えない)
    assert harness.rate_limiters[0] is harness.rate_limiters[1]


def testNamesHintClearsAsSoonAsNamesAreSaved(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    assert app.search_tab.names_hint_var.get() == NAMES_MISSING_MESSAGE

    app.startSync()
    harness.pumpUntil(gate.reached.is_set)
    # 手順1で名前を保存した後なので、同期の途中でも案内は消える
    harness.pumpUntil(lambda: app.search_tab.names_hint_var.get() == "")
    assert app.syncing

    gate.released.set()
    harness.pumpUntil(lambda: not app.syncing)


def testCloseDuringSyncWaitsForSyncToStop(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    app.startSync()
    harness.pumpUntil(gate.reached.is_set)

    app.onClose()
    assert not app.destroyed
    assert "止まったらウィンドウを閉じます" in app.status_var.get()

    gate.released.set()
    harness.pumpUntil(lambda: app.destroyed)
    assert app.conn is None


def testSecondCloseDoesNotWait(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    app.startSync()
    harness.pumpUntil(gate.reached.is_set)
    worker = app._worker

    db_path = app.db_path
    app.onClose()
    app.onClose()
    assert app.destroyed
    # ウィンドウを閉じても、同期のスレッドが API を呼び終わるまでは、ロックを持ち続ける
    # (閉じてすぐ別の画面で同期を始めると、通信が重なるため)
    with pytest.raises(SyncLockedError):
        acquireSyncLock(db_path)
    # 後片付け: 止めておいた同期のスレッドを終わらせる
    gate.released.set()
    worker.join(PUMP_TIMEOUT_SEC)
    assert not worker.isAlive()
    acquireSyncLock(db_path).release()


@pytest.mark.parametrize(
    ("full", "step_label", "list_requests", "finished"),
    [
        (False, "自分の試合一覧の、新しい分を取得しています", 1, "最新の情報を取得しました"),
        (True, "自分の試合一覧を、直近90日分すべて読み直しています", 2, "同期が終わりました"),
    ],
)
def testUpdateAndSyncButtonsReadMyGamesDifferently(
    configured, tk_root, full, step_label, list_requests, finished
):
    # 一覧は2ページ(20件)。1回目の同期で全部保存済みにしておく
    server = makeFixtureServer()
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    gate.released.set()
    harness.syncToEnd()

    gate.released.clear()
    gate.reached.clear()
    server.requests.clear()
    if full:
        app.startSync()
    else:
        app.startUpdate()
    assert app.status_var.get() == ("同期を始めます" if full else "最新の情報を取得します")
    harness.pumpUntil(gate.reached.is_set)
    harness.pumpUntil(lambda: app.status_var.get().startswith("[2/3]"))
    assert app.status_var.get() == f"[2/3] {step_label}"
    # 同期中は、どちらのボタンも押せない
    assert str(app.update_button["state"]) == "disabled"
    assert str(app.sync_button["state"]) == "disabled"

    gate.released.set()
    harness.pumpUntil(lambda: not app.syncing)
    status = app.status_var.get()
    assert status.startswith(finished)
    assert "自分の試合: 新規 0 件" in status
    assert server.countRequests("/v1/user/games/uid/") == list_requests
    assert str(app.update_button["state"]) == "normal"
    assert str(app.sync_button["state"]) == "normal"


def testCancelledUpdateSaysWhichButtonToPress(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    app.startUpdate()
    harness.pumpUntil(gate.reached.is_set)
    app.cancelSync()
    gate.released.set()
    harness.pumpUntil(lambda: not app.syncing)
    assert app.status_var.get().startswith(
        "最新の情報の取得をキャンセルしました。"
        "もう一度「最新の情報を取得」を押すと、続きから取得します"
    )


def testSyncDoesNotStartWhileAnotherProcessSyncs(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    app = harness.app
    # 別の画面か CLI が同期していることにする
    with acquireSyncLock(app.db_path):
        app.startSync()
        assert not app.syncing
        assert app.status_var.get() == SYNC_LOCKED_MESSAGE
        assert str(app.status_label["style"]) == "Error.TLabel"
        assert str(app.sync_button["state"]) == "normal"
        assert harness.server.requests == []

    # 向こうが終われば同期できる。終わったらロックを外している
    harness.syncToEnd()
    assert app.status_var.get().startswith("同期が終わりました")
    acquireSyncLock(app.db_path).release()


def testSyncHoldsTheLockUntilItEnds(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    app.startSync()
    harness.pumpUntil(gate.reached.is_set)
    with pytest.raises(SyncLockedError):
        acquireSyncLock(app.db_path)

    gate.released.set()
    harness.pumpUntil(lambda: not app.syncing)
    acquireSyncLock(app.db_path).release()


@pytest.mark.parametrize("has_console", [True, False])
def testUnexpectedErrorInCallbackIsShownInStatus(isolated, tk_root, monkeypatch, has_console):
    harness = Harness(tk_root, makeFixtureServer())
    if not has_console:
        # exe(端末なし)では sys.stderr が None になる
        monkeypatch.setattr(sys, "stderr", None)

    def brokenCallback():
        raise RuntimeError("boom")

    tk_root.after(0, brokenCallback)
    harness.pumpUntil(lambda: "予期しないエラー" in harness.app.status_var.get())
    assert harness.app.status_var.get() == "予期しないエラー(RuntimeError): boom"
    assert str(harness.app.status_label["style"]) == "Error.TLabel"


def testSyncWithoutNicknameShowsGuidance(isolated, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    harness.app.startSync()
    assert not harness.app.syncing
    assert harness.app.status_var.get() == NO_ACCOUNT_MESSAGE
    # 画面では CLI のコマンドではなく「設定」を案内する(exe では python -m が使えない)
    assert "「設定」" in NO_ACCOUNT_MESSAGE
    assert "python -m" not in NO_ACCOUNT_MESSAGE
    assert harness.server.requests == []


def testSyncWithoutKeyShowsWhereItLooked(isolated, tk_root):
    saveConfig(AppConfig(legacy_nickname=FIXTURE_MY_NICKNAME), getConfigPath())
    harness = Harness(tk_root, makeFixtureServer())
    harness.app.startSync()
    assert not harness.app.syncing
    assert harness.app.status_var.get().startswith("APIキーが見つかりません")
    assert harness.server.requests == []


def testAuthErrorStopsSyncWithMessage(configured, tk_root):
    server = makeFixtureServer()
    server.overrides[1] = TransportResponse(403, "")
    harness = Harness(tk_root, server)
    harness.syncToEnd()
    assert harness.app.status_var.get().startswith("同期を中断しました。認証エラー: 403")
    assert str(harness.app.sync_button["state"]) == "normal"
    assert server.countRequests("/v1/user/") == 0


def testCharacterNamesFailureIsShownAfterSync(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer(only_detailed=True))
    harness.downloads.files.clear()  # ダウンロード先が 404 を返す
    harness.syncToEnd()
    status = harness.app.status_var.get()
    assert status.startswith("同期が終わりました")
    assert "名前(キャラクター、アイテムなど)を取得できませんでした" in status
    assert harness.app.search_tab.names_hint_var.get() == NAMES_MISSING_MESSAGE

    # 名前がないキャラクターは、番号で表示する
    harness.search("player11")
    assert harness.detailRows()[0][3] == "88"


# ---- 設定画面(A4-2) ----


def makeServerWithBot():
    """Rank の試合の Player01 を bot にした偽のサーバー。"""
    server = makeFixtureServer(only_detailed=True)
    for row in server.game_details[FIXTURE_RANK_GAME_ID]:
        if row["nickname"] == "Player01":
            row.update(mlbot=True, isMLBot=True, botLevel=80, preMade=0)
    return server


def testSettingsShowWhereTheKeyIsButNeverItsValue(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    dialog = harness.openSettings()

    texts = widgetTexts(dialog.window)
    assert "見つかりました(環境変数 ER_API_KEY)" in texts
    # 保存先のフォルダ(設定ファイルと DB を置く)
    assert str(getDataDir()) in texts
    assert "設定ファイル(config.json)、DB(encounters.db)、ログを置くフォルダです" in texts
    assert not any(SECRET in text for text in texts)
    # 今の設定が入っている
    assert dialog.accounts.tree.item("1", "values")[0] == FIXTURE_MY_NICKNAME
    assert dialog.fields["rate_per_sec"].get() == "1"
    assert dialog.fields["target_modes"].get() == {2, 3}
    assert dialog.fields["exclude_bots"].get() is True

    dialog.close()
    assert harness.app.settings_dialog is None


def testSavingSettingsWritesConfigAndRerunsSearch(configured, tk_root):
    harness = Harness(tk_root, makeServerWithBot())
    app = harness.app
    harness.syncToEnd()
    harness.search("Player01")
    assert app.search_tab.result_var.get() == "見つかりませんでした(bot を除く)"

    dialog = harness.openSettings()
    dialog.fields["exclude_bots"].set(False)
    dialog.fields["rate_per_sec"].set("0.5")
    dialog.save()

    assert dialog.closed
    assert app.settings_dialog is None
    assert app.status_var.get() == "設定を保存しました"
    saved = loadConfig(getConfigPath())
    assert (saved.exclude_bots, saved.rate_per_sec) == (False, 0.5)
    # 前の版の設定ファイルにあった名前は、アカウントに移したので残らない
    assert saved.legacy_nickname is None
    # bot を含めるようにしたので、検索をやり直して見つかる
    assert app.search_tab.result_var.get().startswith("1 人(bot を含む")
    assert harness.detailRows()[0][6] == "-"  # bot の参加形態


def testInvalidSettingsAreNotSaved(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    dialog = harness.openSettings()
    dialog.fields["rate_per_sec"].set("10")
    dialog.save()

    assert "0.1〜1 で入力してください" in dialog.error_var.get()
    assert not dialog.closed
    assert loadConfig(getConfigPath()).rate_per_sec == 1.0
    dialog.close()


def testAccountAddedInSettingsIsUsedBySync(isolated, monkeypatch, tk_root):
    monkeypatch.setenv("ER_API_KEY", SECRET)
    harness = Harness(tk_root, makeFixtureServer(only_detailed=True))
    dialog = harness.openSettings()
    assert dialog.accounts.tree.get_children() == ()
    dialog.accounts.openAdd()
    dialog.accounts.name_dialog.name_var.set(f" {FIXTURE_MY_NICKNAME} ")
    dialog.accounts.name_dialog.submit()
    dialog.close()

    harness.syncToEnd()
    assert harness.app.status_var.get().startswith("同期が終わりました")
    assert harness.server.countRequests("/v1/user/nickname") == 1


def testSettingsCannotBeOpenedDuringSync(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    gate = Gate("/v1/user/games/uid/")
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    app = harness.app
    app.startSync()
    harness.pumpUntil(gate.reached.is_set)

    assert str(app.settings_button["state"]) == "disabled"
    app.openSettings()
    assert app.settings_dialog is None

    gate.released.set()
    harness.pumpUntil(lambda: not app.syncing)
    assert str(app.settings_button["state"]) == "normal"


def testSyncDoesNotStartWhileSettingsAreOpen(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    dialog = harness.openSettings()
    harness.app.startSync()
    assert not harness.app.syncing
    assert harness.server.requests == []
    dialog.close()


# ---- ライセンスの画面(設定画面の [ライセンス...]) ----


def openLicenses(dialog):
    """ライセンスの画面を開く。テスト中に画面に出ないように、すぐ隠す。"""
    dialog.openLicenses()
    licenses = dialog.license_dialog
    assert licenses is not None
    licenses.window.withdraw()
    return licenses


def testSettingsOpenLicensesOnlyOnce(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    dialog = harness.openSettings()
    assert "ライセンス..." in widgetTexts(dialog.window)

    licenses = openLicenses(dialog)
    assert licenses.shownText().startswith("ER-encounter-search\nライセンス: MIT License\n")
    # もう開いていれば、2つ目は開かない
    dialog.openLicenses()
    assert dialog.license_dialog is licenses
    assert [w for w in dialog.window.winfo_children() if isinstance(w, tk.Toplevel)] == [
        licenses.window
    ]


def testClosingLicensesReturnsGrabToSettings(configured, tk_root, monkeypatch):
    harness = Harness(tk_root, makeFixtureServer())
    dialog = harness.openSettings()
    licenses = openLicenses(dialog)
    grabbed: list[bool] = []
    monkeypatch.setattr(dialog._grab, "start", lambda: grabbed.append(True))

    licenses.close()
    assert dialog.license_dialog is None
    assert grabbed == [True]
    assert not dialog.closed
    # 閉じた後は、また開ける
    assert openLicenses(dialog) is not licenses
    dialog.close()


def testClosingSettingsAlsoClosesLicenses(configured, tk_root, monkeypatch):
    harness = Harness(tk_root, makeFixtureServer())
    dialog = harness.openSettings()
    licenses = openLicenses(dialog)
    grabbed: list[bool] = []
    monkeypatch.setattr(dialog._grab, "start", lambda: grabbed.append(True))

    dialog.close()
    assert licenses.closed
    assert harness.app.settings_dialog is None
    # 閉じる設定画面には、grab を戻さない
    assert grabbed == []


# ---- 最終同期から80日を超えたときの警告(A4-2) ----


@pytest.mark.parametrize(("days_ago", "warned"), [(79, False), (81, True), (95, True)])
def testStaleSyncWarning(configured, tk_root, days_ago, warned):
    # 画面の時計は2時間進めてあるので、79日前は「79日と2時間」で、まだ80日を超えていない
    harness = Harness(tk_root, makeFixtureServer())
    app = harness.app
    setLastSync(app, days_ago)

    assert app.last_sync_var.get().endswith(f"({days_ago}日前)")
    if warned:
        assert app.sync_warning_var.get().endswith("早めに最新の情報を取得してください")
        assert str(app.last_sync_label.cget("style")) == "Error.TLabel"
        assert app.sync_warning_label.winfo_manager() == "grid"
    else:
        assert app.sync_warning_var.get() == ""
        assert str(app.last_sync_label.cget("style")) == "TLabel"
        assert app.sync_warning_label.winfo_manager() == ""


def testStaleSyncWarningDisappearsAfterSync(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer(only_detailed=True))
    app = harness.app
    setLastSync(app, 85)
    assert app.sync_warning_var.get() != ""

    harness.syncToEnd()
    assert app.sync_warning_var.get() == ""
    assert app.last_sync_var.get().endswith("(2時間前)")


# ---- データの削除(設定のウィンドウ) ----

# フィクスチャの試合は 2026-12-08〜13。「今」を固定して、日数の範囲が日付で変わらないようにする
FIXED_NOW = datetime.fromisoformat("2026-12-15T12:00:00+09:00")


class ConfirmRecorder:
    """削除の確認のダイアログの代わり。聞かれた文を記録し、決めておいた答えを返す。"""

    def __init__(self, answer: bool):
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    def __call__(self, title: str, message: str) -> bool:
        self.asked.append((title, message))
        return self.answer


def syncedHarness(tk_root, confirm: ConfirmRecorder) -> Harness:
    harness = Harness(tk_root, makeFixtureServer(), now=lambda: FIXED_NOW, confirm=confirm)
    harness.syncToEnd()
    harness.search("player11")
    assert harness.summaryRows()[0][0] == "Player11"
    return harness


def testSettingsShowWhatWouldBeDeleted(configured, tk_root):
    harness = syncedHarness(tk_root, ConfirmRecorder(False))
    dialog = harness.openSettings()

    # 初期値は「365日より前」。フィクスチャの試合は新しいので、対象はない
    assert dialog.deletion_mode_var.get() == "older"
    assert dialog.deletion_days_var.get() == "365"
    assert dialog.deletion_target_var.get() == (
        "対象: 2025-12-15 12:00 より前の試合 0 件(参加者 延べ 0 人)"
    )
    assert str(dialog.delete_button["state"]) == "disabled"

    # 5日より前は、12-07 の Rank の3試合(詳細があるのは1試合で、参加者は23人)
    dialog.deletion_days_var.set("5")
    assert dialog.deletion_target_var.get() == (
        "対象: 2026-12-10 12:00 より前の試合 3 件(参加者 延べ 23 人)"
    )
    assert str(dialog.delete_button["state"]) == "normal"

    dialog.deletion_mode_var.set("all")
    assert dialog.deletion_target_var.get() == "対象: すべての試合 20 件(参加者 延べ 43 人)"

    # 不正な日数は、その場で知らせて、削除できなくする
    dialog.deletion_mode_var.set("older")
    dialog.deletion_days_var.set("abc")
    assert dialog.deletion_target_var.get() == "日数は1以上の整数で入力してください"
    assert str(dialog.deletion_target_label["style"]) == "Error.TLabel"
    assert str(dialog.delete_button["state"]) == "disabled"
    dialog.close()


def testDeleteFromSettingsAsksFirstThenDeletes(configured, tk_root):
    confirm = ConfirmRecorder(False)
    harness = syncedHarness(tk_root, confirm)
    app = harness.app
    dialog = harness.openSettings()
    dialog.deletion_mode_var.set("all")

    # [いいえ] なら何も消さない
    dialog.deleteSelected()
    title, message = confirm.asked[0]
    assert title == "データの削除"
    assert message.startswith(
        "すべての試合 20 件(参加者 延べ 43 人)を削除します。"
        "試合ごとの自分の成績も消えます。元に戻せません。"
    )
    assert "「最新の情報を取得」では、削除した試合は取り直しません。" in message
    assert game_repo.countMyGames(app.conn, account_id=ACCOUNT_ID) == 20

    # [はい] なら消して、画面の検索結果からも消える
    confirm.answer = True
    dialog.deleteSelected()
    deleted = "試合 20 件と、その参加者 延べ 43 人を削除しました"
    assert dialog.deletion_message_var.get() == deleted
    assert dialog.deletion_target_var.get() == "対象: すべての試合 0 件(参加者 延べ 0 人)"
    assert str(dialog.delete_button["state"]) == "disabled"
    assert game_repo.countMyGames(app.conn, account_id=ACCOUNT_ID) == 0
    assert app.status_var.get() == deleted
    assert app.search_tab.result_var.get() == NO_DATA_MESSAGE
    assert harness.summaryRows() == []
    assert harness.detailRows() == []
    # 削除はロックを取って行い、終わったら外している
    acquireSyncLock(app.db_path).release()
    # 設定のウィンドウは開いたまま(設定の保存とは別の操作)
    assert not dialog.closed
    dialog.close()


def testDeleteRefusesWhileAnotherProcessSyncs(configured, tk_root):
    harness = syncedHarness(tk_root, ConfirmRecorder(True))
    dialog = harness.openSettings()
    dialog.deletion_mode_var.set("all")
    with acquireSyncLock(harness.app.db_path):
        dialog.deleteSelected()
    assert dialog.deletion_message_var.get() == SYNC_LOCKED_MESSAGE
    assert str(dialog.deletion_message_label["style"]) == "Error.TLabel"
    assert game_repo.countMyGames(harness.app.conn, account_id=ACCOUNT_ID) == 20
    dialog.close()


@pytest.mark.parametrize("use_default_dialogs", [False, True])
def testClosedSettingsDisappearAtOnce(configured, tk_root, use_default_dialogs):
    # 残ると、後で同期のスレッドで片付けられて、Tk の変数の片付けで同期が止まることがある
    harness = syncedHarness(tk_root, ConfirmRecorder(False))
    if use_default_dialogs:
        # 実際のアプリと同じく、確認やフォルダのダイアログを差し替えない
        harness.app._confirm = harness.app._choose_dir = harness.app._open_folder = None
    gc.collect()
    gc.disable()
    try:
        dialog = harness.openSettings()
        dialog.openLicenses()
        left = [weakref.ref(dialog), weakref.ref(dialog.deletion_days_var)]
        left.append(weakref.ref(dialog.data_dir_var))
        dialog.close()
        del dialog
        tk_root.update()
        assert [ref() for ref in left] == [None, None, None]
    finally:
        gc.enable()


def testEnterInDaysEntryDoesNotSaveSettings(configured, tk_root):
    # 隠したウィンドウにはキーの入力を送れないので、Enter に結び付けた処理を確かめる
    harness = syncedHarness(tk_root, ConfirmRecorder(False))
    dialog = harness.openSettings()
    script = dialog.deletion_days_entry.bind("<Return>")
    assert "_onDaysReturn" in script
    # tkinter は、処理が "break" を返したら、ウィンドウの Enter(保存)に渡さないようにする
    assert "break" in script

    dialog.deletion_days_var.set("5")
    assert dialog._onDaysReturn(None) == "break"
    assert not dialog.closed
    assert dialog.deletion_target_var.get().startswith("対象: 2026-12-10 12:00 より前の試合 3 件")
    dialog.close()


def forgetOwnStats(conn) -> None:
    """成績を保存する前の版で同期した DB と同じ状態にする。"""
    with db.transaction(conn):
        conn.execute("DELETE FROM account_game_stats")
        account_repo.setAccountValue(conn, "list_read_version", None, account_id=ACCOUNT_ID)


def testUpdateReportsOwnStatsFilledIntoExistingGames(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    app = harness.app
    harness.syncToEnd()
    assert "成績を埋めた" not in app.status_var.get()  # 新しい試合だけのときは出さない
    forgetOwnStats(app.conn)

    app.startUpdate()
    harness.pumpUntil(lambda: not app.syncing)
    status = app.status_var.get()
    assert status.startswith("最新の情報を取得しました")
    assert "自分の試合: 新規 0 件" in status
    assert "成績を埋めた試合: 20 件" in status
    assert game_repo.countMyGameStats(app.conn) == 20


def testMyGamesProgressShowsFilledStats(configured, tk_root):
    app = Harness(tk_root, makeFixtureServer()).app
    app._handleWorkerMessage(MyGamesProgress(pages_read=2, rows_read=20, new_count=1))
    assert app.status_var.get() == "[2/3] 自分の試合一覧: 2 ページ目まで読みました(新規 1 件)"
    app._handleWorkerMessage(
        MyGamesProgress(pages_read=2, rows_read=20, new_count=1, stats_filled=19)
    )
    assert app.status_var.get() == (
        "[2/3] 自分の試合一覧: 2 ページ目まで読みました(新規 1 件、成績を埋めた試合 19 件)"
    )


def testUnchangedNamesAreNotReported(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())
    app = harness.app
    harness.syncToEnd()
    harness.syncToEnd()
    # 2回目は言語データの URL が同じなので、名前は変わらない。そのときは何も出さない
    assert "名前" not in app.status_var.get()


def testTacticalNamesFailureIsReportedUntilFixed(configured, tk_root):
    server = makeFixtureServer()
    server.game_data.clear()  # 戦術スキルの表がない
    harness = Harness(tk_root, server)
    app = harness.app
    harness.syncToEnd()
    assert "戦術スキルの名前は更新できませんでした" in app.status_var.get()
    # 名前は変わらなくても、戦術スキルの取り直しに失敗したことは、毎回知らせる
    harness.syncToEnd()
    assert "名前: 変更なし(" in app.status_var.get()
    assert "戦術スキルの名前は更新できませんでした" in app.status_var.get()
    # 表が戻ると、戦術スキルの名前だけを埋め、取り直したことを知らせる
    server.game_data.update(makeFixtureServer().game_data)
    harness.syncToEnd()
    assert f"名前: 更新しました({SAMPLE_NAME_COUNTS_TEXT})" in app.status_var.get()
    harness.syncToEnd()
    assert "名前" not in app.status_var.get()


def testSeasonAndRankFailuresAreReportedAtTheEnd(configured, tk_root):
    server = makeFixtureServer(only_detailed=True)
    harness = Harness(tk_root, server)
    harness.syncToEnd()
    status = harness.app.status_var.get()
    assert "シーズン" not in status and "順位" not in status
    del server.game_data["Season"]
    server.ranks[FIXTURE_MY_NICKNAME] = {"mmr": None, "rank": None}
    harness.syncToEnd()
    status = harness.app.status_var.get()
    assert "同期が終わりました" in status
    assert "シーズンの期間を取得できませんでした(" in status
    assert f"「{FIXTURE_MY_NICKNAME}」の順位を記録できませんでした(" in status


# ---- API の仕様変更への備え(docs/PLAN_REFACTORING.md の R1) ----


def makeChangedServer():
    """一覧の1件と、詳細の1人の行が読めず、知らないキーが増えた偽のサーバー。"""
    server = makeFixtureServer(only_detailed=True)
    rows = server.games_by_nickname[FIXTURE_MY_NICKNAME]
    unreadable = {**rows[0], "gameId": 9999, "newModeInfo": {"x": "SecretName"}}
    del unreadable["teamNumber"]
    rows.insert(0, unreadable)
    detail = server.game_details[1003]
    next(row for row in detail if row["nickname"] == "Player01")["nickname"] = ""
    return server


def testUnreadableRowsAreReportedInTheStatus(configured, tk_root):
    harness = Harness(tk_root, makeChangedServer())
    harness.syncToEnd()
    status = harness.app.status_var.get()
    assert status.startswith("同期が終わりました")
    assert "自分の試合: 新規 2 件" in status
    assert "試合 1 件と、参加者 延べ 1 人は、応答の形が想定外で読めませんでした" in status


def testSettingsShowUnknownFieldsOnlyWhenThereAreSome(configured, tk_root):
    harness = Harness(tk_root, makeChangedServer())
    dialog = harness.openSettings()
    assert dialog.unknown_fields_label is None
    dialog.close()

    harness.syncToEnd()
    dialog = harness.openSettings()
    text = dialog.unknown_fields_label.cget("text")
    assert text == "1 件: newModeInfo(辞書)"
    dialog.close()


# ---- 設定ファイルの不正な項目(PLAN_REFACTORING.md の R2-1) ----


def testInvalidItemDoesNotBlockTheAppAndIsFixedBySaving(configured, tk_root):
    # 前は、1項目が不正なだけで起動できず、[設定] も押せなかった
    getConfigPath().write_text(
        json.dumps({"my_nickname": FIXTURE_MY_NICKNAME, "rate_per_sec": "fast", "future": 1}),
        encoding="utf-8",
    )
    harness = Harness(tk_root, makeFixtureServer(only_detailed=True))
    app = harness.app
    problem = "設定ファイルの rate_per_sec は、正の数にしてください。今は既定値の 1 を使っています"
    assert app.status_var.get() == f"{problem}。「設定」で保存し直すと直ります"
    assert str(app.status_label["style"]) == "Error.TLabel"

    # 既定値で同期できる。結果にも、不正な項目があることを出す
    harness.syncToEnd()
    assert app.status_var.get().startswith("同期が終わりました")
    assert problem in app.status_var.get()

    dialog = harness.openSettings()
    assert dialog.error_var.get() == problem
    assert dialog.fields["rate_per_sec"].get() == "1"
    dialog.save()
    assert app.status_var.get() == "設定を保存しました"
    assert loadConfig(getConfigPath()).problems == ()
    assert json.loads(getConfigPath().read_text(encoding="utf-8"))["future"] == 1


def testBrokenConfigFileStartsWithDefaultsAndIsKept(configured, tk_root):
    getConfigPath().write_text('{"my_nickname": "MyPl', encoding="utf-8")
    harness = Harness(tk_root, makeFixtureServer())
    assert "JSON として読めない" in harness.app.status_var.get()
    dialog = harness.openSettings()
    dialog.save()
    assert loadConfig(getConfigPath()) == AppConfig()
    broken = getConfigPath().with_name("config.json.broken")
    assert broken.read_text(encoding="utf-8") == '{"my_nickname": "MyPl'


# ---- ログ(PLAN_REFACTORING.md の R2-4) ----


def readLog() -> str:
    return (getDataDir() / LOG_FILE_NAME).read_text(encoding="utf-8")


def testLogHasTheSyncStepsButNoPrivateTexts(configured, tk_root):
    server = makeFixtureServer()
    # 参加者の1人と、試合一覧の1件を、想定外の形にする
    detail_rows = server.game_details[FIXTURE_RANK_GAME_ID]
    other_row = next(row for row in detail_rows if row["nickname"] != FIXTURE_MY_NICKNAME)
    other_row["teamNumber"] = "SecretTeamName"
    server.games_by_nickname[FIXTURE_MY_NICKNAME][2]["startDtm"] = "SecretStartDtm"
    harness = Harness(tk_root, server)
    harness.syncToEnd()
    harness.app.onClose()

    text = readLog()
    for expected in (
        "起動しました: 画面(ソース)",
        "設定: rate_per_sec=1、",
        "同期を始めます: 全体、対象モード [2, 3]",
        "試合一覧の 1 ページ目で、1 件を読めませんでした: startDtm を日時として読めません",
        f"試合 {FIXTURE_RANK_GAME_ID} の参加者 1 人を読めませんでした: teamNumber が整数では",
        "の詳細がありません(404)",
        "同期を終えました",
        "終了します",
    ):
        assert expected in text, expected
    private = privateTexts(server, SECRET, "SecretTeamName", "SecretStartDtm", str(configured))
    assert len(private) > 20
    assert [value for value in private if value in text] == []


@pytest.mark.parametrize("path", ["/v1/user/nickname", "/v1/user/games/uid/", "/v1/games/"])
@pytest.mark.parametrize("kind", ["unexpected", "server_error"])
def testLogOfFailedSyncHasNoPrivateTexts(configured, tk_root, path, kind):
    server = makeFixtureServer()

    class BrokenTransport:
        def get(self, url, headers, timeout):
            if urlsplit(url).path.startswith(path):
                if kind == "unexpected":
                    # 想定外の例外。文に何が入っているか分からない
                    raise RuntimeError(f"{url} {headers} Player01")
                return TransportResponse(500, f"{url} {headers} Player01")
            return server.get(url, headers, timeout)

    harness = Harness(tk_root, server, BrokenTransport())
    harness.syncToEnd()
    assert "中断しました" in harness.app.status_var.get()

    text = readLog()
    if kind == "unexpected":
        assert "ERROR core.sync_all: 想定外のエラーで止まりました\n  RuntimeError\n" in text
        # 起きた場所は分かる
        assert "    er_encounter_search/api/client.py:" in text
    else:
        assert (
            "WARNING core.sync_all: 処理を中断しました\n  ApiError: 想定外の応答(HTTP 500" in text
        )
    private = privateTexts(server, SECRET, str(configured))
    assert [value for value in private if value in text] == []


def testCallbackErrorIsLoggedWithoutItsMessage(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer())

    def brokenCallback():
        raise RuntimeError("SecretPlayerName")

    tk_root.after(0, brokenCallback)
    harness.pumpUntil(lambda: "予期しないエラー" in harness.app.status_var.get())
    text = readLog()
    assert "ERROR gui.app: 画面の処理で想定外のエラーが起きました\n  RuntimeError\n" in text
    assert "brokenCallback" in text
    assert "SecretPlayerName" not in text


def testLogCanBeTurnedOff(configured, tk_root):
    harness = Harness(tk_root, makeFixtureServer(only_detailed=True))
    dialog = harness.openSettings()
    dialog.fields["write_log"].set(False)
    dialog.save()
    text = readLog()
    assert text.endswith("設定を保存しました。変えた項目: write_log\n")
    harness.syncToEnd()
    harness.app.onClose()
    assert readLog() == text


def testSyncEndsEvenIfShowingProgressFails(configured, tk_root, monkeypatch):
    """進捗の表示で例外が起きても、画面が「同期中」のまま残らない。"""
    harness = Harness(tk_root, makeFixtureServer(only_detailed=True))
    app = harness.app

    def fail():
        raise RuntimeError("表示の失敗")

    monkeypatch.setattr(app.sync, "_on_names_ready", fail)
    harness.syncToEnd()
    assert app.status_var.get().startswith("同期が終わりました")
    assert str(app.sync_button.cget("state")) == "normal"
    assert "ERROR gui.app: 画面の処理で想定外のエラーが起きました" in readLog()
