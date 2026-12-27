"""画面のタブで共通に使う部品。"""

import math
import tkinter as tk
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from functools import partial
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any, Literal, Protocol

from er_encounter_search.domain import API_HISTORY_DAYS, DEFAULT_MODES, GAME_MODES, MODE_NAMES

# 列の幅に足す余白(ピクセル)
COLUMN_PADDING = 20
# 列の境目を動かして縮められる、いちばん狭い幅(ピクセル)
MIN_COLUMN_WIDTH = 40
# 表の高さ(行数)。高 DPI の小さめの画面にも収まるように
TREE_HEIGHT_ROWS = 14

# 表の列: (列の名前, 見出し, 幅を決めるための見本の文字列, 寄せ)。寄せは左(w)か右(e)
type ColumnSpec = tuple[str, str, str, Literal["w", "e"]]
# 読み取り専用の文字の欄の1行: (行のタグ, [(文字, 文字のタグ)])。行のタグでタブの位置などを決める
type TextLine = tuple[str, list[tuple[str, tuple[str, ...]]]]

# 期間の絞り込み(試合の履歴、成績、ビルドで共通): (表示, 日数。None なら全部)
ALL_FILTER = "すべて"
PERIOD_FILTERS: tuple[tuple[str, int | None], ...] = (
    *((f"直近{days}日", days) for days in (7, 30, API_HISTORY_DAYS)),
    (ALL_FILTER, None),
)
DEFAULT_PERIOD_FILTER = f"直近{API_HISTORY_DAYS}日"
DEFAULT_MODE_FILTER = " と ".join(MODE_NAMES[number] for number in DEFAULT_MODES)
# モードの絞り込み(試合の履歴): (表示, モードの番号の組。None なら全部)
MODE_FILTERS: tuple[tuple[str, tuple[int, ...] | None], ...] = (
    (DEFAULT_MODE_FILTER, DEFAULT_MODES),
    *((mode.name, (mode.number,)) for mode in GAME_MODES),
    (ALL_FILTER, None),
)
# 順位を数えるタブ(成績)のモードの絞り込み。順位を数えないモードは選べない
RANKED_MODE_FILTERS: tuple[tuple[str, tuple[int, ...]], ...] = (
    (DEFAULT_MODE_FILTER, DEFAULT_MODES),
    *((mode.name, (mode.number,)) for mode in GAME_MODES if mode.counts_rank),
)

# 読み取り専用の文字の欄の、呼び名の色と、呼び名のタグ
LABEL_COLOR = "#555555"
TAG_LABEL = "label"


class Tab(Protocol):
    """Notebook に置くタブ。画面(app.py)は、開いたときと同期の後に refresh を呼ぶ。"""

    frame: ttk.Frame

    def refresh(self) -> None: ...

    def setEnabled(self, enabled: bool) -> None: ...


