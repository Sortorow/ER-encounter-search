"""画面のタブで共通に使う部品。"""

import math
import tkinter as tk
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any, Protocol

# 列の幅に足す余白(ピクセル)
COLUMN_PADDING = 20
# 表の高さ(行数)。高 DPI の小さめの画面にも収まるように
TREE_HEIGHT_ROWS = 14

# 表の列: (列の名前, 見出し, 幅を決めるための見本の文字列, 寄せ)
type ColumnSpec = tuple[str, str, str, str]
# 読み取り専用の文字の欄の1行: (行のタグ, [(文字, 文字のタグ)])。行のタグでタブの位置などを決める
type TextLine = tuple[str, list[tuple[str, tuple[str, ...]]]]

# 期間の絞り込み(試合の履歴、成績、ビルドで共通): (表示, 日数。None なら全部)
PERIOD_FILTERS: tuple[tuple[str, int | None], ...] = (
    ("直近7日", 7),
    ("直近30日", 30),
    ("直近90日", 90),
    ("すべて", None),
)
DEFAULT_PERIOD_FILTER = "直近90日"
ALL_FILTER = "すべて"
# 順位を数えるタブ(成績、ビルド)のモードの絞り込み: (表示, モードの番号の組)。
# Cobalt は順位の意味が違うので選べない(PLAN_STATS.md 3.2節)
RANKED_MODE_FILTERS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("Normal と Rank", (2, 3)),
    ("Normal", (2,)),
    ("Rank", (3,)),
)
DEFAULT_RANKED_MODE_FILTER = "Normal と Rank"

# 読み取り専用の文字の欄の、呼び名の色と、呼び名のタグ
LABEL_COLOR = "#555555"
TAG_LABEL = "label"


class Tab(Protocol):
    """Notebook に置くタブ。画面(app.py)は、開いたときと同期の後に refresh を呼ぶ。"""

    frame: ttk.Frame

    def refresh(self) -> None: ...


def makeTree(
    parent: ttk.Frame,
    columns: tuple[ColumnSpec, ...],
    *,
    row: int,
    stretch: set[str],
    height: int = TREE_HEIGHT_ROWS,
) -> ttk.Treeview:
    """見出し付きの表と縦のスクロールバーを置く。列の幅は文字の大きさから決める。

    height は、表が求める行の数。置いた場所が広ければ、それに合わせて広がる。
    """
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(row, weight=1)
    tree = ttk.Treeview(
        parent,
        columns=[name for name, *_ in columns],
        show="headings",
        selectmode="browse",
        height=height,
    )
    body_font = tkfont.nametofont("TkDefaultFont")
    heading_font = tkfont.nametofont("TkHeadingFont")
    for name, heading, sample, anchor in columns:
        width = max(heading_font.measure(heading), body_font.measure(sample)) + COLUMN_PADDING
        tree.heading(name, text=heading, anchor=anchor)
        tree.column(name, width=width, minwidth=40, anchor=anchor, stretch=name in stretch)
    scrollbar = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    tree.grid(row=row, column=0, sticky="nsew")
    scrollbar.grid(row=row, column=1, sticky="ns")
    return tree


def setDisplayColumns(
    tree: ttk.Treeview,
    columns: Sequence[str],
    *,
    absorb: Sequence[str],
    min_widths: Mapping[str, int],
) -> None:
    """出す列を変える。表全体の幅は変えずに、足した(外した)列の幅を absorb の列から引く(に足す)。

    ttk の表は、ウィンドウに合わせて広げた列の幅を、列の幅に書き戻す。そのまま列を足すと、
    表が求める幅が足した列の分だけ増えて、ウィンドウが広がる。また、幅を指定して狭めた分は
    余りとして残り、ウィンドウの大きさが変わるまで列に配り直されない。そのため、出す列を
    変える前に、absorb の列の幅を合わせておく(順番を逆にすると、ウィンドウが広がる)。
    absorb の列が複数なら、増減を均等に分ける。割り切れない分は、増やすときも減らすときも
    前の列から1ずつ割り当てる(列を外して戻したときに、元の幅に戻るように)。
    どの列も min_widths より狭くはしない。下限で引けなかった分は、まだ余裕のある列から引く。
    """
    shown = tree.cget("displaycolumns")
    if "#all" in shown:
        shown = tree.cget("columns")

    def width(name: str) -> int:
        return tree.column(name, "width")

    added = sum(width(name) for name in columns if name not in shown)
    removed = sum(width(name) for name in shown if name not in columns)
    targets = [name for name in absorb if name in columns]
    if targets:
        total = removed - added
        sign = 1 if total >= 0 else -1
        share, rest = divmod(abs(total), len(targets))
        shortfall = 0
        for index, name in enumerate(targets):
            new_width = width(name) + sign * (share + (1 if index < rest else 0))
            lowest = min_widths.get(name, 0)
            if new_width < lowest:
                shortfall += lowest - new_width
                new_width = lowest
            tree.column(name, width=new_width)
        for name in targets:
            if shortfall <= 0:
                break
            take = min(shortfall, width(name) - min_widths.get(name, 0))
            if take > 0:
                tree.column(name, width=width(name) - take)
                shortfall -= take
    tree.configure(displaycolumns=list(columns))


