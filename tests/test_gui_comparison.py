"""1試合の比較の画面(gui/comparison_controller.py、comparison_window.py)のテスト。

偽のサーバーにつなぎ、実際の API は呼ばない。
"""

import gc
import logging
import tkinter as tk
from datetime import timedelta

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.config import AppConfig, getConfigPath, saveConfig
from er_encounter_search.core.data_deletion import DeletionRange
from er_encounter_search.gui.comparison_controller import (
    FETCHED_STATUS,
    FETCHING_STATUS,
    NOT_FOUND_MESSAGE,
)
from er_encounter_search.gui.comparison_window import COLUMNS, NO_SELECTION_MESSAGE
from er_encounter_search.store.sync_lock import SYNC_LOCKED_MESSAGE, acquireSyncLock
from er_encounter_search.time_util import nowDatetime
from fakes import (
    FIXTURE_MY_NICKNAME,
    FIXTURE_NORMAL_GAME_ID,
    FIXTURE_RANK_GAME_ID,
    HookedTransport,
    jsonResponse,
    makeFixtureServer,
    privateTexts,
)
from game_data import addGame
from test_gui_app import SECRET, Gate, Harness

COLUMN_NAMES = [name for name, *_ in COLUMNS]
# 他人の成績だと分かる、偽の値
MARKED_DAMAGE = 7654321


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
    # 前のテストの画面が、次のテストの取得のスレッドで片付けられないように
    gc.collect()


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(config_module, "getAppRoot", lambda: tmp_path / "app")
    monkeypatch.setenv("ER_API_KEY", SECRET)
    saveConfig(AppConfig(legacy_nickname=FIXTURE_MY_NICKNAME), getConfigPath())
    fixture_server = makeFixtureServer(only_detailed=True)
    for index, row in enumerate(fixture_server.game_details[FIXTURE_RANK_GAME_ID]):
        row |= {
            "playerKill": index,
            "damageToPlayer": MARKED_DAMAGE + index,
            "mmrAfter": 8888000 + index,
            "bestWeapon": 1,
            "bestWeaponLevel": 15,
        }
    return fixture_server


def openGame(harness: Harness, game_id: int = FIXTURE_RANK_GAME_ID):
    """同期してから、試合の履歴でその試合を選ぶ。"""
    harness.syncToEnd()
    harness.app.openGameInHistory(game_id)
    harness.root.update()
    harness.server.requests.clear()
    return harness.app.history_tab


def compare(harness: Harness):
    """「全員の成績を見る」を押し、取得が終わるまで待つ。"""
    app = harness.app
    app.history_tab.compare_button.invoke()
    harness.pumpUntil(lambda: not app.comparison.busy)
    if app.comparison.window is not None:
        app.comparison.window.window.withdraw()
        harness.root.update()
    return app.comparison.window


def values(window, column: str) -> list[str]:
    index = COLUMN_NAMES.index(column)
    tree = window.tree
    return [str(tree.item(iid, "values")[index]) for iid in tree.get_children()]


def buttonStates(app) -> set[str]:
    return {
        str(button["state"])
        for button in (
            app.sync_button,
            app.update_button,
            app.settings_button,
            app.history_tab.compare_button,
        )
    }


def testShowsEveryoneWithOneRequest(server, tk_root):
    harness = Harness(tk_root, server)
    openGame(harness)
    window = compare(harness)
    rows = server.game_details[FIXTURE_RANK_GAME_ID]
    assert len(window.tree.get_children()) == len(rows)
    assert harness.app.status_var.get() == FETCHED_STATUS
    assert values(window, "relation").count("自分") == 1
    assert values(window, "rank") == sorted(values(window, "rank"), key=lambda text: int(text[1:]))
    assert "Rank の試合" in str(window.title_label["text"]) and f"{len(rows)} 人" in str(
        window.title_label["text"]
    )
    # RP は出さない
    shown = [str(value) for iid in window.tree.get_children() for value in window.tree.set(iid)]
    assert not any("8,888" in text or "8888" in text for text in shown)

    # もう一度押しても、閉じて開き直しても、取り直さない
    compare(harness)
    window.close()
    assert harness.app.comparison.window is None
    assert compare(harness) is not None
    assert server.requestedGameIds() == [FIXTURE_RANK_GAME_ID]
    # 同期と同じバケットを使う
    assert len({id(limiter) for limiter in harness.rate_limiters}) == 1