def makeTree(
    parent: ttk.Frame,
    columns: tuple[ColumnSpec, ...],
    *,
    row: int,
    stretch: set[str],
    height: int = TREE_HEIGHT_ROWS,
    x_scroll: bool = False,
) -> ttk.Treeview:
    """見出し付きの表と縦のスクロールバーを置く。列の幅は文字の大きさから決める。

    height は、表が求める行の数。置いた場所が広ければ、それに合わせて広がる。
    x_scroll なら、横のスクロールバーも置く(row の次の行を使う)。置いた場所が狭いときは、列を
    縮めずに、横にスクロールして見る。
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
        stretches = name in stretch
        # 広がる列は、場所が狭いと縮む。横にスクロールする表では、初めの幅より縮めない
        min_width = width if x_scroll and stretches else MIN_COLUMN_WIDTH
        tree.column(name, width=width, minwidth=min_width, anchor=anchor, stretch=stretches)
    scrollbar = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    tree.grid(row=row, column=0, sticky="nsew")
    scrollbar.grid(row=row, column=1, sticky="ns")
    if x_scroll:
        x_scrollbar = ttk.Scrollbar(parent, orient="horizontal", command=tree.xview)
        tree.configure(xscrollcommand=x_scrollbar.set)
        x_scrollbar.grid(row=row + 1, column=0, sticky="ew")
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
    - 並べ替えている列の見出しに、向きの印(▲ 小さい順、▼ 大きい順)を付ける。ほかの列の見出しには
      「⇅」を付けて、並べ替えられる列だと分かるようにする(▼ の付いた列だけが並べ替えられると
      読めてしまったため。docs/PLAN_STATS.md 10章)。
    - 表を作り直すのはタブの役目。並べ方が変わったら on_change を呼ぶ。
    """

    ARROWS = {False: " ▲", True: " ▼"}
    # 並べ替えていない列の印
    SORTABLE_MARK = " ⇅"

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
            tree.heading(name, command=partial(self.toggle, name))
            self._fitArrow(name)
        self._updateHeadings()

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
        marks = (*self.ARROWS.values(), self.SORTABLE_MARK)
        needed = max(heading_font.measure(text + mark) for mark in marks)
        needed += COLUMN_PADDING
        if self._tree.column(name, "width") < needed:
            self._tree.column(name, width=needed)

    def _updateHeadings(self) -> None:
        for name, heading in self._headings.items():
            mark = self.ARROWS[self.descending] if name == self.column else self.SORTABLE_MARK
            self._tree.heading(name, text=heading + mark)


# 候補の一覧に一度に出す行の数(多いときは、スクロールして続きを見る)
SUGGEST_ROWS = 10