def makeChoiceCombo(
    parent: ttk.Frame,
    variable: tk.StringVar,
    labels: Iterable[str],
    *,
    column: int,
    on_select: Callable[[], None],
) -> ttk.Combobox:
    """選ぶだけの(入力できない)ドロップダウンを、parent の0行目の column 列に置く。"""
    values = list(labels)
    # 幅は「0」の文字の数で指定する。全角の文字があっても切れないように、実際の幅から決める
    body_font = tkfont.nametofont("TkDefaultFont")
    widest = max(body_font.measure(label) for label in values)
    combo = ttk.Combobox(
        parent,
        textvariable=variable,
        values=values,
        state="readonly",
        width=math.ceil(widest / body_font.measure("0")) + 1,
    )
    combo.grid(row=0, column=column)
    combo.bind("<<ComboboxSelected>>", lambda _event: on_select())
    return combo


def makeReadOnlyText(parent: ttk.Frame, *, height: int) -> tk.Text:
    """文字を選んで写せる、読み取り専用の文字の欄(行の数は height で固定)。

    幅は置いた場所に合わせて広げる(文字数でウィンドウの幅を決めないため)。
    呼び名のタグ(TAG_LABEL)は灰色にする。書き込みは setTextLines で行う。
    """
    body_font = tkfont.nametofont("TkDefaultFont")
    text = tk.Text(
        parent,
        height=height,
        width=1,
        wrap="char",
        font=body_font,
        relief="flat",
        borderwidth=0,
        highlightthickness=0,
        background=ttk.Style().lookup("TFrame", "background") or "SystemButtonFace",
        cursor="arrow",
    )
    text.tag_configure(TAG_LABEL, foreground=LABEL_COLOR)
    text.configure(state="disabled")
    return text


def setTextLines(text: tk.Text, lines: list[TextLine]) -> None:
    """読み取り専用の文字の欄の中身を、lines に入れ替える。"""
    text.configure(state="normal")
    text.delete("1.0", "end")
    for index, (line_tag, segments) in enumerate(lines):
        if index:
            text.insert("end", "\n")
        for content, tags in segments:
            text.insert("end", content, (*tags, line_tag) if line_tag else tags)
    text.configure(state="disabled")


def sinceForPeriod(label: str, now: datetime) -> str | None:
    """期間の絞り込みの表示から、その日時より後を数える基準の日時(ISO 8601)を返す。"""
    days = dict(PERIOD_FILTERS).get(label)
    if days is None:
        return None
    return (now - timedelta(days=days)).isoformat()


class HeadingSorter:
    """表の見出しをクリックすると、その列で並べ替える(docs/PLAN_STATS.md 2章)。

    - 並べ替えは、表示の文字列ではなく、タブが渡す値で比べる(数や率を正しく並べるため)。
    - 同じ列をもう一度クリックすると、向きが変わる。初めてクリックした列の向きは、
      first_descending に入っていれば大きい順、そうでなければ小さい順。
    - 値が None の行は、向きに関係なく最後に置く。値が同じ行は、渡した順のまま。
    - 並べ替えている列の見出しに、向きの印(▲ 小さい順、▼ 大きい順)を付ける。
    - 表を作り直すのはタブの役目。並べ方が変わったら on_change を呼ぶ。
    """

    ARROWS = {False: " ▲", True: " ▼"}

    def __init__(
        self,
        tree: ttk.Treeview,
        columns: tuple[ColumnSpec, ...],
        *,
        on_change: Callable[[], None],
        first_descending: Iterable[str] = (),
    ):
        self._tree = tree
        self._on_change = on_change
        self._headings = {name: heading for name, heading, *_ in columns}
        self._first_descending = frozenset(first_descending)
        self.column: str | None = None
        self.descending = False
        for name in self._headings:
            tree.heading(name, command=lambda name=name: self.toggle(name))
            self._fitArrow(name)

    def toggle(self, name: str) -> None:
        """見出しをクリックしたとき。"""
        if name == self.column:
            self.descending = not self.descending
        else:
            self.column = name
            self.descending = name in self._first_descending
        self._updateHeadings()
        self._on_change()

    def setOrder(self, column: str | None, descending: bool) -> None:
        """並べ方を決める(on_change は呼ばない。表を作り直す前に呼ぶ)。"""
        self.column = column
        self.descending = descending
        self._updateHeadings()

    def setHeading(self, name: str, text: str) -> None:
        """見出しの文字を変える(切り口で、1列目の見出しが変わるときなど)。"""
        self._headings[name] = text
        self._fitArrow(name)
        self._updateHeadings()

    def sort[T](self, items: Iterable[T], value: Callable[[T, str], Any]) -> list[T]:
        """value(行, 列の名前) で比べて並べ替えたリストを返す。"""
        rows = list(items)
        column = self.column
        if column is None:
            return rows
        present = [row for row in rows if value(row, column) is not None]
        missing = [row for row in rows if value(row, column) is None]
        present.sort(key=lambda row: value(row, column), reverse=self.descending)
        return present + missing

    def _fitArrow(self, name: str) -> None:
        """見出しに印を付けても切れないように、列の幅を広げる(狭めはしない)。"""
        heading_font = tkfont.nametofont("TkHeadingFont")
        text = self._headings[name]
        needed = max(heading_font.measure(text + arrow) for arrow in self.ARROWS.values())
        needed += COLUMN_PADDING
        if self._tree.column(name, "width") < needed:
            self._tree.column(name, width=needed)

    def _updateHeadings(self) -> None:
        for name, heading in self._headings.items():
            arrow = self.ARROWS[self.descending] if name == self.column else ""
            self._tree.heading(name, text=heading + arrow)