def testNothingIsSavedOrLogged(server, tk_root, caplog):
    harness = Harness(tk_root, server)
    openGame(harness)
    before = list(harness.app.conn.iterdump())
    with caplog.at_level(logging.DEBUG):
        compare(harness)
    assert list(harness.app.conn.iterdump()) == before
    assert "全員の成績を取得しました" in caplog.text
    for text in privateTexts(server, SECRET, "76543", "8888"):
        assert text not in caplog.text


def testSortAndCompareBuilds(server, tk_root):
    harness = Harness(tk_root, server)
    openGame(harness)
    window = compare(harness)
    assert str(window.selected_title_label["text"]) == NO_SELECTION_MESSAGE
    assert "Lv15" in window.own_build.get("1.0", "end")
    window.sorter.toggle("damageToPlayer")
    damages = [int(text.replace(",", "")) for text in values(window, "damageToPlayer")]
    assert damages == sorted(damages, reverse=True)

    relations = values(window, "relation")
    keys = window.tree.get_children()
    other = keys[relations.index("敵")]
    window.tree.selection_set(other)
    harness.root.update()
    nickname = window.tree.item(other, "values")[COLUMN_NAMES.index("nickname")]
    assert str(window.selected_title_label["text"]).startswith(str(nickname))
    assert "Lv15" in window.selected_build.get("1.0", "end")
    window.sorter.toggle("playerKill")
    harness.root.update()
    assert window.tree.selection() == (other,)
    # 自分の行を選んだら、右は空にする(左にいつも出ているため)
    window.tree.selection_set(keys[relations.index("自分")])
    harness.root.update()
    assert str(window.selected_title_label["text"]) == NO_SELECTION_MESSAGE


def testTableScrollsSidewaysWhenNarrow(server, tk_root):
    harness = Harness(tk_root, server)
    openGame(harness)
    window = compare(harness)
    tree = window.tree
    widths = [tree.column(name, "width") for name in COLUMN_NAMES]
    window.window.geometry("100x100")  # 決めた最小の大きさになる
    window.window.deiconify()
    harness.pumpUntil(lambda: tree.winfo_width() < sum(widths))
    harness.root.update()
    assert tree.xview()[1] < 1.0
    assert [tree.column(name, "width") for name in COLUMN_NAMES] == widths
    tree.xview_moveto(1)
    assert tree.xview()[1] == pytest.approx(1.0)


def testFetchAndSyncDoNotOverlap(server, tk_root):
    gate = Gate("/v1/games/")
    gate.released.set()
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    openGame(harness)
    app = harness.app
    gate.released.clear()
    app.history_tab.compare_button.invoke()
    assert app.status_var.get() == FETCHING_STATUS
    assert buttonStates(app) == {"disabled"}
    # ボタンのほかから呼んでも、始まらない
    app.startSync()
    app.openSettings()
    assert not app.syncing and app.settings_dialog is None
    gate.released.set()
    harness.pumpUntil(lambda: not app.comparison.busy)
    assert buttonStates(app) == {"normal"}

    # 同期中は、取得を始められない
    app.comparison.clear()
    app.startSync()
    assert str(app.history_tab.compare_button["state"]) == "disabled"
    app.history_tab.onCompare()
    assert not app.comparison.busy
    harness.pumpUntil(lambda: not app.syncing)
    assert buttonStates(app) == {"normal"}


