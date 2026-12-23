"""試合の履歴の「ビルド」の表示。docs/PLAN_STATS.md 4.5節(S2-4)。

試合の履歴のタブ(history_tab.py)の中に置く部品。絞り込みと選んだ試合は、試合の履歴のタブが持ち、
「試合」の表示と共通にする。
- 試合ごとのビルドを表に並べる。列は、日時、順位、キャラ、装備(部位ごとに1列)、コアの特性。
  装備を部位ごとに見比べられるように、装備は1列にまとめない。キャラの列は、キャラの絞り込みが
  「すべて」のときだけ出す。
- 表の下に、選んだ試合のビルドをすべて出す(武器と熟練度のレベル、戦術スキル、装備、特性、
  スキルの上げ順)。表で名前が切れても、ここで全部見られる。
- 見出しをクリックすると並べ替える。既定は日時の新しい順。
- 行をダブルクリックするか Enter を押すと、on_open を呼ぶ(「試合」の表示の「自分の成績」で開く)。
"""

import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any

from er_encounter_search.core.build_list import BuildGame, BuildList
from er_encounter_search.core.own_stats_view import EQUIPMENT_SLOTS, MISSING, BuildView
from er_encounter_search.display import formatCharacter, formatDtm, formatMode, formatRank
from er_encounter_search.gui.widgets import (
    TAG_LABEL,
    ColumnSpec,
    HeadingSorter,
    TextLine,
    makeReadOnlyText,
    makeTree,
    setDisplayColumns,
    setTextLines,
)

# 装備の列の名前(位置の番号から)
SLOT_COLUMNS = tuple((f"slot{slot}", label) for slot, label in EQUIPMENT_SLOTS)
# 表の列。装備とコアの特性は、余った幅を分け合って広がる(stretch)
BUILD_COLUMNS: tuple[ColumnSpec, ...] = (
    ("dtm", "日時", "2026-12-14 21:03", "w"),
    ("rank", "順位", "#10", "w"),
    ("character", "キャラ", "アアアアアア", "w"),
    *((name, label, "アアアアアアアア", "w") for name, label in SLOT_COLUMNS),
    ("trait", "特性(コア)", "アアアアアアアア", "w"),
)
COLUMN_NAMES = tuple(name for name, *_ in BUILD_COLUMNS)
STRETCH_COLUMNS = (*(name for name, _label in SLOT_COLUMNS), "trait")
# 初めてクリックしたときに大きい順にする列(日時は新しい順から)
FIRST_DESCENDING_COLUMNS = ("dtm",)
# 表が求める行の数。下の欄と凡例があるので、ほかの表(14行)より少なくして、ウィンドウを
# 高くしない。表は、残りの高さに合わせて広がる
TREE_ROWS = 12

# 下の欄の行の数。4行に、長い装備や特性が折り返す1行を足す
DETAIL_LINES = 5
# 下の欄の、呼び名と内容のあいだ、武器と戦術スキルのあいだ(ピクセル)
LABEL_GAP = 20
COLUMN_GAP = 32
DETAIL_LABELS = ("武器", "装備", "特性", "スキル")
TACTICAL_LABEL = "戦術スキル"
# 武器(熟練度の名前とレベル)の幅を決める見本。これより長いと、戦術スキルが右にずれる
WEAPON_SAMPLE = "アアアアアアアアア Lv20"
TAG_DETAIL = "detail"
EQUIPMENT_SEPARATOR = " / "

NO_SELECTION_MESSAGE = "表の試合を選ぶと、その試合のビルドをすべて出します"
OPEN_GAME_HINT = "行をダブルクリック(または Enter)すると、「試合」の表示で開きます"
BUILD_LEGEND_LINES = (
    "凡例",
    "  装備: 試合の終わりの装備。名前が切れているときは、行を選ぶと表の下に全部出します",
    "  スキル: 上げた順。T はパッシブ、D は武器のスキル、? は番号から読み取れなかったスキル",
)


def _sortableName(name: str) -> str | None:
    """名前で並べ替えるときの値。値がない(「—」)なら None(向きに関係なく最後に置く)。"""
    return None if name == MISSING else name


