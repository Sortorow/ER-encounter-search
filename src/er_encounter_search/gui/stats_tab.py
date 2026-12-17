"""成績のタブ。docs/PLAN_STATS.md 3.2節と4.5節。

- 切り口を選んで集計する。順位の切り口(自分のキャラ、味方のキャラ、敵のキャラ、パーティの人数、
  時間帯、曜日)は自分の順位を、回数の切り口(自分が倒したキャラ、自分を倒したキャラ)は回数を出す。
- 自分のキャラの切り口には、自分の成績がある試合だけで出した、1試合あたりのキル、アシスト、デス、
  ダメージも出す。
- 一番上に「全体」の行(比べる基準)。見出しをクリックすると並べ替える(全体の行は上のまま)。
- 絞り込みはモード(Cobalt は選べない)と期間。「5試合以上だけ」で、試合数の少ない行を隠す。
- 凡例は切り口に合わせて変える。行の数はそろえて、切り口を変えても画面の高さが変わらないようにする。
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
    COUNT_VIEWS,
    PARTICIPANT_VIEWS,
    VIEW_ALLY_CHARACTER,
    VIEW_ENEMY_CHARACTER,
    VIEW_HOUR,
    VIEW_KILLED,
    VIEW_KILLED_BY,
    VIEW_MY_CHARACTER,
    VIEW_PARTY,
    VIEW_WEEKDAY,
    CountRow,
    CountTable,
    OwnAverages,
    StatsRow,
    StatsTable,
    computeCounts,
    computeStats,
)
from er_encounter_search.display import formatCharacter, formatParty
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
    ("自分が倒したキャラ", VIEW_KILLED),
    ("自分を倒したキャラ", VIEW_KILLED_BY),
    ("パーティの人数", VIEW_PARTY),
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
    ("avg_kills", "平均キル", "99.9", "e"),
    ("avg_assists", "平均アシスト", "99.9", "e"),
    ("avg_deaths", "平均デス", "99.9", "e"),
    ("avg_damage", "平均ダメージ", "99,999", "e"),
    # 回数の見出しは切り口で変える(COUNT_HEADINGS)。幅は長いほうの見出しで決める
    ("count", "倒された回数", "9999", "e"),
    ("count_share", "全体に占める割合", "100%", "e"),
    ("appeared", "敵にいた試合", "9999", "e"),
)
COLUMN_NAMES = tuple(name for name, *_ in STATS_COLUMNS)
RANK_COLUMNS = ("label", "games", "avg_rank", "win_rate", "top3_rate")
COUNT_COLUMNS = ("label", "count", "count_share", "appeared")
# 切り口ごとに出す列
VIEW_COLUMNS = {
    VIEW_MY_CHARACTER: (*RANK_COLUMNS, "avg_kills", "avg_assists", "avg_deaths", "avg_damage"),
    VIEW_ALLY_CHARACTER: RANK_COLUMNS,
    VIEW_ENEMY_CHARACTER: ("label", "games", "share", "avg_rank", "win_rate", "top3_rate"),
    VIEW_KILLED: COUNT_COLUMNS,
    VIEW_KILLED_BY: COUNT_COLUMNS,
    VIEW_PARTY: RANK_COLUMNS,
    VIEW_HOUR: RANK_COLUMNS,
    VIEW_WEEKDAY: RANK_COLUMNS,
}
# 表を作ったときに出しておく切り口(列の幅の合計がいちばん大きい)。ほかの切り口では、
# 外した列の幅を1列目に足すので、表の幅(とウィンドウの幅)はこの切り口で決まる
WIDEST_VIEW = VIEW_MY_CHARACTER
# 1列目の見出し(切り口ごと)
LABEL_HEADINGS = {
    VIEW_MY_CHARACTER: "キャラ",
    VIEW_ALLY_CHARACTER: "味方のキャラ",
    VIEW_ENEMY_CHARACTER: "敵のキャラ",
    VIEW_KILLED: "倒したキャラ",
    VIEW_KILLED_BY: "自分を倒したキャラ",
    VIEW_PARTY: "パーティ",
    VIEW_HOUR: "時間帯",
    VIEW_WEEKDAY: "曜日",
}
COUNT_HEADINGS = {VIEW_KILLED: "倒した回数", VIEW_KILLED_BY: "倒された回数"}
# 1列目の順(人数、時刻)に並べる切り口。ほかは試合数か回数の多い順
ORDERED_VIEWS = frozenset({VIEW_PARTY, VIEW_HOUR, VIEW_WEEKDAY})
# 初めてクリックしたときに大きい順にする列(多い、高いほうを先に見たい列)。
# 平均順位と平均デスは、小さいほうがよいので小さい順から
FIRST_DESCENDING_COLUMNS = (
    "games",
    "share",
    "win_rate",
    "top3_rate",
    "avg_kills",
    "avg_assists",
    "avg_damage",
    "count",
    "count_share",
    "appeared",
)
WEEKDAY_NAMES = ("月", "火", "水", "木", "金", "土", "日")
OVERALL_LABEL = "全体"
OVERALL_IID = "overall"
UNKNOWN_CHARACTER_LABEL = "不明"
NO_AVERAGES = OwnAverages(0, None, None, None, None)

NO_GAMES_MESSAGE = "自分の試合のデータがありません。[同期] を押してください"
NO_MATCHING_GAMES_MESSAGE = "この条件で数える試合はありません。モードか期間を変えてください"
NO_STATS_GAMES_MESSAGE = (
    "この条件で、自分の成績がある試合はありません。モードか期間を変えてください"
    "(API が返す直近90日より前の試合には、成績がありません)"
)

# 凡例(切り口ごと)
_RANK_LEGEND_TITLE = "凡例(平均順位、1位率、3位以内率は、自分のチームの順位)"
_OVERALL_LEGEND = "  全体: 対象の試合すべて。各行と比べる基準です"
_MIXED_MODES_LEGEND = (
    "  Normal には7チームの試合があるので、Normal と Rank を混ぜた平均順位は少しずれます"
)
_APPEARED_LEGEND = (
    "  敵にいた試合: そのキャラが敵にいた試合の数(参加者を取得済みの試合で数えます。bot も含みます)"
)
VIEW_LEGENDS: dict[str, tuple[str, ...]] = {
    VIEW_MY_CHARACTER: (
        _RANK_LEGEND_TITLE,
        _OVERALL_LEGEND,
        "  平均キル、平均アシスト、平均デス、平均ダメージ: 1試合あたり。"
        "自分の成績がある試合だけで出します",
        _MIXED_MODES_LEGEND,
    ),
    VIEW_ALLY_CHARACTER: (
        _RANK_LEGEND_TITLE,
        _OVERALL_LEGEND,
        "  味方のキャラ: そのキャラが味方にいた試合での、自分の順位",
        _MIXED_MODES_LEGEND,
    ),
    VIEW_ENEMY_CHARACTER: (
        _RANK_LEGEND_TITLE,
        _OVERALL_LEGEND,
        "  敵のキャラ: そのキャラが敵にいた試合での、自分の順位",
        "  敵にいた割合: 対象の試合のうち、そのキャラが敵にいた試合の割合",
        _MIXED_MODES_LEGEND,
    ),
    VIEW_KILLED: (
        "凡例",
        "  全体: 対象の試合すべての合計",
        "  倒した回数: 自分がそのキャラを倒した回数(bot を倒した分も入ります)",
        "  全体に占める割合: 倒した回数の合計のうち、そのキャラの分",
        _APPEARED_LEGEND,
    ),
    VIEW_KILLED_BY: (
        "凡例",
        "  全体: 対象の試合すべての合計",
        "  倒された回数: 自分がそのキャラに倒された回数(bot に倒された分も入ります)",
        "  全体に占める割合: 倒された回数の合計のうち、そのキャラの分",
        _APPEARED_LEGEND,
    ),
    VIEW_PARTY: (
        _RANK_LEGEND_TITLE,
        _OVERALL_LEGEND,
        "  パーティの人数: 自分がマッチングに入ったときの人数。自分の成績がない試合は「不明」",
        _MIXED_MODES_LEGEND,
    ),
    VIEW_HOUR: (
        _RANK_LEGEND_TITLE,
        _OVERALL_LEGEND,
        "  時間帯: 試合の開始時刻で分けます(API が返した時刻のまま)",
        _MIXED_MODES_LEGEND,
    ),
    VIEW_WEEKDAY: (
        _RANK_LEGEND_TITLE,
        _OVERALL_LEGEND,
        "  曜日: 試合の開始日で分けます(API が返した時刻のまま)",
        _MIXED_MODES_LEGEND,
    ),
}
# 凡例の行の数(いちばん多い切り口に合わせる)
LEGEND_LINES = max(len(lines) for lines in VIEW_LEGENDS.values())


def legendText(view: str) -> str:
    """凡例の文字。行が少ない切り口は、空白の行で LEGEND_LINES 行にそろえる。"""
    lines = list(VIEW_LEGENDS[view])
    lines += [" "] * (LEGEND_LINES - len(lines))
    return "\n".join(lines)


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


def formatAmount(value: float | None) -> str:
    """量(ダメージなど)。整数に四捨五入して、3桁ごとにカンマを入れる。"""
    return "-" if value is None else f"{int(roundHalfUp(value, 0)):,}"


def rowLabel(view: str, row: StatsRow | CountRow) -> str:
    if view == VIEW_HOUR:
        return f"{row.key}時台"
    if view == VIEW_WEEKDAY:
        return f"{WEEKDAY_NAMES[row.key]}曜日" if row.key is not None else UNKNOWN_CHARACTER_LABEL
    if row.key is None:
        return UNKNOWN_CHARACTER_LABEL
    if view == VIEW_PARTY:
        return formatParty(row.key)
    return formatCharacter(row.name, row.key)


def rowGames(row: StatsRow | CountRow) -> int:
    """「5試合以上だけ」で比べる試合の数。回数の切り口では、そのキャラが敵にいた試合の数。"""
    if isinstance(row, CountRow):
        return row.appeared or 0
    return row.stats.games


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
        self._table: StatsTable | CountTable | None = None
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
        ttk.Label(filter_row, text="表示:").grid(row=0, column=0, padx=(0, 4))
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
        # 初めは、列がいちばん多い切り口の列だけを出す(すべての列を出すと、その幅の合計で
        # 表が求める幅が決まり、ウィンドウが広がるため。_showColumns を参照)
        self.tree.configure(displaycolumns=VIEW_COLUMNS[WIDEST_VIEW])
        # 1列目の幅の下限(_showColumns を参照)
        self._label_width = self.tree.column("label", "width")
        self.legend_var = tk.StringVar(value=legendText(WIDEST_VIEW))
        ttk.Label(frame, textvariable=self.legend_var, justify="left").grid(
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
        modes = dict(MODE_FILTERS)[self.mode_var.get()]
        since = sinceForPeriod(self.period_var.get(), self._now())
        if view in COUNT_VIEWS:
            self._table = computeCounts(conn, view, modes=modes, since=since)
        else:
            self._table = computeStats(
                conn,
                view,
                modes=modes,
                since=since,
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
        """切り口を変えたときに、見出し、出す列、並べ方、凡例を切り口に合わせる。"""
        self._shown_view = view
        self.sorter.setHeading("label", LABEL_HEADINGS[view])
        if view in COUNT_HEADINGS:
            self.sorter.setHeading("count", COUNT_HEADINGS[view])
        self._showColumns(list(VIEW_COLUMNS[view]))
        if view in ORDERED_VIEWS:
            # パーティの人数、時間帯、曜日は、人数や時刻の順に並べる
            self.sorter.setOrder("label", descending=False)
        elif view in COUNT_VIEWS:
            self.sorter.setOrder("count", descending=True)
        else:
            self.sorter.setOrder("games", descending=True)
        self.legend_var.set(legendText(view))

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
        rows: list[StatsRow] | list[CountRow] = table.rows
        hidden = 0
        if self.min_games_var.get():
            shown = [row for row in rows if rowGames(row) >= MIN_GAMES]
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

    def _cells(
        self, view: str, row: StatsRow | CountRow, *, overall: bool = False
    ) -> dict[str, tuple[str, Any]]:
        """列ごとの (表示する文字, 並べ替えで比べる値)。その切り口で使わない列は空。"""
        cells: dict[str, tuple[str, Any]] = dict.fromkeys(COLUMN_NAMES, ("", None))
        cells["label"] = (OVERALL_LABEL if overall else rowLabel(view, row), None)
        if isinstance(row, CountRow):
            cells["count"] = (str(row.count), row.count)
            cells["count_share"] = (formatRate(row.share), row.share)
            cells["appeared"] = ("-" if row.appeared is None else str(row.appeared), row.appeared)
            return cells
        stats = row.stats
        averages = row.averages or NO_AVERAGES
        cells["games"] = (str(stats.games), stats.games)
        cells["share"] = ("-" if overall else formatRate(row.share), row.share)
        cells["avg_rank"] = (formatAverage(stats.avg_rank), stats.avg_rank)
        cells["win_rate"] = (formatRate(stats.win_rate), stats.win_rate)
        cells["top3_rate"] = (formatRate(stats.top3_rate), stats.top3_rate)
        cells["avg_kills"] = (formatAverage(averages.kills), averages.kills)
        cells["avg_assists"] = (formatAverage(averages.assists), averages.assists)
        cells["avg_deaths"] = (formatAverage(averages.deaths), averages.deaths)
        cells["avg_damage"] = (formatAmount(averages.damage), averages.damage)
        return cells

    def _values(
        self, view: str, row: StatsRow | CountRow, *, overall: bool = False
    ) -> tuple[str, ...]:
        cells = self._cells(view, row, overall=overall)
        return tuple(cells[name][0] for name in COLUMN_NAMES)

    def _sortValue(self, view: str, row: StatsRow | CountRow, column: str) -> Any:
        if column == "label":
            if view in ORDERED_VIEWS or row.key is None:
                return row.key
            return rowLabel(view, row)
        return self._cells(view, row)[column][1]

    def _describe(self, table: StatsTable | CountTable, hidden: int) -> str:
        if isinstance(table, CountTable):
            text = self._describeCounts(table)
            games_label = "敵にいた試合"
        else:
            text = self._describeRanks(table)
            games_label = "試合数"
        if text is None:
            return self._describeEmpty(table)
        if hidden:
            text += f"。{games_label}が{MIN_GAMES}未満の {hidden} 行を隠しています"
        return text

    def _describeEmpty(self, table: StatsTable | CountTable) -> str:
        conn = self._get_conn()
        if conn is not None and repo.countMyGames(conn) == 0:
            return NO_GAMES_MESSAGE
        return (
            NO_STATS_GAMES_MESSAGE if isinstance(table, CountTable) else NO_MATCHING_GAMES_MESSAGE
        )

    def _describeRanks(self, table: StatsTable) -> str | None:
        games = table.overall.stats.games
        if games == 0:
            return None
        if table.view in PARTICIPANT_VIEWS:
            bot_note = "bot を除く" if self._get_config().exclude_bots else "bot を含む"
            return (
                f"対象: 参加者を取得済みで、自分の順位がある試合 {games} 件"
                f"(同じキャラが2人いても1試合と数えます。{bot_note})"
            )
        text = f"対象: 自分の順位がある試合 {games} 件(Cobalt は数えません)"
        if table.view == VIEW_MY_CHARACTER:
            with_stats = (table.overall.averages or NO_AVERAGES).games
            text += f"。平均キルなどは、成績がある試合 {with_stats} / {games} 件で出します"
        elif table.view == VIEW_PARTY:
            known = sum(row.stats.games for row in table.rows if row.key is not None)
            text += f"。人数が分かるのは、成績がある試合 {known} 件です"
        return text

    def _describeCounts(self, table: CountTable) -> str | None:
        if table.games == 0:
            return None
        return (
            f"対象: 自分の成績がある試合 {table.games} 件(Cobalt は数えません)。"
            f"敵にいた試合は、そのうち参加者を取得済みの {table.participant_games} 件で数えます"
        )
