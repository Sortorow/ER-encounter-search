"""ランクのタブの「順位の推移」の表示。docs/PLAN_STATS.md 5.2節(S3-2)。

- 上に全体の順位のグラフ(上ほど上位)、下に記録の表。どちらも、期間で絞り込んだ記録。
- 表の行を選ぶとグラフの点に印を付け、グラフの点をクリックすると表の行を選ぶ。
- タブ(rank_tab.py)が、期間と読み込みを受け持つ。この部品は、渡された記録を出すだけ。
"""

import tkinter as tk
from collections.abc import Sequence
from datetime import datetime
from tkinter import ttk
from typing import Any

from er_encounter_search.core.own_stats_view import MISSING
from er_encounter_search.core.rank_records import RankPoint
from er_encounter_search.core.rp_history import IDLE_DAYS_MARKED
from er_encounter_search.display import formatPlace, formatRecordDtm
from er_encounter_search.gui.line_chart import ChartPoint, LineChart
from er_encounter_search.gui.widgets import ColumnSpec, HeadingSorter, makeTree

RECORD_COLUMNS: tuple[ColumnSpec, ...] = (
    ("dtm", "記録した日時", "2026-11-12 シーズン終了時", "w"),
    ("rank", "順位(全体)", "999,999位", "e"),
    ("improvement", "前の記録から", "↑ 999,999", "e"),
    ("rp", "そのときの RP", "99,999", "e"),
)
FIRST_DESCENDING_COLUMNS = ("dtm", "improvement", "rp")

NO_RECORDS_MESSAGE = (
    "この期間に、順位の記録はありません\n"
    "順位は、「同期」か「最新の情報を取得」をしたときに記録します"
    "(終わったシーズンは、最後の順位だけ)"
)
RECORD_LEGEND_LINES = (
    "凡例",
    "  順位: 同期したときの、全体での順位(グラフは、上へ行くほど上位)。"
    "試合をしなくても、ほかの人の結果で変わります",
    "  シーズン終了時: 終わったシーズンの、最後の順位(終わって1日たった後の同期で記録します)",
    "  線が切れている所: シーズンの切り替わり"
    f"    縦の点線: 記録が{IDLE_DAYS_MARKED}日以上空いた所(その日数)",
)


def formatImprovement(improvement: int | None) -> str:
    """前の記録からの順位の変化。上がったら ↑、下がったら ↓。"""
    if improvement is None:
        return MISSING
    if improvement == 0:
        return "変わらず"
    return f"{'↑' if improvement > 0 else '↓'} {abs(improvement):,}"


def describeRecords(points: Sequence[RankPoint]) -> str:
    """グラフの上のまとめ。points は古い順。"""
    if not points:
        return ""
    latest = points[-1].record
    ranks = [point.record.rank for point in points]
    return (
        f"最新の順位 {formatPlace(latest.rank)}({formatRecordDtm(latest)})"
        f"    最高 {formatPlace(min(ranks))}    最低 {formatPlace(max(ranks))}"
    )


class RankRecordPanel:
    """順位の推移のグラフと表。frame をタブに置く。"""

    def __init__(self, parent: ttk.Frame, *, tree_rows: int):
        self._points: dict[str, RankPoint] = {}
        self.frame = frame = ttk.Frame(parent)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        frame.rowconfigure(2, weight=1)
        self.info_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.info_var).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.chart = LineChart(
            frame, on_select=self.selectRecord, format_value=formatPlace, is_rank=True
        )
        self.chart.canvas.grid(row=1, column=0, sticky="nsew", pady=(0, 6))
        table_frame = ttk.Frame(frame)
        table_frame.grid(row=2, column=0, sticky="nsew")
        self.tree = makeTree(table_frame, RECORD_COLUMNS, row=0, stretch={"dtm"}, height=tree_rows)
        self.tree.bind("<<TreeviewSelect>>", self.onRecordSelect)
        self.sorter = HeadingSorter(
            self.tree,
            RECORD_COLUMNS,
            on_change=self._render,
            first_descending=FIRST_DESCENDING_COLUMNS,
        )
        self.sorter.setOrder("dtm", descending=True)
        ttk.Label(frame, text="\n".join(RECORD_LEGEND_LINES), justify="left").grid(
            row=3, column=0, sticky="w", pady=(6, 0)
        )

    def show(self, points: Sequence[RankPoint]) -> None:
        """古い順の points を出す。選んでいた記録が残っていれば、選んだままにする。"""
        self._points = {point.record.taken_at: point for point in points}
        self.info_var.set(describeRecords(points))
        self.chart.show([_toChartPoint(point) for point in points], message=NO_RECORDS_MESSAGE)
        self._render()

    def _render(self) -> None:
        tree = self.tree
        selection = tree.selection()
        tree.delete(*tree.get_children())
        for point in self.sorter.sort(self._points.values(), _sortValue):
            tree.insert("", "end", iid=point.record.taken_at, values=_rowValues(point))
        if selection and selection[0] in self._points:
            self.selectRecord(selection[0])
        else:
            self.chart.select(None)

    def selectRecord(self, taken_at: str) -> None:
        """表の行を選ぶ(グラフの点をクリックしたとき)。グラフの印は onRecordSelect が付ける。"""
        self.tree.selection_set(taken_at)
        self.tree.see(taken_at)

    def onRecordSelect(self, _event: object = None) -> None:
        selection = self.tree.selection()
        if selection:
            self.chart.select(selection[0])


def _toChartPoint(point: RankPoint) -> ChartPoint:
    record = point.record
    change = "" if point.improvement is None else f"({formatImprovement(point.improvement)})"
    return ChartPoint(
        key=record.taken_at,
        dtm=record.taken_at,
        value=record.rank,
        follows_previous=point.improvement is not None,
        idle_days=point.idle_days if point.is_after_break else 0,
        text=f"{formatRecordDtm(record)}\n{formatPlace(record.rank)}{change}  RP {record.rp:,}",
    )


def _rowValues(point: RankPoint) -> tuple[str, ...]:
    record = point.record
    return (
        formatRecordDtm(record),
        formatPlace(record.rank),
        formatImprovement(point.improvement),
        f"{record.rp:,}",
    )


def _sortValue(point: RankPoint, column: str) -> Any:
    return {
        "dtm": datetime.fromisoformat(point.record.taken_at),
        "rank": point.record.rank,
        "improvement": point.improvement,
        "rp": point.record.rp,
    }[column]
