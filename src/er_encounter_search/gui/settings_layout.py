"""設定のウィンドウの並べ方。欄(基本、保存先、データの削除)で共通に使う。

左の列に見出し、右の列に中身を、上から順に置く。欄ごとに別の枠に入れると、見出しの幅がそろわない
ので、1つの枠に続けて置く。どの行まで使ったかは、SettingsLayout が覚えている。
"""

import tkinter as tk
from collections.abc import Callable
from tkinter import font as tkfont
from tkinter import ttk

# 説明の文を折り返す幅(全角の文字数)
NOTE_WIDTH_CHARS = 38
NOTE_STYLE = "Note.TLabel"
TEXT_STYLE = "TLabel"
ERROR_STYLE = "Error.TLabel"

type Padding = int | tuple[int, int]
# (題名, 本文) を受け取り、[はい] なら True を返す
type Confirm = Callable[[str, str], bool]


class SettingsLayout:
    """設定のウィンドウの枠(frame)と、次に使う行。

    addLabel は見出しを置くだけで、行を進めない。ほかの add… は、置いた後に次の行へ進む。
    whole_row なら、見出しの列から始めて、2つの列にまたがって置く。
    """

    def __init__(self, frame: ttk.Frame):
        self.frame = frame
        self._row = 0
        ttk.Style(frame).configure(NOTE_STYLE, foreground="#555555")
        # 折り返しの幅は文字の大きさから決める(ピクセルの固定値だと、高 DPI の画面で狭くなる)
        self._wrap = tkfont.nametofont("TkDefaultFont").measure("あ") * NOTE_WIDTH_CHARS

    def addLabel(self, text: str, *, pady: Padding = 2) -> None:
        ttk.Label(self.frame, text=text).grid(
            row=self._row, column=0, sticky="nw", padx=(0, 8), pady=pady
        )

    def addWidget(
        self,
        widget: tk.Widget,
        *,
        whole_row: bool = False,
        sticky: str = "w",
        padx: Padding = 0,
        pady: Padding = 0,
    ) -> None:
        widget.grid(
            row=self._row,
            column=0 if whole_row else 1,
            columnspan=2 if whole_row else 1,
            sticky=sticky,
            padx=padx,
            pady=pady,
        )
        self._row += 1

    def addText(
        self,
        text: str | tk.StringVar,
        *,
        style: str = TEXT_STYLE,
        whole_row: bool = False,
        padx: Padding = 0,
        pady: Padding = 2,
    ) -> ttk.Label:
        """折り返す文を置く。StringVar を渡すと、後から書き換えられる。"""
        label = ttk.Label(self.frame, style=style, wraplength=self._wrap, justify="left")
        if isinstance(text, tk.StringVar):
            label.configure(textvariable=text)
        else:
            label.configure(text=text)
        self.addWidget(label, whole_row=whole_row, padx=padx, pady=pady)
        return label

    def addNote(
        self,
        text: str,
        *,
        whole_row: bool = False,
        padx: Padding = 0,
        pady: Padding = (0, 6),
    ) -> None:
        """薄い色の説明の文を置く。"""
        self.addText(text, style=NOTE_STYLE, whole_row=whole_row, padx=padx, pady=pady)

    def addSeparator(self) -> None:
        self.addWidget(ttk.Separator(self.frame), whole_row=True, sticky="ew", pady=6)


def showText(var: tk.StringVar, label: ttk.Label, text: str, *, error: bool = False) -> None:
    """欄の中の文を書き換える。error なら赤字にする。"""
    var.set(text)
    label.configure(style=ERROR_STYLE if error else TEXT_STYLE)
