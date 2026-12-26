"""試合の履歴のタブ(gui/history_tab.py)と、プレイヤー検索のタブからの移動のテスト。

ウィンドウは隠したまま動かす。データは DB に直接入れる(同期はしない。実際の API は呼ばない)。
Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import sqlite3
import tkinter as tk
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.core.own_stats_view import NO_STATS_MESSAGE
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.history_tab import (
    DEFAULT_MODE_FILTER,
    DEFAULT_PERIOD_FILTER,
    GAMES_TITLE,
    NO_GAMES_MESSAGE,
    NO_MATCHING_GAMES_MESSAGE,
    NO_SELECTION_MESSAGE,
)
from er_encounter_search.store import db, game_repo, name_repo
from er_encounter_search.store.game_filter import GameFilter
from fakes import FAKE_OWN_STATS
from game_data import ACCOUNT_ID, MY_NICKNAME, addGame, player

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=JST)


def daysAgo(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat()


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


def makeApp(root: tk.Tk) -> EncounterApp:
    app = EncounterApp(root, now=lambda: NOW)
    root.update()
    return app


def addSampleGames(conn: sqlite3.Connection) -> None:
    """モード、期間、参加者の状態がそれぞれ違う試合を足す。"""
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {name_repo.KIND_CHARACTER: {10: "ビヒョン", 20: "アヤ", 30: "ヤン"}},
            "/l10n/x.txt",
        )
    # 3日前の Normal。参加者を取得済み
    addGame(
        conn,
        1,
        daysAgo(3),
        mode=2,
        my_rank=2,
        my_team=1,
        participants=[
            player("Winner", "enemy", 1, team=3, character_num=30, pre_made=3),
            player("Friend1", "ally", 2, team=1, pre_made=2),
            player("Loser", "enemy", 3, team=2, pre_made=1),
            player("BotX", "enemy", 4, team=4, pre_made=0, ml_bot=True),
        ],
    )
    # 10日前の Rank。進行中で保留
    addGame(conn, 2, daysAgo(10), mode=3, my_rank=5, status=game_repo.DETAIL_PENDING)
    # 5日前の Cobalt。対象モードではないので未取得のまま
    addGame(conn, 3, daysAgo(5), mode=6, my_rank=1)
    # 100日前の Normal。参加者を取得済み(既定の「直近90日」では隠れる)
    addGame(
        conn,
        4,
        daysAgo(100),
        mode=2,
        my_rank=7,
        participants=[player("OldFriend", "ally", 7, team=1)],
    )
    # 1日前の Normal。取得に1回失敗
    addGame(conn, 5, daysAgo(1), mode=2, my_rank=3, failures=1)


def openHistory(app: EncounterApp, root: tk.Tk) -> None:
    app.notebook.select(app.history_tab.frame)
    root.update()


def currentTabText(app: EncounterApp) -> str:
    return app.notebook.tab(app.notebook.select(), "text")


def gameRows(app: EncounterApp) -> list[tuple[str, ...]]:
    tree = app.history_tab.game_tree
    return [tuple(str(v) for v in tree.item(iid, "values")) for iid in tree.get_children()]


def gameIds(app: EncounterApp) -> list[str]:
    return list(app.history_tab.game_tree.get_children())


def participantRows(app: EncounterApp) -> list[tuple[str, ...]]:
    tree = app.history_tab.participant_tree
    return [tuple(str(v) for v in tree.item(iid, "values")) for iid in tree.get_children()]


def selectGame(app: EncounterApp, root: tk.Tk, game_id: int) -> None:
    app.history_tab.game_tree.selection_set(str(game_id))
    root.update()


def fmt(days: int) -> str:
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%d %H:%M")


def testHistoryIsTheSecondTab(isolated, tk_root):
    app = makeApp(tk_root)
    tabs = app.notebook.tabs()
    assert [app.notebook.tab(tab, "text") for tab in tabs] == [
        "プレイヤー検索",
        "試合の履歴",
        "成績",
        "ランク",
    ]
    assert str(app.history_tab.frame) == tabs[1]
    # 起動したときは、プレイヤー検索のタブを開いている
    assert currentTabText(app) == "プレイヤー検索"


def testDefaultFiltersShowNormalAndRankOfLast90Days(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openHistory(app, tk_root)

    tab = app.history_tab
    assert tab.mode_var.get() == DEFAULT_MODE_FILTER
    assert tab.period_var.get() == DEFAULT_PERIOD_FILTER
    # 新しい順。Cobalt(3)と100日前(4)は隠れる
    assert gameRows(app) == [
        (fmt(1), "Normal", "ビヒョン", "#3", "失敗"),
        (fmt(3), "Normal", "ビヒョン", "#2", "取得済み"),
        (fmt(10), "Rank", "ビヒョン", "#5", "保留"),
    ]
    assert tab.count_var.get() == "3 試合"
    assert tab.games_title_var.get() == GAMES_TITLE
    assert tab.game_title_var.get() == NO_SELECTION_MESSAGE
    assert tab.participants_info_var.get() == ""


@pytest.mark.parametrize(
    ("mode", "period", "expected_ids"),
    [
        ("すべて", "すべて", ["5", "1", "3", "2", "4"]),
        ("Cobalt", "すべて", ["3"]),
        ("Rank", "直近90日", ["2"]),
        ("Normal", "直近7日", ["5", "1"]),
        ("Normal と Rank", "直近30日", ["5", "1", "2"]),
        ("Normal", "すべて", ["5", "1", "4"]),
    ],
)
def testFiltersReloadTheList(isolated, tk_root, mode, period, expected_ids):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openHistory(app, tk_root)

    app.history_tab.mode_var.set(mode)
    app.history_tab.period_var.set(period)
    # 選び直したときに呼ばれる処理(<<ComboboxSelected>>)と同じ
    app.history_tab.refresh()
    assert gameIds(app) == expected_ids


def testCobaltGameIsMarkedAsNotTarget(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    app.history_tab.mode_var.set("Cobalt")
    app.history_tab.period_var.set("すべて")
    app.history_tab.refresh()

    assert gameRows(app) == [(fmt(5), "Cobalt", "ビヒョン", "#1", "対象外")]
    selectGame(app, tk_root, 3)
    assert participantRows(app) == []
    assert app.history_tab.game_title_var.get() == f"{fmt(5)} Cobalt の試合"
    assert "Cobalt は「設定」の「対象モード」に入っていないので" in (
        app.history_tab.participants_info_var.get()
    )


def testSelectingGameShowsEveryoneInRankOrder(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    selectGame(app, tk_root, 1)

    # 自分を含めて順位の順。チームの番号は出さない。bot も印を付けて出す
    assert participantRows(app) == [
        ("#1", "敵", "Winner", "ヤン", "3人組", ""),
        # 自分のパーティの人数は、成績がない試合では分からない
        ("#2", "自分", MY_NICKNAME, "ビヒョン", "-", ""),
        ("#2", "味方", "Friend1", "アヤ", "2人組", ""),
        ("#3", "敵", "Loser", "アヤ", "ソロ", ""),
        ("#4", "敵", "BotX", "アヤ", "-", "bot"),
    ]
    assert app.history_tab.game_title_var.get() == f"{fmt(3)} Normal の試合"
    assert app.history_tab.participants_info_var.get() == (
        "5 人(うち bot 1 人)。順位の順に並べています"
    )


def testBotsAreShownEvenWhenSettingsExcludeThem(isolated, tk_root):
    app = makeApp(tk_root)
    assert app.config.exclude_bots
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    selectGame(app, tk_root, 1)

    assert "BotX" in [row[2] for row in participantRows(app)]


@pytest.mark.parametrize(
    ("game_id", "reason_part"),
    [
        (2, "保留にしています"),
        (5, "失敗しました(1 回)"),
    ],
)
def testGameWithoutParticipantsShowsReason(isolated, tk_root, game_id, reason_part):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    selectGame(app, tk_root, 1)
    assert participantRows(app) != []

    # 参加者がない試合に切り替えると、表を空にして理由を出す
    selectGame(app, tk_root, game_id)
    assert participantRows(app) == []
    assert reason_part in app.history_tab.participants_info_var.get()


def testEmptyDbAndEmptyFilterResultsSayWhy(isolated, tk_root):
    app = makeApp(tk_root)
    openHistory(app, tk_root)
    assert app.history_tab.games_title_var.get() == NO_GAMES_MESSAGE
    assert app.history_tab.count_var.get() == "0 試合"

    addGame(app.conn, 1, daysAgo(200))
    app.history_tab.refresh()
    assert app.history_tab.games_title_var.get() == NO_MATCHING_GAMES_MESSAGE


def testSelectionIsKeptWhenTheListIsReloaded(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    selectGame(app, tk_root, 1)

    # 同期が終わったときと同じ読み直し
    addGame(app.conn, 6, daysAgo(0))
    app.refreshAll()
    tk_root.update()
    assert gameIds(app)[0] == "6"
    assert app.history_tab.game_tree.selection() == ("1",)
    assert len(participantRows(app)) == 5


def testOnlyTheOpenTabIsReloaded(isolated, tk_root, monkeypatch):
    app = makeApp(tk_root)
    calls: list[str] = []
    monkeypatch.setattr(app.history_tab, "refresh", lambda: calls.append("history"))
    monkeypatch.setattr(app.search_tab, "refresh", lambda: calls.append("search"))

    # プレイヤー検索を開いているときは、試合の履歴を読まない
    app.refreshAll()
    assert calls == ["search"]

    # 開いたときに読む
    calls.clear()
    openHistory(app, tk_root)
    assert calls == ["history"]
    calls.clear()
    app.refreshAll()
    assert calls == ["history"]


def testOpeningTheTabShowsDataAddedWhileItWasClosed(isolated, tk_root):
    app = makeApp(tk_root)
    openHistory(app, tk_root)
    assert gameIds(app) == []

    app.notebook.select(app.search_tab.frame)
    tk_root.update()
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    assert gameIds(app) == ["5", "1", "2"]


def searchAndPick(app: EncounterApp, root: tk.Tk, nickname: str, game_id: int) -> None:
    """プレイヤー検索で1人だけ見つかるように検索し、右の試合を選ぶ。"""
    app.search_tab.query_var.set(nickname)
    app.search_tab.runSearch()
    root.update()
    assert [detail.game_id for detail in app.search_tab._details] == [game_id]
    app.search_tab.detail_tree.selection_set("0")
    root.update()


def testOpeningGameFromSearchSelectsItInHistory(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    searchAndPick(app, tk_root, "Friend1", 1)

    # Enter と同じ(イベントなしで呼ぶ)
    app.search_tab.onDetailActivate()
    tk_root.update()
    assert currentTabText(app) == "試合の履歴"
    tab = app.history_tab
    assert tab.game_tree.selection() == ("1",)
    assert [row[2] for row in participantRows(app)][:3] == ["Winner", MY_NICKNAME, "Friend1"]
    # 絞り込みで隠れていないので、絞り込みはそのまま
    assert tab.mode_var.get() == DEFAULT_MODE_FILTER
    assert tab.period_var.get() == DEFAULT_PERIOD_FILTER


def testOpeningHiddenGameResetsFilters(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    # 100日前の試合は、既定の「直近90日」では隠れている
    searchAndPick(app, tk_root, "OldFriend", 4)

    app.search_tab.onDetailActivate()
    tk_root.update()
    tab = app.history_tab
    assert tab.mode_var.get() == "すべて"
    assert tab.period_var.get() == "すべて"
    assert tab.game_tree.selection() == ("4",)
    assert [row[2] for row in participantRows(app)] == [MY_NICKNAME, "OldFriend"]


def testDoubleClickOutsideRowsDoesNotOpenGame(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    searchAndPick(app, tk_root, "Friend1", 1)

    # 見出しや空いたところのダブルクリック(行の上ではない)。前に選んだ行を開かない
    event = SimpleNamespace(type=tk.EventType.ButtonPress, x=-10, y=-10)
    assert app.search_tab.onDetailActivate(event) is None
    tk_root.update()
    assert currentTabText(app) == "プレイヤー検索"


def testOpeningDeletedGameSaysSo(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    searchAndPick(app, tk_root, "Friend1", 1)
    # 検索した後に、その試合を消した
    with db.transaction(app.conn):
        game_repo.deleteMyGames(app.conn, GameFilter(account_id=ACCOUNT_ID))

    app.search_tab.onDetailActivate()
    tk_root.update()
    assert "見つかりませんでした" in app.status_var.get()


def testHistoryCannotBeUsedWhenDbFailsToOpen(isolated, tk_root, monkeypatch):
    def failingOpenDb(_path):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr("er_encounter_search.core.data_move.openDb", failingOpenDb)
    app = makeApp(tk_root)
    assert app.status_var.get().startswith("起動できませんでした")
    assert str(app.history_tab.mode_combo["state"]) == "disabled"
    assert str(app.history_tab.period_combo["state"]) == "disabled"
    # 開いても、何も読まない(エラーにならない)
    openHistory(app, tk_root)
    assert gameIds(app) == []


# ---- 自分の成績(PLAN_STATS.md 4.5節) ----


def addGamesWithStats(conn: sqlite3.Connection) -> None:
    """成績がある試合(Rank、参加者を取得済み)と、成績がある Cobalt の試合(参加者は対象外)。

    名前も成績も偽の値。
    """
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {
                name_repo.KIND_CHARACTER: {10: "キャラA", 20: "キャラB"},
                name_repo.KIND_ITEM: {101101: "道具A"},
                name_repo.KIND_MASTERY: {6: "武器A"},
                name_repo.KIND_TACTICAL: {10: "戦術A"},
            },
            "/l10n/x.txt",
        )
    stats = {
        **FAKE_OWN_STATS,
        "preMade": 2,
        "bestWeapon": 6,
        "bestWeaponLevel": 20,
        "tacticalSkillGroup": 10,
        "tacticalSkillLevel": 1,
        "damageFromPlayer": 23456,
        "protectAbsorb": 567,
        "ccTimeToPlayer": 3.5,
    }
    addGame(
        conn,
        11,
        daysAgo(2),
        mode=3,
        my_rank=1,
        participants=[player("Mate", "ally", 1, team=1, character_num=20, pre_made=2)],
        own_stats=stats,
    )
    addGame(conn, 12, daysAgo(4), mode=6, my_rank=2, own_stats={**stats, "preMade": 3})
    addGame(conn, 13, daysAgo(6), mode=2, my_rank=3)  # 成績がない


def testOwnStatsOfSelectedGameAreShown(isolated, tk_root):
    app = makeApp(tk_root)
    addGamesWithStats(app.conn)
    openHistory(app, tk_root)
    selectGame(app, tk_root, 11)

    text = app.history_tab.ownStatsText()
    # 数字の表は、タブで列をそろえる。値がないものは「—」
    assert text.splitlines() == [
        "戦闘\t\t防御と回復",
        "キル\t3\tプレイヤーから受けたダメージ\t23,456",
        "アシスト\t5\tシールドのダメージ吸収量\t567",
        "デス\t1\tうちプレイヤーから\t—",
        "与ダメージ\t12,345\tうち動物から\t—",
        "与えたCC時間(秒)\t3.5\t回復量(自然回復を除く)\t—",
        # 左の列は、まとまりのあいだを1行空ける
        "\t\t味方への回復量\t—",
        "その他",
        "生存時間\t—",
        "動物\t—",
        "RP\t+15",
        "試合の後の RP\t1,015",
        "",
        "ビルド",
        "武器\t武器A Lv20",
        "戦術スキル\t戦術A Lv1",
        "装備\t武器\t道具A",
        "\t胴\t202202",
        "\t頭\t203303",
        "\t腕\t204404",
        "\t脚\t205505",
        "特性\t7000000(コア) / 7000001、7000002 / —",
        "スキル\tT Q",
    ]
    # 自分の行に、パーティの人数を出す
    assert participantRows(app)[0][:5] == ("#1", "自分", MY_NICKNAME, "キャラA", "2人組")


def testOwnStatsAreShownEvenWithoutParticipants(isolated, tk_root):
    app = makeApp(tk_root)
    addGamesWithStats(app.conn)
    openHistory(app, tk_root)
    app.history_tab.mode_var.set("すべて")
    app.history_tab.refresh()
    selectGame(app, tk_root, 12)

    # Cobalt は参加者を取得しないが、成績は試合一覧から取っているので出す
    assert participantRows(app) == []
    assert "対象モード" in app.history_tab.participants_info_var.get()
    text = app.history_tab.ownStatsText()
    assert text.splitlines()[1].startswith("キル\t3\t")
    # Rank ではないので RP の行はない
    assert "RP" not in text


def testGameWithoutStatsSaysSoAndClearingEmptiesTheBox(isolated, tk_root):
    app = makeApp(tk_root)
    addGamesWithStats(app.conn)
    openHistory(app, tk_root)
    selectGame(app, tk_root, 13)
    assert app.history_tab.ownStatsText() == NO_STATS_MESSAGE

    # 絞り込みで選んでいた試合が隠れたら、欄も空にする
    app.history_tab.mode_var.set("Rank")
    app.history_tab.refresh()
    tk_root.update()
    assert app.history_tab.ownStatsText() == ""


def testRightSideHasParticipantsAndOwnStatsTabs(isolated, tk_root):
    app = makeApp(tk_root)
    tab = app.history_tab
    notebook = tab.detail_notebook
    assert [notebook.tab(page, "text") for page in notebook.tabs()] == ["参加者", "自分の成績"]
    assert notebook.select() == str(tab.participants_page)


def testChosenTabIsKeptWhenAnotherGameIsSelected(isolated, tk_root):
    app = makeApp(tk_root)
    addGamesWithStats(app.conn)
    openHistory(app, tk_root)
    tab = app.history_tab
    selectGame(app, tk_root, 11)
    tab.detail_notebook.select(tab.own_stats_page)
    tk_root.update()

    selectGame(app, tk_root, 13)
    assert tab.detail_notebook.select() == str(tab.own_stats_page)
    assert tab.ownStatsText() == NO_STATS_MESSAGE


def testSwitchingTheRightTabDoesNotReload(isolated, tk_root, monkeypatch):
    app = makeApp(tk_root)
    openHistory(app, tk_root)
    calls: list[str] = []
    monkeypatch.setattr(app.history_tab, "refresh", lambda: calls.append("history"))

    # 右のタブの切り替えは、外のタブ(プレイヤー検索などとの切り替え)とは別のもの
    app.history_tab.detail_notebook.select(app.history_tab.own_stats_page)
    tk_root.update()
    assert calls == []
    assert currentTabText(app) == "試合の履歴"


def testOpeningGameFromSearchShowsParticipantsTab(isolated, tk_root):
    app = makeApp(tk_root)
    addSampleGames(app.conn)
    openHistory(app, tk_root)
    tab = app.history_tab
    tab.detail_notebook.select(tab.own_stats_page)
    app.notebook.select(app.search_tab.frame)
    tk_root.update()
    searchAndPick(app, tk_root, "Friend1", 1)

    app.search_tab.onDetailActivate()
    tk_root.update()
    assert currentTabText(app) == "試合の履歴"
    # 参加者を見るための移動なので、「参加者」のタブにする
    assert tab.detail_notebook.select() == str(tab.participants_page)
