"""画面の共通部品(gui/widgets.py)のテスト。

Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace

import pytest

from er_encounter_search.gui.widgets import SuggestEntry, setDisplayColumns

COLUMNS = ("a", "b", "c", "d")


@pytest.fixture
def tree():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    root.withdraw()
    table = ttk.Treeview(root, columns=COLUMNS, show="headings")
    for name, width in zip(COLUMNS, (50, 30, 40, 40), strict=True):
        table.column(name, width=width)
    yield table
    root.destroy()


def widths(table: ttk.Treeview) -> dict[str, int]:
    return {name: table.column(name, "width") for name in COLUMNS}


def shownWidth(table: ttk.Treeview) -> int:
    return sum(table.column(name, "width") for name in table.cget("displaycolumns"))


def testRemovingAndRestoringColumnKeepsWidths(tree):
    lowest = {"c": 40, "d": 40}

    # 外した列(幅31)を、c と d に分ける(割り切れないときも、表の幅は同じ)
    tree.column("b", width=31)
    before = widths(tree)
    setDisplayColumns(tree, ("a", "c", "d"), absorb=("c", "d"), min_widths=lowest)
    assert widths(tree)["c"] == 56
    assert widths(tree)["d"] == 55
    assert shownWidth(tree) == sum(before.values())

    # 戻すと、元の幅に戻る(下限で削れない)
    setDisplayColumns(tree, COLUMNS, absorb=("c", "d"), min_widths=lowest)
    assert widths(tree) == before


def testShortfallIsTakenFromColumnsWithRoom(tree):
    tree.configure(displaycolumns=("a", "c", "d"))
    tree.column("c", width=40)
    tree.column("d", width=70)
    total = shownWidth(tree)

    # 足す列の幅30を均等に引くと、c は下限(40)を下回るので、その分は d から引く。
    # 表の幅は変えない
    setDisplayColumns(tree, COLUMNS, absorb=("c", "d"), min_widths={"c": 40, "d": 20})
    assert widths(tree)["c"] == 40
    assert widths(tree)["d"] == 40
    assert shownWidth(tree) == total


# ---- 候補を出す入力欄(SuggestEntry) ----
# ウィンドウを隠したままでは、キーとマウスの出来事が部品に届かないので、出来事を受ける関数を直接呼ぶ
# (届いたときの動きは、偽のデータでウィンドウを出して確かめた)

NAMES = ["アカネ", "ジャン", "ジャンボ", "ミジャナ"]


@pytest.fixture
def suggest():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    root.withdraw()
    frame = ttk.Frame(root)
    frame.pack()

    def suggestions(text: str) -> list[str]:
        key = text.strip()
        return [name for name in NAMES if key in name]

    entry = SuggestEntry(frame, frame, width=10, get_suggestions=suggestions, rows=3)
    entry.entry.pack()
    yield entry
    root.destroy()


def testTypingShowsSuggestionsAndBlankOrNoMatchCloses(suggest):
    suggest.variable.set("ジャ")
    assert suggest.isOpen()
    assert suggest.suggestions() == ["ジャン", "ジャンボ", "ミジャナ"]
    # 何も選んでいない状態から始める
    assert suggest.selectedIndex() is None

    suggest.variable.set("ゾ")
    assert not suggest.isOpen()
    suggest.variable.set("ジャンボ")
    assert suggest.suggestions() == ["ジャンボ"]
    suggest.variable.set(" ")
    assert not suggest.isOpen()


def testDownOpensAllWhenBlankThenMovesSelection(suggest):
    # 閉じているときの ↑ は、入力欄の既定の動きに任せる
    assert suggest.onUp() is None
    assert suggest.onDown() == "break"
    assert suggest.suggestions() == NAMES
    assert suggest.selectedIndex() is None

    suggest.onDown()
    assert suggest.selectedIndex() == 0
    suggest.onDown()
    suggest.onDown()
    suggest.onDown()
    suggest.onDown()  # 最後で止まる
    assert suggest.selectedIndex() == 3
    assert suggest.onUp() == "break"
    assert suggest.selectedIndex() == 2


def testUpWithoutSelectionSelectsLast(suggest):
    suggest.variable.set("ジャ")
    suggest.onUp()
    assert suggest.selectedIndex() == 2


def testReturnPicksSelectedAndDoesNotReopen(suggest):
    seen: list[str] = []
    suggest.variable.trace_add("write", lambda *_args: seen.append(suggest.variable.get()))
    suggest.variable.set("ジャ")
    suggest.onDown()
    suggest.onDown()

    assert suggest.onReturn() == "break"
    assert suggest.variable.get() == "ジャンボ"
    assert not suggest.isOpen()
    # 欄の文字が変わったことは、ほかの受け手にも伝わる
    assert seen[-1] == "ジャンボ"
    # 閉じているときの Enter は、何もしない
    assert suggest.onReturn() is None


def testReturnWithoutSelectionClosesAndKeepsText(suggest):
    suggest.variable.set("ジャ")
    suggest.onReturn()
    assert not suggest.isOpen()
    assert suggest.variable.get() == "ジャ"


def testEscapeCloses(suggest):
    assert suggest.onEscape() is None
    suggest.variable.set("ジャ")
    assert suggest.onEscape() == "break"
    assert not suggest.isOpen()
    assert suggest.variable.get() == "ジャ"


def testClickPicksAndHoverSelects(suggest):
    suggest.variable.set("ジャ")
    suggest.onHover(SimpleNamespace(y=0))
    assert suggest.selectedIndex() == 0
    assert suggest.isOpen()

    assert suggest.onClick(SimpleNamespace(y=0)) == "break"
    assert suggest.variable.get() == "ジャン"
    assert not suggest.isOpen()


def testPickOutOfRangeDoesNothing(suggest):
    suggest.variable.set("ジャ")
    suggest.pick(5)
    assert suggest.isOpen()
    assert suggest.variable.get() == "ジャ"


def testClickOutsideCloses(suggest):
    suggest.variable.set("ジャ")
    # 入力欄と候補のクリックでは閉じない
    suggest._onAnyClick(SimpleNamespace(widget=suggest.entry))
    suggest._onAnyClick(SimpleNamespace(widget=suggest.scrollbar))
    assert suggest.isOpen()
    other = ttk.Label(suggest.entry.master)
    suggest._onAnyClick(SimpleNamespace(widget=other))
    assert not suggest.isOpen()
    assert suggest.variable.get() == "ジャ"


def testScrollbarOnlyWhenMoreThanRows(suggest):
    suggest.variable.set("ジャ")  # 3件(rows と同じ)
    assert suggest.scrollbar.winfo_manager() == ""
    suggest.onEscape()
    suggest.variable.set("")
    suggest.onDown()  # 4件
    assert suggest.scrollbar.winfo_manager() == "grid"
    assert int(suggest.listbox.cget("height")) == 3


def testKeysAreBound(suggest):
    for sequence in ("<Down>", "<Up>", "<Return>", "<KP_Enter>", "<Escape>", "<FocusOut>"):
        assert suggest.entry.bind(sequence)
    for sequence in ("<ButtonPress-1>", "<Motion>"):
        assert suggest.listbox.bind(sequence)


def testDisablingCloses(suggest):
    suggest.variable.set("ジャ")
    suggest.setEnabled(False)
    assert not suggest.isOpen()
    assert str(suggest.entry.cget("state")) == "disabled"
    suggest.setEnabled(True)
    assert str(suggest.entry.cget("state")) == "normal"
