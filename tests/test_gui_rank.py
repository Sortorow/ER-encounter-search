"""ランクのタブ(gui/rank_tab.py)のテスト。偽の値だけを使う。"""

import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.gui import rp_chart
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.rank_tab import (
    NO_GAMES_MESSAGE,
    NO_RANK_GAMES_MESSAGE,
    NO_RP_MESSAGE,
)
from game_data import addGame
from test_rp_history import rpStats

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=JST)


@pytest.fixture
def tk_root():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    # 幅を比べるので、日本語版の Windows の既定のフォントに揃える(GitHub Actions は英語版)
    for font_name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont"):
        tkfont.nametofont(font_name, root).configure(family="Yu Gothic UI")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass  # テストの中で閉じた


@pytest.fixture
def app(tmp_path, monkeypatch, tk_root):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(config_module, "getAppRoot", lambda: tmp_path / "app")
    monkeypatch.delenv("ER_API_KEY", raising=False)
    app = EncounterApp(tk_root, now=lambda: NOW)
    tk_root.deiconify()
    tk_root.update()
    return app


def addRank(app, game_id: int, days: int, before: int, in_game: int, **options):
    start = (NOW - timedelta(days=days)).isoformat()
    addGame(app.conn, game_id, start, mode=3, own_stats=rpStats(before, in_game), **options)


def addSampleGames(app):
    addRank(app, 1, 40, 2500, 54)
    addRank(app, 2, 12, 3000, 54)  # → 3030。1とはつながらない
    addRank(app, 3, 2, 3030, 4)  # → 3010。10日空き
    addRank(app, 4, 1, 3010, 74)  # → 3060
    addGame(app.conn, 5, (NOW - timedelta(days=1)).isoformat(), mode=2, own_stats={"mmrAfter": 1})


def openRank(app):
    app.notebook.select(app.rank_tab.frame)
    app.root.update()
    return app.rank_tab


def shownIds(tab) -> list[str]:
    return list(tab.tree.get_children())


def chartTexts(tab) -> list[str]:
    canvas = tab.chart.canvas
    return [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]


def testShowsSummaryTableAndChart(app):
    addSampleGames(app)
    tab = openRank(app)
    assert shownIds(tab) == ["4", "3", "2", "1"]
    assert tab.tree.item("4", "values")[2:] == ("#4", "+74", "-24", "+50", "3,060")
    assert tab.count_var.get() == "4 試合"
    assert tab.info_var.get() == (
        "最新の RP 3,060    この期間の増減 +90    最高 3,060    最低 2,530"
    )
    texts = chartTexts(tab)
    assert "10日" in texts and "28日" in texts
    canvas = tab.chart.canvas
    # つながる2〜4だけが線。1は点だけ
    lines = [
        i
        for i in canvas.find_all()
        if canvas.type(i) == "line" and canvas.itemcget(i, "fill") == rp_chart.LINE_COLOR
    ]
    assert [len(canvas.coords(i)) for i in lines] == [6]


def testPeriodAndSortOrder(app):
    addSampleGames(app)
    tab = openRank(app)
    tab.period_var.set("直近30日")
    tab.refresh()
    assert shownIds(tab) == ["4", "3", "2"]
    tab.sorter.toggle("gain")
    assert shownIds(tab) == ["4", "2", "3"]


def testChartAndTableSelectTheSameGame(app):
    addSampleGames(app)
    tab = openRank(app)
    canvas = tab.chart.canvas
    x, y = tab.chart._positions[1]
    tab.chart.onClick(SimpleNamespace(x=x + 3, y=y))
    app.root.update()
    assert tab.tree.selection() == ("2",)
    assert len(canvas.find_withtag(rp_chart.TAG_SELECTED)) == 1

    tab.tree.selection_set("4")
    app.root.update()
    left, _top, right, _bottom = canvas.coords(rp_chart.TAG_SELECTED)
    assert (left + right) / 2 == pytest.approx(tab.chart._positions[3][0])

    # 読み直しても選んだまま。期間の外に出たら、選択を外す
    tab.refresh()
    assert tab.tree.selection() == ("4",)
    tab.tree.selection_set("1")
    app.root.update()
    tab.period_var.set("直近7日")
    tab.refresh()
    app.root.update()
    assert tab.tree.selection() == () and not canvas.find_withtag(rp_chart.TAG_SELECTED)


def testHoverShowsTheGameInsideTheChart(app):
    addSampleGames(app)
    tab = openRank(app)
    canvas = tab.chart.canvas
    for index in (0, 3):  # 端でも、はみ出さない
        x, y = tab.chart._positions[index]
        tab.chart.onHover(SimpleNamespace(x=x, y=y))
        x1, y1, x2, y2 = canvas.bbox(rp_chart.TAG_HOVER)
        assert x1 >= -2 and y1 >= -2
        assert x2 <= canvas.winfo_width() + 2 and y2 <= canvas.winfo_height() + 2
    assert any("RP 3,060(+50)" in text for text in chartTexts(tab))


def testDoubleClickOpensOwnStatsInHistory(app):
    addSampleGames(app)
    tab = openRank(app)
    tab.selectGame(1)
    app.root.update()
    tab.onGameActivate()
    app.root.update()
    history = app.history_tab
    assert app.notebook.select() == str(history.frame)
    assert history.game_tree.selection() == ("1",)
    assert history.detail_notebook.select() == str(history.own_stats_page)


def testMessagesWhenThereIsNothingToDraw(app):
    tab = openRank(app)
    assert chartTexts(tab) == [NO_GAMES_MESSAGE]
    addGame(app.conn, 1, (NOW - timedelta(days=1)).isoformat(), mode=2)
    tab.refresh()
    assert chartTexts(tab) == [NO_RANK_GAMES_MESSAGE]
    addGame(app.conn, 2, (NOW - timedelta(days=1)).isoformat(), mode=3)
    tab.refresh()
    assert chartTexts(tab) == [NO_RP_MESSAGE]
    assert tab.info_var.get() == "(RP の記録がない 1 件は出しません)"


def testManyGamesAreDrawnWithoutDots(app):
    for index in range(400):
        addRank(app, index + 1, 80 - index // 5, 3000, 24)
    tab = openRank(app)
    assert tab.count_var.get() == "400 試合"
    assert not tab.chart.canvas.find_withtag("point")
    tab.selectGame(200)
    app.root.update()
    assert tab.chart.canvas.find_withtag(rp_chart.TAG_SELECTED)


def testRankTabIsNotLargerThanSearchTab(app):
    addSampleGames(app)
    tab = openRank(app)
    search = app.search_tab.frame
    assert tab.frame.winfo_reqwidth() <= search.winfo_reqwidth()
    assert tab.frame.winfo_reqheight() <= search.winfo_reqheight()
