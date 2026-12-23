"""試合の履歴のタブの「ビルド」の表示(gui/build_panel.py と gui/history_tab.py)のテスト。

ウィンドウは隠したまま動かす。データは DB に直接入れる(同期はしない。実際の API は呼ばない)。
名前も成績も、すべて偽の値。Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import sqlite3
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.build_panel import NO_SELECTION_MESSAGE
from er_encounter_search.gui.history_tab import (
    BUILDS_TITLE,
    NO_GAMES_MESSAGE,
    NO_MATCHING_GAMES_MESSAGE,
    NO_STATS_GAMES_MESSAGE,
    HistoryTab,
)
from er_encounter_search.store import db, name_repo
from game_data import addGame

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


def daysAgo(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def shownDtm(days: int) -> str:
    """daysAgo(days) の、表に出る形。"""
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%d %H:%M")


# 偽の名前。長い名前は、表で切れても下の欄で全部出ることを確かめるため
NAMES = {
    name_repo.KIND_CHARACTER: {10: "キャラA", 11: "キャラB"},
    name_repo.KIND_ITEM: {
        101: "道具A",
        102: "とても長い名前の道具アアアアアアアアアア",
        201: "胴A",
        301: "頭A",
        401: "腕A",
        501: "脚A",
    },
    name_repo.KIND_TRAIT: {7000: "特性A", 7001: "特性B", 7101: "サブA", 7201: "サブB"},
    name_repo.KIND_MASTERY: {6: "武器種A"},
    name_repo.KIND_TACTICAL: {30: "戦術A"},
}


# スキルの文字から、キャラのスキルの番号の百の位(1 が T(パッシブ)、2〜5 が Q〜R)
SKILL_DIGITS = {"T": 1, "Q": 2, "W": 3, "E": 4, "R": 5}


def build(weapon_item: int, core: int = 7000, skills: str = "QWE") -> dict:
    """偽のビルド(成績)。skills は上げたスキルの文字の並び(キャラ10のスキルの番号にする)。"""
    return {
        "playerKill": 2,
        "equipment": {"0": weapon_item, "1": 201, "2": 301, "3": 401, "4": 501},
        "traitFirstCore": core,
        "traitFirstSub": [7101],
        "traitSecondSub": [7201],
        "bestWeapon": 6,
        "bestWeaponLevel": 18,
        "tacticalSkillGroup": 30,
        "tacticalSkillLevel": 2,
        "skillOrderInfo": {
            str(level): 1_000_000 + 10 * 1000 + SKILL_DIGITS[letter] * 100
            for level, letter in enumerate(skills, start=1)
        },
    }


def addSampleGames(conn: sqlite3.Connection) -> None:
    """キャラ10: 成績がある3試合(#2、#1、#5)と、成績がない120日前の試合。キャラ11: 1試合。

    ほかに、キャラ11の成績がある Cobalt の試合(既定の「Normal と Rank」では隠れる)。
    """
    with db.transaction(conn):
        name_repo.replaceGameNames(conn, NAMES, "/l10n/x.txt")
    addGame(conn, 1, daysAgo(1), mode=2, my_character=10, my_rank=2, own_stats=build(101))
    addGame(
        conn,
        2,
        daysAgo(2),
        mode=3,
        my_character=10,
        my_rank=1,
        own_stats=build(102, core=7001, skills="WQR"),
    )
    addGame(conn, 3, daysAgo(3), mode=2, my_character=10, my_rank=5, own_stats=build(101))
    addGame(conn, 4, daysAgo(120), mode=2, my_character=10, my_rank=1)  # 成績がない
    addGame(conn, 5, daysAgo(4), mode=2, my_character=11, my_rank=3, own_stats=build(101))
    addGame(conn, 6, daysAgo(6), mode=6, my_character=11, my_rank=1, own_stats=build(101))


def makeApp(root: tk.Tk) -> EncounterApp:
    app = EncounterApp(root, now=lambda: NOW)
    root.update()
    return app


def openHistory(app: EncounterApp, root: tk.Tk) -> HistoryTab:
    app.notebook.select(app.history_tab.frame)
    root.update()
    return app.history_tab


def chooseView(tab: HistoryTab, root: tk.Tk, label: str) -> None:
    """表示を選ぶ(<<ComboboxSelected>> で呼ばれる処理と同じ)。"""
    tab.view_var.set(label)
    tab.onViewSelect()
    root.update()


def openBuilds(app: EncounterApp, root: tk.Tk) -> HistoryTab:
    tab = openHistory(app, root)
    chooseView(tab, root, "ビルド")
    return tab


def tableRows(tab: HistoryTab) -> list[tuple[str, ...]]:
    """ビルドの表の行(出している列だけ)。"""
    tree = tab.build_panel.tree
    shown = tree.cget("displaycolumns")
    columns = list(tree.cget("columns"))
    indexes = range(len(columns)) if "#all" in shown else [columns.index(c) for c in shown]
    rows = []
    for iid in tree.get_children():
        values = [str(value) for value in tree.item(iid, "values")]
        rows.append(tuple(values[index] for index in indexes))
    return rows


def shownColumns(tab: HistoryTab) -> list[str]:
    tree = tab.build_panel.tree
    shown = tree.cget("displaycolumns")
    return list(tree.cget("columns")) if "#all" in shown else list(shown)


def tableWidth(tab: HistoryTab) -> int:
    tree = tab.build_panel.tree
    return sum(tree.column(name, "width") for name in shownColumns(tab))


def isShown(widget: tk.Misc) -> bool:
    """grid に置いているか(grid_remove で隠すと、grid_info が空になる)。"""
    return bool(widget.grid_info())


def currentTabText(app: EncounterApp) -> str:
    return app.notebook.tab(app.notebook.select(), "text")


def testBuildsAreAViewOfHistoryTab(isolated, tk_root):
    app = makeApp(tk_root)
    tabs = [app.notebook.tab(tab, "text") for tab in app.notebook.tabs()]
    assert "ビルド" not in tabs
    tab = openHistory(app, tk_root)
    assert list(tab.view_combo.cget("values")) == ["試合", "ビルド"]
    # 既定は「試合」(左右に分けた一覧)
    assert tab.view_var.get() == "試合"
    assert isShown(tab.games_view)
    assert not isShown(tab.build_panel.frame)

    chooseView(tab, tk_root, "ビルド")
    assert not isShown(tab.games_view)
    assert isShown(tab.build_panel.frame)
    chooseView(tab, tk_root, "試合")
    assert isShown(tab.games_view)
    assert not isShown(tab.build_panel.frame)


def testDefaultShowsAllCharactersNewestFirst(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openBuilds(app, tk_root)

    # キャラは「すべて」。選択肢は、モードと期間で絞り込んだ試合のキャラ(試合の多い順)
    assert tab.character_var.get() == "すべて"
    assert list(tab.character_combo.cget("values")) == [
        "すべて",
        "キャラA(3試合)",
        "キャラB(1試合)",
    ]
    long_name = NAMES[name_repo.KIND_ITEM][102]
    # すべてのキャラなので、キャラの列も出す
    assert tableRows(tab) == [
        (shownDtm(1), "#2", "キャラA", "道具A", "胴A", "頭A", "腕A", "脚A", "特性A"),
        (shownDtm(2), "#1", "キャラA", long_name, "胴A", "頭A", "腕A", "脚A", "特性B"),
        (shownDtm(3), "#5", "キャラA", "道具A", "胴A", "頭A", "腕A", "脚A", "特性A"),
        (shownDtm(4), "#3", "キャラB", "道具A", "胴A", "頭A", "腕A", "脚A", "特性A"),
    ]
    panel = tab.build_panel
    assert panel.title_var.get() == BUILDS_TITLE
    assert tab.count_var.get() == "4 試合"
    assert panel.tree.heading("dtm", "text") == "日時 ▼"
    assert panel.detail_title_var.get() == NO_SELECTION_MESSAGE
    assert panel.detailText() == ""

    # 期間を「すべて」にすると、成績がない試合の数も出す(表には出さない)
    tab.period_var.set("すべて")
    tab.refresh()
    assert len(tableRows(tab)) == 4
    assert list(tab.character_combo.cget("values"))[1] == "キャラA(4試合)"
    assert panel.title_var.get() == (
        BUILDS_TITLE + "。成績がない 1 件は出しません(API が返す直近90日より前の試合など)"
    )

    # Cobalt の試合も、ほかのモードと同じに出す
    tab.mode_var.set("Cobalt")
    tab.refresh()
    assert [row[1] for row in tableRows(tab)] == ["#1"]


def testCharacterColumnIsShownOnlyForAllCharacters(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openBuilds(app, tk_root)
    width = tableWidth(tab)
    assert "character" in shownColumns(tab)

    tab.selectCharacter(10)
    assert tab.character_var.get() == "キャラA(3試合)"
    assert "character" not in shownColumns(tab)
    assert [row[2] for row in tableRows(tab)] == ["道具A", NAMES[name_repo.KIND_ITEM][102], "道具A"]
    # 外したキャラの列の幅は、装備と特性の列に配る(表の幅は変えない)
    assert tableWidth(tab) == width

    tab.selectCharacter(None)
    assert tab.character_var.get() == "すべて"
    assert "character" in shownColumns(tab)
    assert len(tableRows(tab)) == 4
    assert tableWidth(tab) == width


def testSelectingRowShowsWholeBuild(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openBuilds(app, tk_root)
    panel = tab.build_panel

    panel.tree.selection_set("2")
    tk_root.update()
    assert panel.detail_title_var.get() == f"{shownDtm(2)} Rank #1 の試合のビルド"
    long_name = NAMES[name_repo.KIND_ITEM][102]
    assert panel.detailText().split("\n") == [
        "武器\t武器種A Lv18\t戦術スキル\t戦術A Lv2",
        f"装備\t武器 {long_name} / 胴 胴A / 頭 頭A / 腕 腕A / 脚 脚A",
        "特性\t特性B(コア) / サブA / サブB",
        "スキル\tW Q R",
    ]

    # 並べ替えても、選んだ試合はそのまま
    panel.sorter.toggle("rank")
    assert [row[1] for row in tableRows(tab)] == ["#1", "#2", "#3", "#5"]
    assert panel.tree.selection() == ("2",)
    assert "Rank #1" in panel.detail_title_var.get()

    # キャラを変えると、選んだ試合は一覧からなくなるので、下の欄を空にする
    tab.selectCharacter(11)
    assert [row[1] for row in tableRows(tab)] == ["#3"]
    assert panel.detail_title_var.get() == NO_SELECTION_MESSAGE
    assert panel.detailText() == ""


def testSelectionAndFiltersAreSharedBetweenViews(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openHistory(app, tk_root)

    # 「試合」で選んだ試合は、「ビルド」でも選んでいる
    tab.game_tree.selection_set("2")
    tk_root.update()
    chooseView(tab, tk_root, "ビルド")
    assert tab.build_panel.tree.selection() == ("2",)
    assert "Rank #1" in tab.build_panel.detail_title_var.get()

    # 「ビルド」で選び、絞り込んだものは、「試合」に戻しても同じ
    tab.build_panel.tree.selection_set("3")
    tk_root.update()
    tab.rank_var.set("3位以内だけ")
    tab.refresh()
    assert [row[1] for row in tableRows(tab)] == ["#2", "#1", "#3"]
    assert tab.build_panel.tree.selection() == ()  # 5位の試合は隠れた
    tab.rank_var.set("すべて")
    tab.refresh()
    assert tab.build_panel.tree.selection() == ("3",)
    tab.rank_var.set("1位だけ")
    tab.selectCharacter(10)
    chooseView(tab, tk_root, "試合")
    assert tab.character_var.get() == "キャラA(3試合)"
    assert tab.rank_var.get() == "1位だけ"
    assert list(tab.game_tree.get_children()) == ["2"]
    assert tab.count_var.get() == "1 試合"


def testGameWithoutStatsStaysSelectedAcrossViews(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openHistory(app, tk_root)
    tab.period_var.set("すべて")
    tab.refresh()
    tab.game_tree.selection_set("4")  # 成績がない試合
    tk_root.update()

    # 「ビルド」の表にはないので選ばないが、「試合」に戻すと選んだまま
    chooseView(tab, tk_root, "ビルド")
    assert tab.build_panel.tree.selection() == ()
    assert tab.build_panel.detail_title_var.get() == NO_SELECTION_MESSAGE
    chooseView(tab, tk_root, "試合")
    assert tab.game_tree.selection() == ("4",)


def testRankFilter(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openBuilds(app, tk_root)

    tab.rank_var.set("1位だけ")
    tab.refresh()  # 選び直したときに呼ばれる処理と同じ
    assert [row[1] for row in tableRows(tab)] == ["#1"]
    tab.rank_var.set("3位以内だけ")
    tab.refresh()
    assert [row[1] for row in tableRows(tab)] == ["#2", "#1", "#3"]

    tab.mode_var.set("Rank")
    tab.selectCharacter(10)
    tab.rank_var.set("3位以内だけ")
    tab.refresh()
    assert [row[1] for row in tableRows(tab)] == ["#1"]
    tab.mode_var.set("Normal")
    tab.rank_var.set("1位だけ")
    tab.refresh()
    assert tableRows(tab) == []
    assert tab.build_panel.title_var.get() == NO_MATCHING_GAMES_MESSAGE


def testCharacterIsKeptWhileItHasGames(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openBuilds(app, tk_root)
    tab.selectCharacter(11)

    # キャラBの試合は Normal にもあるので、Normal にしても選んだまま
    tab.mode_var.set("Normal")
    tab.refresh()
    assert tab.character_var.get() == "キャラB(1試合)"
    # Rank にすると、キャラBは選択肢からなくなるので、「すべて」に戻す
    tab.mode_var.set("Rank")
    tab.refresh()
    assert tab.character_var.get() == "すべて"
    assert list(tab.character_combo.cget("values")) == ["すべて", "キャラA(1試合)"]
    assert "character" in shownColumns(tab)


def testSortingByItemPutsMissingNamesLast(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    # 装備がない試合(値は「—」)
    addGame(app.conn, 7, daysAgo(5), mode=2, my_character=10, my_rank=4, own_stats={})
    tab = openBuilds(app, tk_root)
    tab.selectCharacter(10)

    tab.build_panel.sorter.toggle("slot0")
    long_name = NAMES[name_repo.KIND_ITEM][102]
    # 名前の順(同じ名前の中は日時の新しい順のまま)。値がない試合は、向きに関係なく最後
    assert [row[2] for row in tableRows(tab)] == [long_name, "道具A", "道具A", "—"]
    assert [row[1] for row in tableRows(tab)] == ["#1", "#2", "#5", "#4"]
    tab.build_panel.sorter.toggle("slot0")
    assert [row[2] for row in tableRows(tab)] == ["道具A", "道具A", long_name, "—"]


def testActivatingRowOpensOwnStatsInGamesView(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openHistory(app, tk_root)
    # 「試合」の表示で「参加者」のタブを開いておく
    tab.detail_notebook.select(tab.participants_page)
    chooseView(tab, tk_root, "ビルド")
    tab.build_panel.tree.selection_set("2")
    tk_root.update()

    assert tab.build_panel.onGameActivate() == "break"  # Enter と同じ
    tk_root.update()
    assert currentTabText(app) == "試合の履歴"
    assert tab.view_var.get() == "試合"
    assert isShown(tab.games_view)
    assert not isShown(tab.build_panel.frame)
    assert tab.game_tree.selection() == ("2",)
    # ビルドを見るための移動なので、「自分の成績」のタブにする
    assert tab.detail_notebook.select() == str(tab.own_stats_page)
    assert "W Q R" in tab.ownStatsText()


def testDoubleClickOutsideRowsDoesNothing(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openBuilds(app, tk_root)
    tab.build_panel.tree.selection_set("2")
    tk_root.update()

    # 見出しや空いたところのダブルクリック(行の上ではない)。前に選んだ行を開かない
    event = SimpleNamespace(type=tk.EventType.ButtonPress, x=-10, y=-10)
    assert tab.build_panel.onGameActivate(event) is None
    assert tab.view_var.get() == "ビルド"


def testOpeningGameFromSearchSwitchesToGamesView(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tab = openBuilds(app, tk_root)
    tab.selectCharacter(11)
    tab.rank_var.set("1位だけ")
    tab.refresh()

    # プレイヤー検索から開いたとき(キャラAの2位の試合は、絞り込みで隠れている)
    assert app.history_tab.showGame(1)
    tk_root.update()
    assert tab.view_var.get() == "試合"
    assert isShown(tab.games_view)
    assert tab.character_var.get() == "すべて"
    assert tab.rank_var.get() == "すべて"
    assert tab.game_tree.selection() == ("1",)
    assert tab.detail_notebook.select() == str(tab.participants_page)


def testHistoryTabIsNotLargerThanSearchTab(isolated, tk_root):
    # どちらの表示でも、ウィンドウが広く(高く)ならないこと。いちばん大きいのは検索のタブ。
    # 幅はフォントで変わるので、日本語版の Windows の既定に揃えて測る(GitHub Actions は英語版)
    for font_name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont"):
        tkfont.nametofont(font_name, tk_root).configure(family="Yu Gothic UI")
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tk_root.deiconify()
    tab = openBuilds(app, tk_root)
    tab.period_var.set("すべて")
    tab.refresh()  # 表の上の説明が長くなる
    tab.build_panel.tree.selection_set("2")
    tk_root.update()

    search = app.search_tab.frame
    assert tab.frame.winfo_reqwidth() <= search.winfo_reqwidth()
    assert tab.frame.winfo_reqheight() <= search.winfo_reqheight()
    chooseView(tab, tk_root, "試合")
    assert tab.frame.winfo_reqwidth() <= search.winfo_reqwidth()
    assert tab.frame.winfo_reqheight() <= search.winfo_reqheight()


def testEmptyDbSaysSyncFirst(isolated, tk_root):
    app = makeApp(tk_root)
    tab = openBuilds(app, tk_root)
    assert tab.build_panel.title_var.get() == NO_GAMES_MESSAGE
    assert list(tab.character_combo.cget("values")) == ["すべて"]
    assert tableRows(tab) == []
    assert tab.count_var.get() == "0 試合"

    addGame(app.conn, 1, daysAgo(1))  # 成績がない試合
    tab.refresh()
    assert tab.build_panel.title_var.get() == NO_STATS_GAMES_MESSAGE
    # キャラの選択肢は、成績がない試合も数える
    assert list(tab.character_combo.cget("values")) == ["すべて", "10(1試合)"]


def testBuildViewIsReloadedWhenTabIsOpened(isolated, tk_root):
    app = makeApp(tk_root)
    openBuilds(app, tk_root)
    assert tableRows(app.history_tab) == []

    app.notebook.select(app.search_tab.frame)
    tk_root.update()
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    assert app.history_tab.view_var.get() == "ビルド"
    assert len(tableRows(app.history_tab)) == 4


def testFiltersAreDisabledWhenDbCannotBeOpened(isolated, monkeypatch, tk_root):
    def failOpen(path):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr("er_encounter_search.core.data_move.openDb", failOpen)
    app = makeApp(tk_root)
    tab = app.history_tab
    for combo in (
        tab.view_combo,
        tab.character_combo,
        tab.mode_combo,
        tab.period_combo,
        tab.rank_combo,
    ):
        assert str(combo["state"]) == "disabled"
    # タブを開いても落ちない(表は空のまま)
    openHistory(app, tk_root)
    assert tab.build_panel.tree.get_children() == ()
