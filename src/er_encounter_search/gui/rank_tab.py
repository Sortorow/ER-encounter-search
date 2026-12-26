"""ランクのタブ。docs/PLAN_STATS.md 4.5節(S2-5)。

- 上に RP の推移のグラフ(rp_chart.py)、下に試合ごとの表。どちらも、期間で絞り込んだ Rank の試合。
- 表の行を選ぶとグラフの点に印を付け、グラフの点をクリックすると表の行を選ぶ。
- 行をダブルクリック(または Enter)すると、試合の履歴の「自分の成績」で、その試合を開く。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from tkinter import ttk
from typing import Any

from er_encounter_search.core.own_stats_view import formatSigned
from er_encounter_search.core.rp_history import (
    IDLE_DAYS_MARKED,
    RpHistory,
    RpPoint,
    loadRpHistory,
)
from er_encounter_search.display import formatCharacter, formatDtm, formatRank
from er_encounter_search.gui.filter_bar import FilterBar
from er_encounter_search.gui.rp_chart import RpChart
from er_encounter_search.gui.widgets import ColumnSpec, HeadingSorter, makeTree
from er_encounter_search.store import game_repo

TAB_TITLE = "ランク"
RP_COLUMNS: tuple[ColumnSpec, ...] = (
    ("dtm", "日時", "2026-12-14 21:03", "w"),
    ("character", "キャラ", "アアアアアア", "w"),
    ("rank", "順位", "#10", "e"),
    ("gain_in_game", "試合で増えた分", "+999", "e"),
    ("entry_cost", "参加費", "-999", "e"),
    ("gain", "増減", "+999", "e"),
    ("rp", "試合の後の RP", "99,999", "e"),
)
# 初めてクリックしたときに、大きい順にする列
FIRST_DESCENDING_COLUMNS = ("dtm", "gain_in_game", "gain", "rp")
# 表が求める行の数(グラフと合わせても、ほかのタブより高くならないように)
TREE_ROWS = 7

NO_GAMES_MESSAGE = "自分の試合のデータがありません。「同期」を押してください"
NO_RANK_GAMES_MESSAGE = "この期間に Rank の試合はありません。「期間」を変えてください"
NO_RP_MESSAGE = "この期間の Rank の試合には、RP の記録がありません"
RANK_LEGEND_LINES = (
    "凡例",
    "  増減: 「試合で増えた分」と「参加費」を合わせた、RP の変化",
    "  線が切れている所: 前の試合と RP がつながりません(シーズンの切り替わりや、"
    "取得していない試合があるときなど)",
    f"  縦の点線: Rank の試合が{IDLE_DAYS_MARKED}日以上空いた所(その日数)",
)


def describeHistory(history: RpHistory) -> str:
    """グラフの上のまとめ。"""
    parts = []
    if history.points:
        values = [point.rp for point in history.points]
        gain = f"{history.total_gain:+,}" if history.total_gain else "±0"
        parts.append(
            f"最新の RP {values[-1]:,}    この期間の増減 {gain}"
            f"    最高 {max(values):,}    最低 {min(values):,}"
        )
    if history.without_rp:
        parts.append(f"(RP の記録がない {history.without_rp} 件は出しません)")
    return "  ".join(parts)


class RankTab:
    """ランクのタブ。Notebook に置く枠(frame)と、その中の部品を持つ。

    DB の接続は、画面(app.py)が持っているものを関数で受け取る。
    now は「直近N日」の基準の時刻。on_open_game は、試合を開く関数(引数は game_id)。
    """

    def __init__(
        self,
        parent: ttk.Notebook,
        *,
        get_conn: Callable[[], sqlite3.Connection | None],
        get_account_id: Callable[[], int],
        now: Callable[[], datetime],
        on_open_game: Callable[[int], None],
    ):
        self._get_conn = get_conn
        self._get_account_id = get_account_id
        self._now = now
        self._on_open_game = on_open_game
        self._points: list[RpPoint] = []
        self._selected_game_id: int | None = None
        self.frame = ttk.Frame(parent, padding=(8, 8, 8, 4))
        self._buildWidgets()

    def _buildWidgets(self) -> None:
        frame = self.frame
        frame.columnconfigure(0, weight=1)
        # ウィンドウを広げたら、グラフと表を同じだけ広げる
        frame.rowconfigure(2, weight=1)
        frame.rowconfigure(3, weight=1)

        self.filter_bar = bar = FilterBar(
            frame,
            get_account_id=self._get_account_id,
            now=self._now,
            on_change=self.refresh,
        )
        bar.frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.period_combo, self.period_var = bar.addPeriod(), bar.period_var
        self.count_var = tk.StringVar()
        bar.addRightText(self.count_var)

        self.info_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.info_var).grid(row=1, column=0, sticky="w", pady=(0, 4))
        self.chart = RpChart(frame, on_select=self.selectGame)
        self.chart.canvas.grid(row=2, column=0, sticky="nsew", pady=(0, 6))

        table_frame = ttk.Frame(frame)
        table_frame.grid(row=3, column=0, sticky="nsew")
        self.tree = makeTree(
            table_frame, RP_COLUMNS, row=0, stretch={"character"}, height=TREE_ROWS
        )
        self.tree.bind("<<TreeviewSelect>>", self.onGameSelect)
        self.tree.bind("<Double-1>", self.onGameActivate)
        self.tree.bind("<Return>", self.onGameActivate)
        self.sorter = HeadingSorter(
            self.tree,
            RP_COLUMNS,
            on_change=self._render,
            first_descending=FIRST_DESCENDING_COLUMNS,
        )
        self.sorter.setOrder("dtm", descending=True)
        ttk.Label(frame, text="\n".join(RANK_LEGEND_LINES), justify="left").grid(
            row=4, column=0, sticky="w", pady=(6, 0)
        )

    # ---- 画面(app.py)から呼ぶもの ----

    def refresh(self) -> None:
        """グラフと表を、DB の今の内容と期間で作り直す。選んでいた試合が残っていれば、そのまま。"""
        conn = self._get_conn()
        if conn is None:
            return
        history = loadRpHistory(conn, self.filter_bar.rangeFilter())
        self._points = history.points
        if self._selected_game_id not in {point.game.game_id for point in self._points}:
            self._selected_game_id = None
        self.count_var.set(f"{len(self._points)} 試合")
        self.info_var.set(describeHistory(history))
        self.chart.show(self._points, message=self._emptyMessage(conn, history))
        self.chart.select(self._selected_game_id)
        self._render()

    def setEnabled(self, enabled: bool) -> None:
        """DB を開けない間は、操作できないようにする。"""
        self.filter_bar.setEnabled(enabled)

    def _emptyMessage(self, conn: sqlite3.Connection, history: RpHistory) -> str:
        if history.points:
            return ""
        if history.without_rp:
            return NO_RP_MESSAGE
        return (
            NO_GAMES_MESSAGE
            if game_repo.countMyGames(conn, account_id=self._get_account_id()) == 0
            else NO_RANK_GAMES_MESSAGE
        )

    # ---- 表 ----

    def _render(self) -> None:
        tree = self.tree
        tree.delete(*tree.get_children())
        for point in self.sorter.sort(self._points, _sortValue):
            tree.insert("", "end", iid=str(point.game.game_id), values=_rowValues(point))
        if self._selected_game_id is not None:
            self.selectGame(self._selected_game_id)

    def selectGame(self, game_id: int) -> None:
        """表の行を選ぶ(グラフの点をクリックしたとき)。グラフの印は onGameSelect が付ける。"""
        self.tree.selection_set(str(game_id))
        self.tree.see(str(game_id))

    def onGameSelect(self, _event: object = None) -> None:
        selection = self.tree.selection()
        if selection:
            self._selected_game_id = int(selection[0])
            self.chart.select(self._selected_game_id)

    def onGameActivate(self, event: tk.Event | None = None) -> str | None:
        """行をダブルクリックしたか、Enter を押したときに、その試合を開く(見出しでは開かない)。"""
        if event is not None and event.type == tk.EventType.ButtonPress:
            if self.tree.identify_region(event.x, event.y) not in ("cell", "tree"):
                return None
        selection = self.tree.selection()
        if not selection:
            return None
        self._on_open_game(int(selection[0]))
        return "break"


def _rowValues(point: RpPoint) -> tuple[str, ...]:
    game = point.game
    return (
        formatDtm(game.start_dtm),
        formatCharacter(game.my_character_name, game.my_character_num),
        formatRank(game.my_game_rank),
        formatSigned(game.gain_in_game),
        formatSigned(game.entry_cost),
        formatSigned(game.gain),
        f"{point.rp:,}",
    )


def _sortValue(point: RpPoint, column: str) -> Any:
    game = point.game
    return {
        "dtm": datetime.fromisoformat(game.start_dtm),
        "character": formatCharacter(game.my_character_name, game.my_character_num),
        "rank": game.my_game_rank,
        "gain_in_game": game.gain_in_game,
        "entry_cost": game.entry_cost,
        "gain": game.gain,
        "rp": point.rp,
    }[column]