def detailLines(build: BuildView) -> list[TextLine]:
    """下の欄の行: 武器と戦術スキル、装備(部位ごとに区切る)、特性、スキルの上げ順。"""
    label = (TAG_LABEL,)
    equipment: list[tuple[str, tuple[str, ...]]] = [("装備", label), ("\t", ())]
    for index, (slot, name) in enumerate(build.equipment):
        if index:
            equipment.append((EQUIPMENT_SEPARATOR, ()))
        equipment += [(slot, label), (" ", ()), (name, ())]
    return [
        (
            TAG_DETAIL,
            [
                ("武器", label),
                ("\t", ()),
                (build.weapon, ()),
                ("\t", ()),
                (TACTICAL_LABEL, label),
                ("\t", ()),
                (build.tactical, ()),
            ],
        ),
        (TAG_DETAIL, equipment),
        (TAG_DETAIL, [("特性", label), ("\t", ()), (build.traits, ())]),
        (TAG_DETAIL, [("スキル", label), ("\t", ()), (build.skills, ())]),
    ]


class BuildPanel:
    """「ビルド」の表示。parent に置く枠(frame)と、その中の部品を持つ。

    on_select は、表で試合を選んだときに呼ぶ関数、on_open は、行をダブルクリックしたときに呼ぶ
    関数(どちらも引数は game_id)。
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_select: Callable[[int], None],
        on_open: Callable[[int], None],
    ):
        self._on_select = on_select
        self._on_open = on_open
        self._list: BuildList | None = None
        self._games: dict[int, BuildGame] = {}
        self._selected_game_id: int | None = None
        self.frame = ttk.Frame(parent)
        self._buildWidgets()

    def _buildWidgets(self) -> None:
        frame = self.frame
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        # 上: 表の説明(成績がない試合の数や、試合がない理由)
        self.title_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.title_var).grid(row=0, column=0, sticky="w", pady=(0, 4))

        table_frame = ttk.Frame(frame)
        table_frame.grid(row=1, column=0, sticky="nsew")
        self.tree = makeTree(
            table_frame, BUILD_COLUMNS, row=0, stretch=set(STRETCH_COLUMNS), height=TREE_ROWS
        )
        self.tree.bind("<<TreeviewSelect>>", self.onGameSelect)
        self.tree.bind("<Double-1>", self.onGameActivate)
        self.tree.bind("<Return>", self.onGameActivate)
        self.sorter = HeadingSorter(
            self.tree,
            BUILD_COLUMNS,
            on_change=self._render,
            first_descending=FIRST_DESCENDING_COLUMNS,
        )
        self.sorter.setOrder("dtm", descending=True)
        # 列の幅の下限。表は、キャラの列も出した幅(いちばん広い)で作っておき、キャラの列を
        # 外したら、その幅を装備と特性の列に配る(widgets.setDisplayColumns を参照)
        self._min_widths = {name: self.tree.column(name, "width") for name in STRETCH_COLUMNS}

        # 下: 選んだ試合のビルド。見出しの右の空いたところに、試合を開く操作の案内
        # (行を増やさないように、ここに置く)
        detail_title_row = ttk.Frame(frame)
        detail_title_row.grid(row=2, column=0, sticky="ew", pady=(8, 2))
        detail_title_row.columnconfigure(0, weight=1)
        self.detail_title_var = tk.StringVar(value=NO_SELECTION_MESSAGE)
        ttk.Label(detail_title_row, textvariable=self.detail_title_var).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(detail_title_row, text=OPEN_GAME_HINT).grid(
            row=0, column=1, sticky="e", padx=(12, 0)
        )
        self.detail_text = self._buildDetail(frame)
        self.detail_text.grid(row=3, column=0, sticky="ew")
        ttk.Label(frame, text="\n".join(BUILD_LEGEND_LINES), justify="left").grid(
            row=4, column=0, sticky="w", pady=(6, 0)
        )

    def _buildDetail(self, parent: ttk.Frame) -> tk.Text:
        """下の欄。呼び名と内容をタブの位置でそろえ、折り返した行は内容の位置から始める。"""
        body_font = tkfont.nametofont("TkDefaultFont")
        text = makeReadOnlyText(parent, height=DETAIL_LINES)
        label_width = max(body_font.measure(label) for label in DETAIL_LABELS) + LABEL_GAP
        weapon_width = body_font.measure(WEAPON_SAMPLE) + COLUMN_GAP
        tactical_width = body_font.measure(TACTICAL_LABEL) + LABEL_GAP
        text.tag_configure(
            TAG_DETAIL,
            tabs=(
                label_width,
                label_width + weapon_width,
                label_width + weapon_width + tactical_width,
            ),
            lmargin2=label_width,
        )
        return text

    def detailText(self) -> str:
        """下の欄の文字(テストと確認用)。"""
        return self.detail_text.get("1.0", "end-1c")

    # ---- 試合の履歴のタブから呼ぶもの ----

    def show(
        self,
        build_list: BuildList | None,
        *,
        title: str,
        show_character: bool,
        selected_game_id: int | None,
    ) -> int | None:
        """一覧を出す。選んでいた試合が一覧にあれば選んだままにし、その game_id を返す。

        一覧になければ、選択を外して None を返す。

        show_character: キャラの列を出すか(キャラの絞り込みが「すべて」のとき)。
        """
        columns = [name for name in COLUMN_NAMES if show_character or name != "character"]
        if list(self._displayedColumns()) != columns:
            setDisplayColumns(
                self.tree, columns, absorb=STRETCH_COLUMNS, min_widths=self._min_widths
            )
        self.title_var.set(title)
        self._list = build_list
        self._selected_game_id = selected_game_id
        self._render()
        return self._selected_game_id

    def _displayedColumns(self) -> tuple[str, ...]:
        shown = self.tree.cget("displaycolumns")
        return tuple(self.tree.cget("columns")) if "#all" in shown else tuple(shown)

    # ---- 表 ----

    def _render(self) -> None:
        """一覧を、並べ方に合わせて表に出す。選んでいた試合が残っていれば、選んだままにする。"""
        tree = self.tree
        tree.delete(*tree.get_children())
        games = self._list.games if self._list is not None else []
        self._games = {game.game_id: game for game in games}
        for game in self.sorter.sort(games, _sortValue):
            tree.insert("", "end", iid=str(game.game_id), values=_rowValues(game))
        if self._selected_game_id in self._games:
            iid = str(self._selected_game_id)
            tree.selection_set(iid)
            tree.see(iid)
            self._showDetail(self._selected_game_id)
        else:
            self._clearDetail()

    def onGameSelect(self, _event: object = None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        try:
            game_id = int(selection[0])
        except ValueError:
            return
        if game_id in self._games:
            self._showDetail(game_id)
            self._on_select(game_id)

    def onGameActivate(self, event: tk.Event | None = None) -> str | None:
        """行をダブルクリックしたか、Enter を押したときに、その試合を開く。

        見出しや空いたところをダブルクリックしたときは、何もしない(前に選んだ行を開かないように)。
        """
        tree = self.tree
        if event is not None and event.type == tk.EventType.ButtonPress:
            if tree.identify_region(event.x, event.y) not in ("cell", "tree"):
                return None
        selection = tree.selection()
        if not selection:
            return None
        try:
            game_id = int(selection[0])
        except ValueError:
            return None
        self._on_open(game_id)
        return "break"

    # ---- 下の欄 ----

    def _showDetail(self, game_id: int) -> None:
        game = self._games[game_id]
        self._selected_game_id = game_id
        self.detail_title_var.set(
            f"{formatDtm(game.start_dtm)} {formatMode(game.matching_mode)} "
            f"{formatRank(game.game_rank)} の試合のビルド"
        )
        setTextLines(self.detail_text, detailLines(game.build))

    def _clearDetail(self) -> None:
        self._selected_game_id = None
        self.detail_title_var.set(NO_SELECTION_MESSAGE)
        setTextLines(self.detail_text, [])


def _rowValues(game: BuildGame) -> tuple[str, ...]:
    build = game.build
    return (
        formatDtm(game.start_dtm),
        formatRank(game.game_rank),
        formatCharacter(game.character_name, game.character_num),
        *(name for _slot, name in build.equipment),
        build.core_trait,
    )


def _sortValue(game: BuildGame, column: str) -> Any:
    if column == "dtm":
        return datetime.fromisoformat(game.start_dtm)
    if column == "rank":
        return game.game_rank
    if column == "character":
        return formatCharacter(game.character_name, game.character_num)
    if column == "trait":
        return _sortableName(game.build.core_trait)
    slot = [name for name, _label in SLOT_COLUMNS].index(column)
    return _sortableName(game.build.equipment[slot][1])
