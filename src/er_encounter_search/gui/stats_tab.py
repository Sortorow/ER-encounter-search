"""成績のタブ。docs/PLAN_STATS.md 3.2節。

- 切り口(自分のキャラ、味方のキャラ、敵のキャラ、時間帯、曜日)を選び、自分の順位を集計する。
- 一番上に「全体」の行(比べる基準)。見出しをクリックすると並べ替える(全体の行は上のまま)。
- 絞り込みはモード(Cobalt は選べない)と期間。「5試合以上だけ」で、試合数の少ない行を隠す。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any

from er_encounter_search.config import AppConfig
from er_encounter_search.core.stats_local import (
    PARTICIPANT_VIEWS,
    VIEW_ALLY_CHARACTER,
    VIEW_ENEMY_CHARACTER,
    VIEW_HOUR,
    VIEW_MY_CHARACTER,
    VIEW_WEEKDAY,
    StatsRow,
    StatsTable,
    computeStats,
)
from er_encounter_search.display import formatCharacter
from er_encounter_search.gui.widgets import (
    DEFAULT_PERIOD_FILTER,
    PERIOD_FILTERS,
    HeadingSorter,
    makeChoiceCombo,
    makeTree,
    sinceForPeriod,
)
from er_encounter_search.store import repo

TAB_TITLE = "成績"

# 切り口: (表示, 値)
VIEW_FILTERS = (
    ("自分のキャラ", VIEW_MY_CHARACTER),
    ("味方のキャラ", VIEW_ALLY_CHARACTER),
    ("敵のキャラ", VIEW_ENEMY_CHARACTER),
    ("時間帯", VIEW_HOUR),
    ("曜日", VIEW_WEEKDAY),
)
DEFAULT_VIEW_FILTER = "自分のキャラ"
# モード: Cobalt は集計しないので選べない(PLAN_STATS.md 3.2節)
MODE_FILTERS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("Normal と Rank", (2, 3)),
    ("Normal", (2,)),
    ("Rank", (3,)),
)
DEFAULT_MODE_FILTER = "Normal と Rank"
# 「5試合以上だけ」の試合数
MIN_GAMES = 5

STATS_COLUMNS = (
    ("label", "キャラ", "アアアアアアアアアア", "w"),
    ("games", "試合数", "9999", "e"),
    ("share", "敵にいた割合", "100%", "e"),
    ("avg_rank", "平均順位", "10.0", "e"),
    ("win_rate", "1位率", "100%", "e"),
    ("top3_rate", "3位以内率", "100%", "e"),
)
# 敵にいた割合は、敵のキャラの切り口でだけ出す
SHARE_COLUMN = "share"
# 1列目の見出し(切り口ごと)
LABEL_HEADINGS = {
    VIEW_MY_CHARACTER: "キャラ",
    VIEW_ALLY_CHARACTER: "味方のキャラ",
    VIEW_ENEMY_CHARACTER: "敵のキャラ",
    VIEW_HOUR: "時間帯",
    VIEW_WEEKDAY: "曜日",
}
# 初めてクリックしたときに大きい順にする列(多い、高いほうを先に見たい列)
FIRST_DESCENDING_COLUMNS = ("games", "share", "win_rate", "top3_rate")
WEEKDAY_NAMES = ("月", "火", "水", "木", "金", "土", "日")
OVERALL_LABEL = "全体"
OVERALL_IID = "overall"
UNKNOWN_CHARACTER_LABEL = "不明"

NO_GAMES_MESSAGE = "自分の試合のデータがありません。[同期] を押してください"
STATS_LEGEND_LINES = [
    "凡例(平均順位、1位率、3位以内率は、自分のチームの順位)",
    "  全体: 対象の試合すべて。各行と比べる基準です",
    "  味方のキャラ、敵のキャラ: そのキャラが味方(敵)にいた試合での、自分の順位",
    "  敵にいた割合: 対象の試合のうち、そのキャラが敵にいた試合の割合",
    "  時間帯、曜日: 試合の開始時刻で分けます(API が返した時刻のまま)",
    "  Normal には7チームの試合があるので、Normal と Rank を混ぜた平均順位は少しずれます",
]


def roundHalfUp(value: float, places: int, *, scale: int = 1) -> Decimal:
    """value * scale を小数 places 桁に四捨五入する。

    Python の round や書式は偶数に丸めるので、12.5 が 12 になる。また float のまま掛けると誤差が出る
    (0.145 * 100 = 14.4999…)。いったん短い10進の表記にしてから掛けて、丸める。
    """
    exact = Decimal(repr(value)) * scale
    return exact.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def formatAverage(value: float | None) -> str:
    return "-" if value is None else str(roundHalfUp(value, 1))


def formatRate(value: float | None) -> str:
    return "-" if value is None else f"{roundHalfUp(value, 0, scale=100)}%"


def rowLabel(view: str, row: StatsRow) -> str:
    if view == VIEW_HOUR:
        return f"{row.key}時台"
    if view == VIEW_WEEKDAY:
        return f"{WEEKDAY_NAMES[row.key]}曜日" if row.key is not None else UNKNOWN_CHARACTER_LABEL
    if row.key is None:
        return UNKNOWN_CHARACTER_LABEL
    return formatCharacter(row.name, row.key)


class StatsTab:
    """成績のタブ。Notebook に置く枠(frame)と、その中の部品を持つ。

    DB の接続と設定は、画面(app.py)が持っているものを関数で受け取る。
    now は「直近N日」の基準の時刻(テストで差し替える)。
    """

    def __init__(
        self,
        parent: ttk.Notebook,
        *,
        get_conn: Callable[[], sqlite3.Connection | None],
        get_config: Callable[[], AppConfig],
        now: Callable[[], datetime],
    ):
        self._get_conn = get_conn
        self._get_config = get_config
        self._now = now
        self._table: StatsTable | None = None
        self._shown_view: str | None = None
        self.frame = ttk.Frame(parent, padding=(8, 8, 8, 4))
        self._buildWidgets()

    def _buildWidgets(self) -> None:
        frame = self.frame
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)

        # 上: 切り口と絞り込み
        filter_row = ttk.Frame(frame)
        filter_row.grid(row=0, column=0, sticky="w", pady=(0, 8))
        ttk.Label(filter_row, text="切り口:").grid(row=0, column=0, padx=(0, 4))
        self.view_var = tk.StringVar(value=DEFAULT_VIEW_FILTER)
        self.view_combo = makeChoiceCombo(
            filter_row,
            self.view_var,
            (label for label, _view in VIEW_FILTERS),
            column=1,
            on_select=self.refresh,
        )
        ttk.Label(filter_row, text="モード:").grid(row=0, column=2, padx=(12, 4))
        self.mode_var = tk.StringVar(value=DEFAULT_MODE_FILTER)
        self.mode_combo = makeChoiceCombo(
            filter_row,
            self.mode_var,
            (label for label, _modes in MODE_FILTERS),
            column=3,
            on_select=self.refresh,
        )
        ttk.Label(filter_row, text="期間:").grid(row=0, column=4, padx=(12, 4))
        self.period_var = tk.StringVar(value=DEFAULT_PERIOD_FILTER)
        self.period_combo = makeChoiceCombo(
            filter_row,
            self.period_var,
            (label for label, _days in PERIOD_FILTERS),
            column=5,
            on_select=self.refresh,
        )
        self.min_games_var = tk.BooleanVar(value=False)
        self.min_games_check = ttk.Checkbutton(
            filter_row,
            text=f"{MIN_GAMES}試合以上だけ",
            variable=self.min_games_var,
            command=self._render,
        )
        self.min_games_check.grid(row=0, column=6, padx=(12, 0))

        # 対象の試合の数などの説明(長くなることがあるので折り返す)
        self.info_var = tk.StringVar()
        info_label = ttk.Label(frame, textvariable=self.info_var, justify="left")
        info_label.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        frame.bind(
            "<Configure>", lambda event: info_label.configure(wraplength=max(event.width - 24, 100))
        )

        table_frame = ttk.Frame(frame)
        table_frame.grid(row=2, column=0, sticky="nsew")
        self.tree = makeTree(table_frame, STATS_COLUMNS, row=0, stretch={"label"})
        heading_font = tkfont.nametofont("TkHeadingFont")
        self.tree.tag_configure(OVERALL_IID, font=heading_font)
        self.sorter = HeadingSorter(
            self.tree,
            STATS_COLUMNS,
            on_change=self._render,
            first_descending=FIRST_DESCENDING_COLUMNS,
        )
        # 1列目の幅の下限(_showColumns を参照)
        self._label_width = self.tree.column("label", "width")
        ttk.Label(frame, text="\n".join(STATS_LEGEND_LINES), justify="left").grid(
            row=3, column=0, sticky="w", pady=(6, 0)
        )

    # ---- 画面(app.py)から呼ぶもの ----

    def refresh(self) -> None:
        """DB の今の内容と、切り口と絞り込みで集計し直す。"""
        conn = self._get_conn()
        if conn is None:
            return
        view = self.selectedView()
        if view != self._shown_view:
            self._applyView(view)
        self._table = computeStats(
            conn,
            view,
            modes=dict(MODE_FILTERS)[self.mode_var.get()],
            since=sinceForPeriod(self.period_var.get(), self._now()),
            exclude_bots=self._get_config().exclude_bots,
        )
        self._render()

    def disable(self) -> None:
        """DB を開けなかったときに、操作できないようにする。"""
        for widget in (self.view_combo, self.mode_combo, self.period_combo):
            widget.configure(state="disabled")
        self.min_games_check.configure(state="disabled")

    def selectedView(self) -> str:
        return dict(VIEW_FILTERS)[self.view_var.get()]

    # ---- 表示 ----

    def _applyView(self, view: str) -> None:
        """切り口を変えたときに、1列目の見出し、出す列、並べ方を切り口に合わせる。"""
        self._shown_view = view
        self.sorter.setHeading("label", LABEL_HEADINGS[view])
        columns = [name for name, *_ in STATS_COLUMNS]
        if view != VIEW_ENEMY_CHARACTER:
            columns.remove(SHARE_COLUMN)
        self._showColumns(columns)
        if view in (VIEW_HOUR, VIEW_WEEKDAY):
            # 時間帯と曜日は、時刻の順に並べる
            self.sorter.setOrder("label", descending=False)
        else:
            self.sorter.setOrder("games", descending=True)

    def _showColumns(self, columns: list[str]) -> None:
        """出す列を変える。表全体の幅は変えずに、足した(外した)列の幅を1列目から引く(に足す)。

        ttk の表は、ウィンドウに合わせて広げた1列目の幅を、列の幅に書き戻す。そのまま列を足すと、
        表が求める幅が足した列の分だけ増えて、ウィンドウが広がる。また、幅を指定して狭めた分は
        余りとして残り、ウィンドウの大きさが変わるまで1列目に配り直されない。そのため、出す列を
        変える前に、1列目の幅を合わせておく(順番を逆にすると、ウィンドウが広がる)。
        """
        tree = self.tree
        shown = tree.cget("displaycolumns")
        if "#all" in shown:
            shown = tree.cget("columns")

        def width(name: str) -> int:
            return tree.column(name, "width")

        added = sum(width(name) for name in columns if name not in shown)
        removed = sum(width(name) for name in shown if name not in columns)
        tree.column("label", width=max(self._label_width, width("label") - added + removed))
        tree.configure(displaycolumns=columns)

    def _render(self) -> None:
        """集計した結果を、並べ方と「5試合以上だけ」に合わせて表に出す。"""
        table = self._table
        tree = self.tree
        tree.delete(*tree.get_children())
        if table is None:
            return
        view = table.view
        rows = table.rows
        hidden = 0
        if self.min_games_var.get():
            shown = [row for row in rows if row.stats.games >= MIN_GAMES]
            hidden = len(rows) - len(shown)
            rows = shown
        tree.insert(
            "",
            "end",
            iid=OVERALL_IID,
            values=self._values(view, table.overall, overall=True),
            tags=(OVERALL_IID,),
        )
        for index, row in enumerate(
            self.sorter.sort(rows, lambda r, c: self._sortValue(view, r, c))
        ):
            tree.insert("", "end", iid=str(index), values=self._values(view, row))
        self.info_var.set(self._describe(table, hidden))

    def _values(self, view: str, row: StatsRow, *, overall: bool = False) -> tuple[str, ...]:
        stats = row.stats
        return (
            OVERALL_LABEL if overall else rowLabel(view, row),
            str(stats.games),
            "-" if overall else formatRate(row.share),
            formatAverage(stats.avg_rank),
            formatRate(stats.win_rate),
            formatRate(stats.top3_rate),
        )

    def _sortValue(self, view: str, row: StatsRow, column: str) -> Any:
        stats = row.stats
        if column == "label":
            if view in (VIEW_HOUR, VIEW_WEEKDAY) or row.key is None:
                return row.key
            return rowLabel(view, row)
        return {
            "games": stats.games,
            "share": row.share,
            "avg_rank": stats.avg_rank,
            "win_rate": stats.win_rate,
            "top3_rate": stats.top3_rate,
        }[column]

    def _describe(self, table: StatsTable, hidden: int) -> str:
        games = table.overall.stats.games
        if games == 0:
            conn = self._get_conn()
            if conn is not None and repo.countMyGames(conn) == 0:
                return NO_GAMES_MESSAGE
            return "この条件で数える試合はありません。モードか期間を変えてください"
        if table.view in PARTICIPANT_VIEWS:
            bot_note = "bot を除く" if self._get_config().exclude_bots else "bot を含む"
            text = (
                f"対象: 参加者を取得済みで、自分の順位がある試合 {games} 件"
                f"(同じキャラが2人いても1試合と数えます。{bot_note})"
            )
        else:
            text = f"対象: 自分の順位がある試合 {games} 件(Cobalt は数えません)"
        if hidden:
            text += f"。試合数が{MIN_GAMES}未満の {hidden} 行を隠しています"
        return text
