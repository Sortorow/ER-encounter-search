"""ランクのタブ。docs/PLAN_STATS.md 4.5節(S2-5)、5.2節(S3-2)。

「表示」で、RP の推移と順位の推移(rank_record_panel.py)を切り替える。期間は共通。
RP の推移:
- 上に RP のグラフ(line_chart.py)、下に試合ごとの表。どちらも、期間で絞り込んだ Rank の試合。
- 表の行を選ぶとグラフの点に印を付け、グラフの点をクリックすると表の行を選ぶ。
- 行をダブルクリック(または Enter)すると、試合の履歴の「自分の成績」で、その試合を開く。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable, Sequence
from datetime import datetime
from tkinter import ttk
from typing import Any

from er_encounter_search.core.own_stats_view import formatSigned
from er_encounter_search.core.rank_records import RankPoint, loadRankHistory
from er_encounter_search.core.rp_history import (
    IDLE_DAYS_MARKED,
    RpHistory,
    RpPoint,
    loadRpHistory,
)
from er_encounter_search.display import (
    formatCharacter,
    formatDtm,
    formatPlace,
    formatRank,
    formatRecordDtm,
)
from er_encounter_search.gui.filter_bar import FilterBar
from er_encounter_search.gui.line_chart import ChartPoint, LineChart
from er_encounter_search.gui.rank_record_panel import RankRecordPanel
from er_encounter_search.gui.widgets import ColumnSpec, HeadingSorter, makeTree
from er_encounter_search.store import game_repo

TAB_TITLE = "ランク"
VIEW_RP = "RP の推移"
VIEW_RANK = "順位の推移"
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


def describeHistory(history: RpHistory, records: Sequence[RankPoint] = ()) -> str:
    """グラフの上のまとめ。records は、同じ期間の順位の記録(古い順)。最新のものだけを出す。"""
    parts = []
    if history.points:
        values = [point.rp for point in history.points]
        gain = f"{history.total_gain:+,}" if history.total_gain else "±0"
        parts.append(
            f"最新の RP {values[-1]:,}    この期間の増減 {gain}"
            f"    最高 {max(values):,}    最低 {min(values):,}"
        )
    if records:
        latest = records[-1].record
        parts.append(f"  最新の順位 {formatPlace(latest.rank)}({formatRecordDtm(latest)})")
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
        frame.rowconfigure(1, weight=1)

        self.filter_bar = bar = FilterBar(
            frame,
            get_account_id=self._get_account_id,
            now=self._now,
            on_change=self.refresh,
        )
        bar.frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.view_var = tk.StringVar(value=VIEW_RP)
        self.view_combo = bar.addCombo("表示:", self.view_var, (VIEW_RP, VIEW_RANK))
        self.period_combo, self.period_var = bar.addPeriod(), bar.period_var
        self.count_var = tk.StringVar()
        bar.addRightText(self.count_var)

        self.record_panel = RankRecordPanel(frame, tree_rows=TREE_ROWS)
        self.record_panel.frame.grid(row=1, column=0, sticky="nsew")
        self.record_panel.frame.grid_remove()
        self.rp_view = ttk.Frame(frame)
        self.rp_view.grid(row=1, column=0, sticky="nsew")
        self._buildRpView(self.rp_view)

    def _buildRpView(self, frame: ttk.Frame) -> None:
        frame.columnconfigure(0, weight=1)
        # ウィンドウを広げたら、グラフと表を同じだけ広げる
        frame.rowconfigure(1, weight=1)
        frame.rowconfigure(2, weight=1)
        self.info_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.info_var).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.chart = LineChart(frame, on_select=lambda key: self.selectGame(int(key)))
        self.chart.canvas.grid(row=1, column=0, sticky="nsew", pady=(0, 6))

        table_frame = ttk.Frame(frame)
        table_frame.grid(row=2, column=0, sticky="nsew")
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
            row=3, column=0, sticky="w", pady=(6, 0)
        )

    # ---- 画面(app.py)から呼ぶもの ----

    def refresh(self) -> None:
        """今の表示のグラフと表を、DB の今の内容と期間で作り直す。

        選んでいた試合か記録が残っていれば、選んだままにする。
        """
        conn = self._get_conn()
        if conn is None:
            return
        self.filter_bar.refreshSeasons(conn)
        records = loadRankHistory(conn, self.filter_bar.rangeFilter())
        if self.view_var.get() == VIEW_RANK:
            self.rp_view.grid_remove()
            self.record_panel.frame.grid()
            self.record_panel.show(records)
            self.count_var.set(f"{len(records)} 件の記録")
        else:
            self.record_panel.frame.grid_remove()
            self.rp_view.grid()
            self._refreshGames(conn, records)

    def _refreshGames(self, conn: sqlite3.Connection, records: Sequence[RankPoint]) -> None:
        history = loadRpHistory(conn, self.filter_bar.rangeFilter())
        self._points = history.points
        if self._selected_game_id not in {point.game.game_id for point in self._points}:
            self._selected_game_id = None
        self.count_var.set(f"{len(self._points)} 試合")
        self.info_var.set(describeHistory(history, records))
        self.chart.show(
            [_toChartPoint(point) for point in self._points],
            message=self._emptyMessage(conn, history),
        )
        self._markChart()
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
            self._markChart()

    def _markChart(self) -> None:
        game_id = self._selected_game_id
        self.chart.select(None if game_id is None else str(game_id))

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


def _toChartPoint(point: RpPoint) -> ChartPoint:
    game = point.game
    return ChartPoint(
        key=str(game.game_id),
        dtm=game.start_dtm,
        value=point.rp,
        follows_previous=point.follows_previous,
        idle_days=point.idle_days if point.is_after_break else 0,
        text=(
            f"{formatDtm(game.start_dtm)}  "
            f"{formatCharacter(game.my_character_name, game.my_character_num)}  "
            f"{formatRank(game.my_game_rank)}\nRP {point.rp:,}({formatSigned(game.gain)})"
        ),
    )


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
