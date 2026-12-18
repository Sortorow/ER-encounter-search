"""ビルドのタブ(gui/build_tab.py)のテスト。

ウィンドウは隠したまま動かす。データは DB に直接入れる(同期はしない。実際の API は呼ばない)。
名前も成績も、すべて偽の値。Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import sqlite3
import tkinter as tk
from datetime import datetime, timedelta, timezone

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.gui import app as app_module
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.build_tab import (
    NO_GAMES_MESSAGE,
    NO_SELECTION_MESSAGE,
    NO_STATS_GAMES_MESSAGE,
)
from er_encounter_search.store import db, repo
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
    repo.KIND_CHARACTER: {10: "キャラA", 11: "キャラB"},
    repo.KIND_ITEM: {
        101: "道具A",
        102: "とても長い名前の道具アアアアアアアアアア",
        201: "胴A",
        301: "頭A",
        401: "腕A",
        501: "脚A",
    },
    repo.KIND_TRAIT: {7000: "特性A", 7001: "特性B", 7101: "サブA", 7201: "サブB"},
    repo.KIND_MASTERY: {6: "武器種A"},
    repo.KIND_TACTICAL: {30: "戦術A"},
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
    """キャラ10: 成績がある3試合(#2、#1、#5)と、成績がない120日前の試合。キャラ11: 1試合。"""
    with db.transaction(conn):
        repo.replaceGameNames(conn, NAMES, "/l10n/x.txt")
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


def makeApp(root: tk.Tk) -> EncounterApp:
    app = EncounterApp(root, now=lambda: NOW)
    root.update()
    return app


def openBuild(app: EncounterApp, root: tk.Tk) -> None:
    app.notebook.select(app.build_tab.frame)
    root.update()


def tableRows(app: EncounterApp) -> list[tuple[str, ...]]:
    tree = app.build_tab.tree
    return [tuple(str(value) for value in tree.item(iid, "values")) for iid in tree.get_children()]


def currentTabText(app: EncounterApp) -> str:
    return app.notebook.tab(app.notebook.select(), "text")


def testBuildIsTheFourthTab(isolated, tk_root):
    app = makeApp(tk_root)
    tabs = app.notebook.tabs()
    assert app.notebook.tab(tabs[3], "text") == "ビルド"
    assert str(app.build_tab.frame) == tabs[3]


def testDefaultShowsMostPlayedCharacterNewestFirst(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openBuild(app, tk_root)
    tab = app.build_tab

    assert tab.character_var.get() == "キャラA(3試合)"
    assert list(tab.character_combo.cget("values")) == ["キャラA(3試合)", "キャラB(1試合)"]
    long_name = NAMES[repo.KIND_ITEM][102]
    assert tableRows(app) == [
        (shownDtm(1), "#2", "道具A", "胴A", "頭A", "腕A", "脚A", "特性A"),
        (shownDtm(2), "#1", long_name, "胴A", "頭A", "腕A", "脚A", "特性B"),
        (shownDtm(3), "#5", "道具A", "胴A", "頭A", "腕A", "脚A", "特性A"),
    ]
    assert tab.info_var.get() == (
        "対象: 自分のキャラが キャラA で、自分の成績がある試合 3 件(Cobalt は数えません)"
    )
    assert tab.tree.heading("dtm", "text") == "日時 ▼"
    assert tab.detail_title_var.get() == NO_SELECTION_MESSAGE
    assert tab.detailText() == ""

    # 期間を「すべて」にすると、成績がない試合の数も出す(表には出さない)
    tab.period_var.set("すべて")
    tab.refresh()
    assert len(tableRows(app)) == 3
    assert tab.info_var.get().endswith(
        "。成績がない 1 件は出しません(API が返す直近90日より前の試合など)"
    )


def testSelectingRowShowsWholeBuild(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openBuild(app, tk_root)
    tab = app.build_tab

    tab.tree.selection_set("2")
    tk_root.update()
    assert tab.detail_title_var.get() == f"{shownDtm(2)} Rank #1 の試合のビルド"
    long_name = NAMES[repo.KIND_ITEM][102]
    assert tab.detailText().split("\n") == [
        "武器\t武器種A Lv18\t戦術スキル\t戦術A Lv2",
        f"装備\t武器 {long_name} / 胴 胴A / 頭 頭A / 腕 腕A / 脚 脚A",
        "特性\t特性B(コア) / サブA / サブB",
        "スキル\tW Q R",
    ]

    # 並べ替えても、選んだ試合はそのまま
    tab.sorter.toggle("rank")
    assert [row[1] for row in tableRows(app)] == ["#1", "#2", "#5"]
    assert tab.tree.selection() == ("2",)
    assert "Rank #1" in tab.detail_title_var.get()

    # キャラを変えると、選んだ試合は一覧からなくなるので、下の欄を空にする
    tab.selectCharacter(11)
    assert tab.character_var.get() == "キャラB(1試合)"
    assert [row[1] for row in tableRows(app)] == ["#3"]
    assert tab.detail_title_var.get() == NO_SELECTION_MESSAGE
    assert tab.detailText() == ""


def testRankFilter(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openBuild(app, tk_root)
    tab = app.build_tab

    tab.rank_var.set("1位だけ")
    tab._loadBuilds()  # 選び直したときに呼ばれる処理と同じ
    assert [row[1] for row in tableRows(app)] == ["#1"]
    assert tab.info_var.get().endswith("。そのうち1位の試合 1 件を出しています")

    tab.rank_var.set("3位以内だけ")
    tab._loadBuilds()
    assert [row[1] for row in tableRows(app)] == ["#2", "#1"]
    assert tab.info_var.get().endswith("。そのうち3位以内の試合 2 件を出しています")

    tab.mode_var.set("Normal")
    tab.rank_var.set("1位だけ")
    tab.refresh()
    assert tableRows(app) == []
    assert tab.info_var.get().endswith("。そのうち1位の試合はありません")


def testSortingByItemPutsMissingNamesLast(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    # 装備がない試合(値は「—」)
    addGame(app.conn, 6, daysAgo(5), mode=2, my_character=10, my_rank=4, own_stats={})
    openBuild(app, tk_root)
    tab = app.build_tab

    tab.sorter.toggle("slot0")
    long_name = NAMES[repo.KIND_ITEM][102]
    # 名前の順(同じ名前の中は日時の新しい順のまま)。値がない試合は、向きに関係なく最後
    assert [row[2] for row in tableRows(app)] == [long_name, "道具A", "道具A", "—"]
    assert [row[1] for row in tableRows(app)] == ["#1", "#2", "#5", "#4"]
    tab.sorter.toggle("slot0")
    assert [row[2] for row in tableRows(app)] == ["道具A", "道具A", long_name, "—"]


def testFiltersKeepCharacterWhileItHasGames(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openBuild(app, tk_root)
    tab = app.build_tab
    tab.selectCharacter(11)

    # キャラBの試合は Normal なので、Normal にしても選んだまま
    tab.mode_var.set("Normal")
    tab.refresh()
    assert tab.character_var.get() == "キャラB(1試合)"
    # Rank にすると、キャラBは選択肢からなくなるので、いちばん多いキャラに戻る
    tab.mode_var.set("Rank")
    tab.refresh()
    assert tab.character_var.get() == "キャラA(1試合)"
    assert list(tab.character_combo.cget("values")) == ["キャラA(1試合)"]


def testActivatingRowOpensOwnStatsInHistory(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    history = app.history_tab
    # 試合の履歴で「参加者」のタブを開いておく
    history.detail_notebook.select(history.participants_page)
    openBuild(app, tk_root)
    tab = app.build_tab
    tab.tree.selection_set("2")
    tk_root.update()

    assert tab.onGameActivate() == "break"  # Enter と同じ
    tk_root.update()
    assert currentTabText(app) == "試合の履歴"
    assert history.game_tree.selection() == ("2",)
    # ビルドを見るための移動なので、「自分の成績」のタブにする
    assert history.detail_notebook.select() == str(history.own_stats_page)
    assert "W Q R" in history.ownStatsText()


def testBuildTabIsNotLargerThanSearchTab(isolated, tk_root):
    # ビルドのタブで、ウィンドウが広く(高く)ならないこと。いちばん大きいのは検索のタブ
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    tk_root.deiconify()
    openBuild(app, tk_root)
    tab = app.build_tab
    tab.period_var.set("すべて")
    tab.rank_var.set("3位以内だけ")
    tab.refresh()  # 上の行が長くなる(折り返す)
    tab.tree.selection_set("2")
    tk_root.update()

    search = app.search_tab.frame
    assert tab.frame.winfo_reqwidth() <= search.winfo_reqwidth()
    assert tab.frame.winfo_reqheight() <= search.winfo_reqheight()


def testEmptyDbSaysSyncFirst(isolated, tk_root):
    app = makeApp(tk_root)
    openBuild(app, tk_root)
    tab = app.build_tab
    assert tab.info_var.get() == NO_GAMES_MESSAGE
    assert tab.character_var.get() == ""
    assert tableRows(app) == []

    addGame(app.conn, 1, daysAgo(1))  # 成績がない試合
    tab.refresh()
    assert tab.info_var.get() == NO_STATS_GAMES_MESSAGE


def testBuildTabIsReloadedWhenOpened(isolated, tk_root):
    app = makeApp(tk_root)
    openBuild(app, tk_root)
    assert tableRows(app) == []

    app.notebook.select(app.search_tab.frame)
    tk_root.update()
    addSampleGames(app.conn)
    openBuild(app, tk_root)
    assert len(tableRows(app)) == 3


def testBuildTabIsDisabledWhenDbCannotBeOpened(isolated, monkeypatch, tk_root):
    def failOpen(path):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(app_module, "openDb", failOpen)
    app = makeApp(tk_root)
    tab = app.build_tab
    for combo in (tab.character_combo, tab.mode_combo, tab.period_combo, tab.rank_combo):
        assert str(combo["state"]) == "disabled"
    # タブを開いても落ちない(表は空のまま)
    openBuild(app, tk_root)
    assert tab.tree.get_children() == ()
