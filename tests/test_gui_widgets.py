"""画面の共通部品(gui/widgets.py)のテスト。

Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import tkinter as tk
from tkinter import ttk

import pytest

from er_encounter_search.gui.widgets import setDisplayColumns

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
