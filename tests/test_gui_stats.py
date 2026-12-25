"""成績のタブ(gui/stats_tab.py)と、見出しで並べ替える部品(gui/widgets.py)のテスト。

ウィンドウは隠したまま動かす。データは DB に直接入れる(同期はしない。実際の API は呼ばない)。
Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import sqlite3
import tkinter as tk
from datetime import datetime, timedelta, timezone
from tkinter import font as tkfont
from tkinter import ttk

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.stats_tab import (
    NO_GAMES_MESSAGE,
    NO_STATS_GAMES_MESSAGE,
    STATS_COLUMNS,
    VIEW_COLUMNS,
    VIEW_FILTERS,
    WIDEST_VIEW,
    formatAmount,
    formatAverage,
    formatRate,
)
from er_encounter_search.gui.widgets import COLUMN_PADDING, HeadingSorter
from er_encounter_search.store import db, name_repo
from game_data import addGame, player

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=JST)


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


def at(days: int, hour: int) -> str:
    """days 日前の hour 時(+09:00)。"""
    day = (NOW - timedelta(days=days)).replace(hour=hour, minute=0)
    return day.isoformat()


# 自分の成績(偽の値): (自分のキャラ, 順位) から成績
OWN_STATS = {
    (10, 1): {
        "playerKill": 5,
        "playerAssistant": 3,
        "playerDeaths": 0,
        "damageToPlayer": 20000,
        "preMade": 3,
        "killDetails": {"30": 2, "40": 1},
        "deathDetails": {},
    },
    (10, 2): {
        "playerKill": 1,
        "playerAssistant": 1,
        "playerDeaths": 2,
        "damageToPlayer": 8001,
        "preMade": 1,
        "killDetails": {"30": 1},
        "deathDetails": {"30": 1, "50": 1},
    },
    (11, 1): {
        "playerKill": 3,
        "playerAssistant": 0,
        "playerDeaths": 1,
        "damageToPlayer": 12345,
        "preMade": 1,
        "killDetails": {"30": 3},
        "deathDetails": {"30": 1},
    },
}


def addSampleGames(conn) -> None:
    """自分のキャラ10で6試合(#1〜#6)、11で2試合(#1、#8)。どれも参加者を取得済み。

    ほかに、120日前の試合(既定の直近90日では数えない)と Cobalt の試合(数えない)。
    敵には、毎試合キャラ30がいる。キャラ10の #1 の試合だけ、敵にキャラ40の bot がいる。
    自分の成績(偽の値)があるのは、キャラ10の #1 と #2、キャラ11の #1 の3試合(OWN_STATS)。
    """
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {name_repo.KIND_CHARACTER: {10: "ビヒョン", 11: "アヤ", 30: "ヤン"}},
            "/l10n/x.txt",
        )
    game_id = 0
    for my_character, ranks in ((10, (1, 2, 3, 4, 5, 6)), (11, (1, 8))):
        for rank in ranks:
            game_id += 1
            enemies = [
                player(f"E{game_id}", "enemy", 9 if rank != 1 else 2, team=9, character_num=30)
            ]
            if my_character == 10 and rank == 1:
                enemies.append(player("Bot", "enemy", 3, team=8, character_num=40, ml_bot=True))
            addGame(
                conn,
                game_id,
                at(game_id, 20 + game_id % 3),
                mode=2,
                my_character=my_character,
                my_rank=rank,
                participants=enemies,
                own_stats=OWN_STATS.get((my_character, rank)),
            )
    addGame(conn, 100, at(120, 21), mode=2, my_character=10, my_rank=8)
    addGame(conn, 101, at(1, 21), mode=6, my_character=10, my_rank=1)


def makeApp(root: tk.Tk) -> EncounterApp:
    app = EncounterApp(root, now=lambda: NOW)
    root.update()
    return app


def openStats(app: EncounterApp, root: tk.Tk) -> None:
    app.notebook.select(app.stats_tab.frame)
    root.update()


def tableRows(app: EncounterApp) -> list[tuple[str, ...]]:
    """表の行(出している列だけ)。"""
    tree = app.stats_tab.tree
    columns = list(tree.cget("columns"))
    shown = [columns.index(name) for name in displayedColumns(app)]
    return [
        tuple(str(tree.item(iid, "values")[index]) for index in shown)
        for iid in tree.get_children()
    ]


def displayedColumns(app: EncounterApp) -> list[str]:
    tree = app.stats_tab.tree
    shown = tree.cget("displaycolumns")
    if shown in ("#all", ("#all",)):
        return list(tree.cget("columns"))
    return list(shown)


def chooseView(app: EncounterApp, label: str) -> None:
    app.stats_tab.view_var.set(label)
    # 選び直したときに呼ばれる処理(<<ComboboxSelected>>)と同じ
    app.stats_tab.refresh()


def testStatsIsTheThirdTab(isolated, tk_root):
    app = makeApp(tk_root)
    tabs = app.notebook.tabs()
    assert [app.notebook.tab(tab, "text") for tab in tabs] == [
        "プレイヤー検索",
        "試合の履歴",
        "成績",
        "ランク",
    ]
    assert str(app.stats_tab.frame) == tabs[2]


def testDefaultViewShowsOverallThenMostPlayedCharacters(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)

    assert displayedColumns(app) == [
        "label",
        "games",
        "avg_rank",
        "win_rate",
        "top3_rate",
        "avg_kills",
        "avg_assists",
        "avg_deaths",
        "avg_damage",
    ]
    # 全体: 順位 1〜6 と 1、8 の8試合。平均 30/8=3.75、1位 2/8、3位以内 4/8
    # 平均キルなどは、成績がある3試合で出す。ダメージは 40346/3 = 13448.7
    # ビヒョンのダメージは (20000+8001)/2 = 14000.5 で、四捨五入して 14,001
    assert tableRows(app) == [
        ("全体", "8", "3.8", "25%", "50%", "3.0", "1.3", "1.0", "13,449"),
        ("ビヒョン", "6", "3.5", "17%", "50%", "3.0", "2.0", "1.0", "14,001"),
        ("アヤ", "2", "4.5", "50%", "50%", "3.0", "0.0", "1.0", "12,345"),
    ]
    assert app.stats_tab.info_var.get() == (
        "対象: 自分の順位がある試合 8 件(Cobalt は数えません)。"
        "「平均キル」などは、成績がある試合 3 / 8 件で出します"
    )
    # 並べ方の印は試合数の列(大きい順)
    assert app.stats_tab.tree.heading("games", "text") == "試合数 ▼"
    assert app.stats_tab.tree.heading("label", "text") == "キャラ ⇅"


def testEnemyViewShowsShareAndExcludesBots(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)
    chooseView(app, "敵のキャラ")

    assert displayedColumns(app) == [
        "label",
        "games",
        "share",
        "avg_rank",
        "win_rate",
        "top3_rate",
    ]
    assert app.stats_tab.tree.heading("label", "text") == "敵のキャラ ⇅"
    # キャラ30は全8試合にいる。キャラ40は bot なので除く
    assert tableRows(app) == [
        ("全体", "8", "-", "3.8", "25%", "50%"),
        ("ヤン", "8", "100%", "3.8", "25%", "50%"),
    ]
    assert "bot を除く" in app.stats_tab.info_var.get()

    # 設定で bot を含めると、キャラ40(名前がないので番号)が出る
    app.config.exclude_bots = False
    app.stats_tab.refresh()
    assert tableRows(app)[2] == ("40", "1", "13%", "1.0", "100%", "100%")
    assert "bot を含む" in app.stats_tab.info_var.get()


def testSwitchingViewsDoesNotWidenTheWindow(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tk_root.deiconify()  # 表の列を実際の幅に広げさせる(広げた幅が列の幅に書き戻される)
    openStats(app, tk_root)
    tree = app.stats_tab.tree
    width = tk_root.winfo_width()
    columns_width = sum(tree.column(name, "width") for name in displayedColumns(app))
    assert tree.winfo_width() - columns_width < 10  # 1列目が広がって、表いっぱいに列がある

    labels = [label for label, _view in VIEW_FILTERS]
    for label in (*labels, "敵のキャラ", "自分のキャラ"):
        chooseView(app, label)
        tk_root.update()
        assert tk_root.winfo_width() == width, label
        # 列を足しても外しても、表いっぱいのまま(右に空きができない)
        assert sum(tree.column(name, "width") for name in displayedColumns(app)) == (
            columns_width
        ), label


def testSortArrowFitsInTheHeading(isolated, tk_root):
    app = makeApp(tk_root)
    tree = app.stats_tab.tree
    heading_font = tkfont.nametofont("TkHeadingFont")
    # 見出しの文字の幅に、makeTree と同じ余白を足した幅があること(画面では見出しにも余白がある)
    for name, heading, *_ in STATS_COLUMNS:
        for mark in (" ▲", " ▼", " ⇅"):
            needed = heading_font.measure(heading + mark) + COLUMN_PADDING
            assert tree.column(name, "width") >= needed, (name, mark)


def testSortingByHeadingKeepsOverallOnTop(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)
    sorter = app.stats_tab.sorter

    # 平均順位は、初めは小さい順(よい順)
    sorter.toggle("avg_rank")
    assert [row[0] for row in tableRows(app)] == ["全体", "ビヒョン", "アヤ"]
    assert app.stats_tab.tree.heading("avg_rank", "text") == "平均順位 ▲"
    assert app.stats_tab.tree.heading("games", "text") == "試合数 ⇅"
    sorter.toggle("avg_rank")
    assert [row[0] for row in tableRows(app)] == ["全体", "アヤ", "ビヒョン"]
    # 1位率は、初めは大きい順
    sorter.toggle("win_rate")
    assert [row[0] for row in tableRows(app)] == ["全体", "アヤ", "ビヒョン"]

    # 絞り込みを変えても、並べ方はそのまま
    app.stats_tab.mode_var.set("Normal")
    app.stats_tab.refresh()
    assert sorter.column == "win_rate"


def testHourViewIsInTimeOrder(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)
    chooseView(app, "時間帯")

    labels = [row[0] for row in tableRows(app)]
    assert labels == ["全体", "20時台", "21時台", "22時台"]
    assert app.stats_tab.tree.heading("label", "text") == "時間帯 ▲"
    # 切り口を戻すと、キャラの切り口の並べ方(試合数の多い順)に戻る
    chooseView(app, "自分のキャラ")
    assert app.stats_tab.sorter.column == "games"


def testWeekdayLabels(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)
    chooseView(app, "曜日")

    labels = [row[0] for row in tableRows(app)][1:]
    # 2026-12-17 は木曜日。1〜8日前の試合なので、7つの曜日すべてがある
    assert labels == ["月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日"]


def testMinGamesHidesSmallRowsButNotOverall(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)

    assert not app.stats_tab.min_games_var.get()
    app.stats_tab.min_games_check.invoke()  # チェックを入れる(押したときの処理も呼ばれる)
    assert app.stats_tab.min_games_var.get()
    assert [row[0] for row in tableRows(app)] == ["全体", "ビヒョン"]
    assert tableRows(app)[0][1] == "8"
    assert app.stats_tab.info_var.get().endswith("「試合数」が5未満の 1 行を隠しています")

    app.stats_tab.min_games_check.invoke()  # 外すと、隠した行が戻る
    assert [row[0] for row in tableRows(app)] == ["全体", "ビヒョン", "アヤ"]


def testPeriodFilterUsesNow(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)

    app.stats_tab.period_var.set("すべて")
    app.stats_tab.refresh()
    # 120日前の試合も数える(Cobalt は数えない)
    assert tableRows(app)[0][1] == "9"
    app.stats_tab.period_var.set("直近7日")
    app.stats_tab.refresh()
    # 1〜7日前の7試合
    assert tableRows(app)[0][1] == "7"


def testEmptyDbSaysSyncFirst(isolated, tk_root):
    app = makeApp(tk_root)
    openStats(app, tk_root)

    assert tableRows(app) == [("全体", "0", "-", "-", "-", "-", "-", "-", "-")]
    assert app.stats_tab.info_var.get() == NO_GAMES_MESSAGE
    addGame(app.conn, 1, at(200, 21))
    app.stats_tab.refresh()
    assert app.stats_tab.info_var.get().startswith("この条件で数える試合はありません")


def testStatsTabIsReloadedWhenOpened(isolated, tk_root):
    app = makeApp(tk_root)
    openStats(app, tk_root)
    assert tableRows(app)[0][1] == "0"

    app.notebook.select(app.search_tab.frame)
    tk_root.update()
    addSampleGames(app.conn)
    openStats(app, tk_root)
    assert tableRows(app)[0][1] == "8"


def testStatsTabIsDisabledWhenDbCannotBeOpened(isolated, monkeypatch, tk_root):
    def failOpen(path):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr("er_encounter_search.core.data_move.openDb", failOpen)
    app = makeApp(tk_root)
    tab = app.stats_tab
    for widget in (tab.view_combo, tab.mode_combo, tab.period_combo, tab.min_games_check):
        assert str(widget["state"]) == "disabled"
    # タブを開いても落ちない(表は空のまま)
    openStats(app, tk_root)
    assert tab.tree.get_children() == ()
    assert app.status_var.get().startswith("起動できませんでした")


def testPartyViewIsInPartySizeOrder(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)
    chooseView(app, "パーティの人数")

    assert displayedColumns(app) == ["label", "games", "avg_rank", "win_rate", "top3_rate"]
    assert app.stats_tab.tree.heading("label", "text") == "パーティ ▲"
    # ソロ: #2 と #1。3人組: #1。成績がない5試合(#3、#4、#5、#6、#8)は「不明」で最後
    assert tableRows(app) == [
        ("全体", "8", "3.8", "25%", "50%"),
        ("ソロ", "2", "1.5", "50%", "100%"),
        ("3人組", "1", "1.0", "100%", "100%"),
        ("不明", "5", "5.2", "0%", "20%"),
    ]
    assert app.stats_tab.info_var.get().endswith("人数が分かるのは、成績がある試合 3 件です")
    assert "パーティの人数" in app.stats_tab.legend_var.get()


def testKilledCharactersView(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)
    chooseView(app, "自分が倒したキャラ")

    tree = app.stats_tab.tree
    assert displayedColumns(app) == ["label", "count", "count_share", "appeared"]
    assert tree.heading("label", "text") == "倒したキャラ ⇅"
    assert tree.heading("count", "text") == "倒した回数 ▼"
    # 成績がある3試合で、30 を 2+1+3 回、40(bot)を1回。どれも参加者を取得済み
    assert tableRows(app) == [
        ("全体", "7", "100%", "3"),
        ("ヤン", "6", "86%", "3"),
        ("40", "1", "14%", "1"),
    ]
    assert app.stats_tab.info_var.get() == (
        "対象: 自分の成績がある試合 3 件(Cobalt は数えません)。"
        "「敵にいた試合」は、そのうち参加者を取得済みの 3 件で数えます"
    )
    assert "bot を倒した分も入ります" in app.stats_tab.legend_var.get()

    # 「5試合以上だけ」は、敵にいた試合の数で比べる
    app.stats_tab.min_games_check.invoke()
    assert [row[0] for row in tableRows(app)] == ["全体"]
    assert app.stats_tab.info_var.get().endswith("「敵にいた試合」が5未満の 2 行を隠しています")


def testKilledByCharactersView(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openStats(app, tk_root)
    chooseView(app, "自分を倒したキャラ")

    tree = app.stats_tab.tree
    assert tree.heading("label", "text") == "自分を倒したキャラ ⇅"
    assert tree.heading("count", "text") == "倒された回数 ▼"
    # 50 は敵にいたことがない(参加者の中にいない)
    assert tableRows(app) == [
        ("全体", "3", "100%", "3"),
        ("ヤン", "2", "67%", "3"),
        ("50", "1", "33%", "0"),
    ]
    # 順位の切り口に戻すと、見出しと並べ方も戻る
    chooseView(app, "自分のキャラ")
    assert tree.heading("games", "text") == "試合数 ▼"
    assert app.stats_tab.legend_var.get().startswith("凡例(「平均順位」")


def testCountViewWithoutStatsSaysWhy(isolated, tk_root):
    app = makeApp(tk_root)
    openStats(app, tk_root)
    chooseView(app, "自分が倒したキャラ")
    assert tableRows(app) == [("全体", "0", "-", "0")]
    assert app.stats_tab.info_var.get() == NO_GAMES_MESSAGE

    addGame(app.conn, 1, at(1, 21))  # 成績がない試合
    app.stats_tab.refresh()
    assert app.stats_tab.info_var.get() == NO_STATS_GAMES_MESSAGE


def testLegendKeepsTheSameHeightForEveryView(isolated, tk_root):
    app = makeApp(tk_root)
    openStats(app, tk_root)
    legend = app.stats_tab.legend_var
    heights = set()
    for label, _view in VIEW_FILTERS:
        chooseView(app, label)
        heights.add(len(legend.get().split("\n")))
    assert heights == {5}


def testDefaultViewIsTheWidest(isolated, tk_root):
    # 表を作ったときの切り口(WIDEST_VIEW)より列の幅の合計が大きい切り口があると、
    # その切り口に変えたときにウィンドウが広がる
    app = makeApp(tk_root)
    tree = app.stats_tab.tree

    def total(view: str) -> int:
        return sum(tree.column(name, "width") for name in VIEW_COLUMNS[view] if name != "label")

    assert all(total(view) <= total(WIDEST_VIEW) for view in VIEW_COLUMNS)


def testFormatAmount():
    assert [formatAmount(v) for v in (None, 0, 14000.5, 1234567.4)] == [
        "-",
        "0",
        "14,001",
        "1,234,567",
    ]


def testFormatRoundsHalfUp():
    # 偶数への丸めではなく四捨五入。float の誤差(29/200 * 100 = 14.4999…)も拾わない
    assert [formatRate(v) for v in (1 / 8, 29 / 200, 0.0, 1.0, 2 / 3)] == [
        "13%",
        "15%",
        "0%",
        "100%",
        "67%",
    ]
    assert [formatAverage(v) for v in (3.25, 3.75, 3.35, 1.0)] == ["3.3", "3.8", "3.4", "1.0"]
    assert formatRate(None) == formatAverage(None) == "-"


# ---- 見出しで並べ替える部品 ----


def makeSorter(root, calls):
    columns = (("name", "名前", "x", "w"), ("count", "数", "9", "e"))
    tree = ttk.Treeview(root, columns=[name for name, *_ in columns], show="headings")
    sorter = HeadingSorter(
        tree, columns, on_change=lambda: calls.append("changed"), first_descending=("count",)
    )
    return tree, sorter


def testHeadingSorterComparesValuesNotText(tk_root):
    calls: list[str] = []
    tree, sorter = makeSorter(tk_root, calls)
    rows = [("a", 9), ("b", 10), ("c", None), ("d", 10)]

    def value(row, column):
        return row[0] if column == "name" else row[1]

    # 並べる列を決める前は、渡した順のまま。どの見出しにも、並べ替えられる印を付ける
    assert sorter.sort(rows, value) == rows
    assert tree.heading("name", "text") == "名前 ⇅"
    assert tree.heading("count", "text") == "数 ⇅"
    sorter.toggle("count")
    assert calls == ["changed"]
    # 数は大きい順から。同じ値は渡した順のまま。None は最後
    assert sorter.sort(rows, value) == [("b", 10), ("d", 10), ("a", 9), ("c", None)]
    assert tree.heading("count", "text") == "数 ▼"
    sorter.toggle("count")
    # 文字列として比べると "10" < "9" になるが、数として比べる。None は向きに関係なく最後
    assert sorter.sort(rows, value) == [("a", 9), ("b", 10), ("d", 10), ("c", None)]
    assert tree.heading("count", "text") == "数 ▲"
    sorter.toggle("name")
    assert sorter.sort(rows, value)[0] == ("a", 9)
    assert tree.heading("count", "text") == "数 ⇅"
    assert tree.heading("name", "text") == "名前 ▲"


def testHeadingSorterHeadingCommandToggles(tk_root):
    calls: list[str] = []
    tree, sorter = makeSorter(tk_root, calls)
    sorter.setHeading("name", "キャラ")
    assert tree.heading("name", "text") == "キャラ ⇅"

    # 見出しのクリックで呼ばれる処理
    tree.heading("name", "command")  # 登録されている
    sorter.setOrder("name", descending=True)
    assert tree.heading("name", "text") == "キャラ ▼"
    assert calls == []