def testFailuresAreExplained(server, tk_root):
    harness = Harness(tk_root, server)
    openGame(harness)
    app = harness.app
    rows = server.game_details.pop(FIXTURE_RANK_GAME_ID)
    assert compare(harness) is None
    assert app.status_var.get().endswith(NOT_FOUND_MESSAGE)
    server.game_details[FIXTURE_RANK_GAME_ID] = [
        row for row in rows if row["nickname"] != FIXTURE_MY_NICKNAME
    ]
    assert compare(harness) is None
    assert "自分の行がありません" in app.status_var.get()
    server.overrides[len(server.requests) + 1] = jsonResponse({}, status_code=403)
    assert compare(harness) is None
    assert "認証エラー" in app.status_var.get() and SECRET not in app.status_var.get()
    # 別の画面が同期している
    with acquireSyncLock(app.db_path):
        assert compare(harness) is None
        assert SYNC_LOCKED_MESSAGE in app.status_var.get()
    # 失敗した後も、ロックは残らず、やり直せる
    server.game_details[FIXTURE_RANK_GAME_ID] = rows
    assert compare(harness) is not None


def testUnfinishedGameIsFetchedAgain(server, tk_root):
    harness = Harness(tk_root, server)
    openGame(harness)
    for row in server.game_details[FIXTURE_RANK_GAME_ID]:
        row["gameRank"] += 1
    window = compare(harness)
    assert "途中" in str(window.title_label["text"])
    compare(harness)
    assert len(server.requestedGameIds()) == 2


def testAnotherGameReusesTheWindow(server, tk_root):
    harness = Harness(tk_root, server)
    openGame(harness)
    window = compare(harness)
    window.tree.selection_set(window.tree.get_children()[0])
    harness.root.update()
    harness.app.openGameInHistory(FIXTURE_NORMAL_GAME_ID)
    harness.root.update()
    assert compare(harness) is window
    assert "Normal の試合" in str(window.title_label["text"])
    assert window.tree.selection() == ()
    assert str(window.selected_title_label["text"]) == NO_SELECTION_MESSAGE


def testDeletionForgetsTheContents(server, tk_root):
    harness = Harness(tk_root, server)
    openGame(harness)
    assert compare(harness) is not None
    harness.app._deleteData(DeletionRange(None))
    assert harness.app.comparison.window is None
    assert harness.app.comparison._cache == {}


def testWindowHasNoTkVariables(server, tk_root):
    # 閉じた後に残ると、取得や同期のスレッドで片付けられて、画面のスレッドを待つことがある
    harness = Harness(tk_root, server)
    openGame(harness)

    def countVariables() -> int:
        gc.collect()
        return sum(isinstance(item, tk.Variable) for item in gc.get_objects())

    before = countVariables()
    assert compare(harness) is not None
    assert countVariables() == before


def testButtonNeedsAComparableGame(server, tk_root):
    harness = Harness(tk_root, server)
    history = harness.app.history_tab
    assert str(history.compare_button["state"]) == "disabled"
    # Cobalt は比較できない
    start = (nowDatetime() - timedelta(days=1)).isoformat(timespec="seconds")
    addGame(harness.app.conn, 5, start, mode=6)
    addGame(harness.app.conn, 6, start, mode=2)
    harness.app.openGameInHistory(5)
    assert str(history.compare_button["state"]) == "disabled"
    harness.app.openGameInHistory(6)
    assert str(history.compare_button["state"]) == "normal"


def testAppCanBeClosedWhileFetching(server, tk_root):
    gate = Gate("/v1/games/")
    gate.released.set()
    harness = Harness(tk_root, server, HookedTransport(server, gate))
    openGame(harness)
    gate.released.clear()
    harness.app.history_tab.compare_button.invoke()
    assert gate.reached.wait(5)
    harness.app.onClose()
    assert harness.app.destroyed
    gate.released.set()