class SuggestEntry:
    """文字を入れると、すぐ下に候補を出す入力欄。docs/PLAN.md 4.4節。

    - 候補は get_suggestions(入力) で求める。入力が空のときは出さない(↓ を押したときだけ出す)。
    - ↓ と ↑ で候補を選び、Enter かクリックで決める(欄に候補の文字を入れて閉じる)。Esc で閉じる。
      マウスを重ねた候補に色を付ける。候補が多いときは、ホイールかスクロールバーで続きを見る。
    - 候補の外をクリックするか、入力欄からフォーカスが外れると閉じる。入れた文字は残す。
    - 候補の一覧は、overlay(入力欄を中に含む枠)の中で、ほかの部品に重ねて出す。
      別のウィンドウにしないので、ウィンドウの大きさは変わらない。

    入力の変化は variable で受け取る(候補を決めたときも、欄の文字が変わるので伝わる)。
    """

    def __init__(
        self,
        parent: tk.Misc,
        overlay: tk.Misc,
        *,
        width: int,
        get_suggestions: Callable[[str], Sequence[str]],
        rows: int = SUGGEST_ROWS,
    ):
        self._get_suggestions = get_suggestions
        self._rows = rows
        # 候補を決めて欄の文字を変えている間は、候補を出し直さない
        self._picking = False
        self.variable = tk.StringVar()
        self.entry = ttk.Entry(parent, textvariable=self.variable, width=width)
        self.popup = ttk.Frame(overlay)
        self.popup.columnconfigure(0, weight=1)
        self.listbox = tk.Listbox(
            self.popup,
            height=rows,
            activestyle="none",
            exportselection=False,
            takefocus=0,
            font=tkfont.nametofont("TkDefaultFont"),
            borderwidth=1,
            relief="solid",
            highlightthickness=0,
        )
        self.listbox.grid(row=0, column=0, sticky="nsew")
        self.scrollbar = ttk.Scrollbar(self.popup, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=self.scrollbar.set)
        self.variable.trace_add("write", self._onTextChanged)
        for sequence, handler in (
            ("<Down>", self.onDown),
            ("<Up>", self.onUp),
            ("<Return>", self.onReturn),
            ("<KP_Enter>", self.onReturn),
            ("<Escape>", self.onEscape),
        ):
            self.entry.bind(sequence, handler)
        self.entry.bind("<FocusOut>", lambda _event: self.close(), add="+")
        self.listbox.bind("<ButtonPress-1>", self.onClick)
        self.listbox.bind("<Motion>", self.onHover)
        # 候補の外のクリックで閉じる(ウィンドウの中のどの部品のクリックも、ここを通る)
        overlay.winfo_toplevel().bind("<ButtonPress-1>", self._onAnyClick, add="+")

    def isOpen(self) -> bool:
        return bool(self.popup.winfo_manager())

    def suggestions(self) -> list[str]:
        """いま出している候補。"""
        return [str(item) for item in self.listbox.get(0, "end")]

    def selectedIndex(self) -> int | None:
        selection = self.listbox.curselection()
        return int(selection[0]) if selection else None

    def open(self, items: Sequence[str]) -> None:
        """候補を出す(候補がなければ閉じる)。どの候補も選んでいない状態から始める。"""
        if not items:
            self.close()
            return
        self.listbox.delete(0, "end")
        self.listbox.insert("end", *items)
        self.listbox.configure(height=min(len(items), self._rows))
        self.listbox.yview_moveto(0)
        extra = 0
        if len(items) > self._rows:
            self.scrollbar.grid(row=0, column=1, sticky="ns")
            extra = self.scrollbar.winfo_reqwidth()
        else:
            self.scrollbar.grid_remove()
        # 入力欄のすぐ下に、入力欄と同じ幅(スクロールバーがあれば、その分を足す)で重ねる
        self.popup.place(in_=self.entry, x=0, rely=1.0, y=1, relwidth=1.0, width=extra)
        self.popup.lift()

    def close(self) -> None:
        if self.isOpen():
            self.popup.place_forget()

    def pick(self, index: int) -> None:
        """候補を決める: 欄にその文字を入れて、候補を閉じる。"""
        if not 0 <= index < self.listbox.size():
            return
        value = str(self.listbox.get(index))
        self._picking = True
        try:
            self.variable.set(value)
        finally:
            self._picking = False
        self.close()
        self.entry.icursor("end")

    def setEnabled(self, enabled: bool) -> None:
        self.entry.configure(state="normal" if enabled else "disabled")
        if not enabled:
            self.close()

    # ---- キーとマウス ----

    def onDown(self, _event: object = None) -> str:
        if self.isOpen():
            self._moveSelection(1)
        else:
            self.open(self._get_suggestions(self.variable.get()))
        return "break"

    def onUp(self, _event: object = None) -> str | None:
        if not self.isOpen():
            return None
        self._moveSelection(-1)
        return "break"

    def onReturn(self, _event: object = None) -> str | None:
        if not self.isOpen():
            return None
        index = self.selectedIndex()
        if index is None:
            self.close()
        else:
            self.pick(index)
        return "break"

    def onEscape(self, _event: object = None) -> str | None:
        if not self.isOpen():
            return None
        self.close()
        return "break"

    def onClick(self, event: tk.Event) -> str:
        # 一覧の既定の動き(一覧にフォーカスを移す)を止め、入力欄で打ち続けられるようにする
        self.pick(self.listbox.nearest(event.y))
        return "break"

    def onHover(self, event: tk.Event) -> None:
        if self.listbox.size():
            self._select(self.listbox.nearest(event.y), scroll=False)

    def _onAnyClick(self, event: tk.Event) -> None:
        if not self.isOpen():
            return
        inside = {str(self.entry), str(self.listbox), str(self.scrollbar)}
        if str(event.widget) not in inside:
            self.close()

    def _onTextChanged(self, *_args: object) -> None:
        if self._picking:
            return
        text = self.variable.get()
        if not text.strip():
            self.close()
            return
        self.open(self._get_suggestions(text))

    def _moveSelection(self, step: int) -> None:
        size = self.listbox.size()
        if not size:
            return
        current = self.selectedIndex()
        if current is None:
            target = 0 if step > 0 else size - 1
        else:
            target = max(0, min(size - 1, current + step))
        self._select(target, scroll=True)

    def _select(self, index: int, *, scroll: bool) -> None:
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.activate(index)
        if scroll:
            self.listbox.see(index)
