"""画面のタブで共通に使う部品。"""

from tkinter import font as tkfont
from tkinter import ttk

# 列の幅に足す余白(ピクセル)
COLUMN_PADDING = 20
# 表の高さ(行数)。高 DPI の小さめの画面にも収まるように
TREE_HEIGHT_ROWS = 14

# 表の列: (列の名前, 見出し, 幅を決めるための見本の文字列, 寄せ)
type ColumnSpec = tuple[str, str, str, str]


def makeTree(
    parent: ttk.Frame,
    columns: tuple[ColumnSpec, ...],
    *,
    row: int,
    stretch: set[str],
) -> ttk.Treeview:
    """見出し付きの表と縦のスクロールバーを置く。列の幅は文字の大きさから決める。"""
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(row, weight=1)
    tree = ttk.Treeview(
        parent,
        columns=[name for name, *_ in columns],
        show="headings",
        selectmode="browse",
        height=TREE_HEIGHT_ROWS,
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
