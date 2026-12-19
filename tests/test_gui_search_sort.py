"""プレイヤー検索のタブの、見出しでの並べ替えのテスト(gui/search_tab.py)。

ウィンドウは隠したまま動かす。データは DB に直接入れる(同期はしない。実際の API は呼ばない)。
名前はすべて偽のもの。Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import tkinter as tk
from tkinter import ttk

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.search_tab import SUMMARY_COLUMNS
from er_encounter_search.gui.widgets import makeTree
from game_data import addGame, player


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
def app(isolated, tk_root):
    """最後に会った日時は Pb、Pa、Pc の新しい順。味方の回数は Pa が2、Pc が1、Pb が0。"""
    application = EncounterApp(tk_root)
    conn = application.conn
    addGame(
        conn,
        1,
        "2026-12-01T21:00:00+09:00",
        participants=[player("Pa", "ally", 2, team=1), player("Pc", "ally", 2, team=1)],
    )
    addGame(conn, 2, "2026-12-02T21:00:00+09:00", participants=[player("Pa", "ally", 2, team=1)])
    addGame(conn, 3, "2026-12-03T21:00:00+09:00", participants=[player("Pb", "enemy", 1, team=2)])
    application.refreshAll()
    tk_root.update()
    return application


def search(app, query: str) -> None:
    app.search_tab.query_var.set(query)
    # 入力の200ms 後に走る検索を、待たずに実行する
    app.search_tab.runSearch()


def nicknames(app) -> list[str]:
    tree = app.search_tab.summary_tree
    return [str(tree.item(iid, "values")[0]) for iid in tree.get_children()]


def headings(app) -> list[str]:
    tree = app.search_tab.summary_tree
    return [str(tree.heading(name, "text")) for name, *_ in SUMMARY_COLUMNS]


def testStartsNewestFirstWithMarks(app):
    # 最初は最後に会った日時の新しい順(今までと同じ並び)。ほかの見出しには並べ替えられる印
    assert headings(app) == ["ニックネーム ⇅", "味方 ⇅", "敵 ⇅", "最後に会った日時 ▼"]
    search(app, "p")
    assert nicknames(app) == ["Pb", "Pa", "Pc"]


def testClickingHeadingsResorts(app):
    search(app, "p")
    sorter = app.search_tab.summary_sorter

    # 見出しのクリックで、すぐに検索し直す
    sorter.toggle("last_met")
    assert nicknames(app) == ["Pc", "Pa", "Pb"]
    assert headings(app)[3] == "最後に会った日時 ▲"

    # 初めてクリックした回数の列は、多い順から
    sorter.toggle("ally")
    assert nicknames(app) == ["Pa", "Pc", "Pb"]
    assert headings(app) == ["ニックネーム ⇅", "味方 ▼", "敵 ⇅", "最後に会った日時 ⇅"]

    # ニックネームは、名前の順から
    sorter.toggle("nickname")
    assert nicknames(app) == ["Pa", "Pb", "Pc"]


def testSortIsKeptWhileTypingAndSelectionStays(app):
    sorter = app.search_tab.summary_sorter
    sorter.toggle("last_met")  # 古い順
    search(app, "p")
    tree = app.search_tab.summary_tree
    tree.selection_set("1")  # Pa
    app.search_tab.onSummarySelect()
    assert app.search_tab.detail_title_var.get().startswith("Pa と同じだった試合")

    # 文字を変えても並べ方はそのまま。選んでいた人は、選んだまま
    search(app, "P")
    assert nicknames(app) == ["Pc", "Pa", "Pb"]
    assert app.search_tab.detail_title_var.get().startswith("Pa と同じだった試合")
    sorter.toggle("ally")
    assert nicknames(app) == ["Pa", "Pc", "Pb"]
    assert tree.item(tree.selection()[0], "values")[0] == "Pa"


def testTableIsNoWiderThanWithoutMarks(app, tk_root):
    # 見出しの印の分は、ニックネームの列から引く(ウィンドウを広げない)
    frame = ttk.Frame(tk_root)
    plain = makeTree(frame, SUMMARY_COLUMNS, row=0, stretch=set())
    expected = sum(int(plain.column(name, "width")) for name, *_ in SUMMARY_COLUMNS)
    tree = app.search_tab.summary_tree
    assert sum(int(tree.column(name, "width")) for name, *_ in SUMMARY_COLUMNS) == expected
