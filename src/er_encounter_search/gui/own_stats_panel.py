"""試合の履歴のタブの「自分の成績」。選んだ試合の、数字の表とビルドを出す。

docs/PLAN_STATS.md 4.5節。成績は試合一覧から取っているので、参加者を取得していない試合でも出せる。
何を出すかは core/own_stats_view.py が決め、ここでは並べて見せるだけ。
"""

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from er_encounter_search.core.own_stats_view import (
    EQUIPMENT_SLOTS,
    NO_STATS_MESSAGE,
    OwnStatsView,
    StatBlock,
    numberColumnLabels,
)
from er_encounter_search.gui.widgets import TAG_LABEL, TextLine, makeReadOnlyText, setTextLines

# 自分の成績のタブの行数。数字の表(Rank の試合で12行)、空き1行、ビルド(見出しと9行)に、
# 長い特性が折り返す1行を足す。参加者のタブより低いので、ウィンドウは高くならない
OWN_STATS_LINES = 24
# 数字の表の、呼び名と値のあいだ、列と列のあいだ(ピクセル)
LABEL_GAP = 20
COLUMN_GAP = 32
# 値の幅を決める見本。これより長い値は、右にはみ出す
VALUE_SAMPLE = "999,999"
BUILD_TITLE = "ビルド"
BUILD_LABELS = ("武器", "戦術スキル", "装備", "特性", "スキル")
# Text のタグ。行のタグ(TAG_NUMBERS など)で、タブの位置と折り返した行の始まりを決める
TAG_HEADING = "heading"
TAG_NUMBERS = "numbers"
TAG_BUILD = "build"
TAG_EQUIPMENT = "equipment"
# 自分の成績のタブの1行
type OwnStatsLine = TextLine
# 数字の表の1つのセル: (呼び名か見出し, 値)。どちらも (文字, 文字のタグ)
type NumberCell = tuple[tuple[str, tuple[str, ...]], tuple[str, tuple[str, ...]]]
EMPTY_CELL: NumberCell = (("", ()), ("", ()))


class OwnStatsPanel:
    """「自分の成績」の枠(frame)と、その中の文字。

    文字を選んで写せるように、読み取り専用の Text にする。数字の表は、タブの位置で列をそろえる
    (呼び名は左寄せ、値は右寄せ)。
    """

    def __init__(self, parent: tk.Misc):
        self.frame = page = ttk.Frame(parent, padding=(8, 6, 8, 4))
        page.columnconfigure(0, weight=1)
        page.rowconfigure(0, weight=1)
        body_font = tkfont.nametofont("TkDefaultFont")
        # 見出しの太字。Font は参照がなくなると消えるので、持っておく
        self._heading_font = tkfont.Font(font=body_font)
        self._heading_font.configure(weight="bold")
        text = makeReadOnlyText(page, height=OWN_STATS_LINES)
        text.grid(row=0, column=0, sticky="nsew")
        text.tag_configure(TAG_HEADING, font=self._heading_font)
        text.tag_configure(TAG_NUMBERS, tabs=_numberTabs(body_font))
        # ビルドは「見出し、内容」、装備は「見出し、位置、名前」。
        # 折り返した行は、内容の位置から始める
        build_width = max(body_font.measure(label) for label in BUILD_LABELS) + LABEL_GAP
        slot_width = max(body_font.measure(label) for _slot, label in EQUIPMENT_SLOTS) + LABEL_GAP
        text.tag_configure(TAG_BUILD, tabs=(build_width,), lmargin2=build_width)
        text.tag_configure(
            TAG_EQUIPMENT,
            tabs=(build_width, build_width + slot_width),
            lmargin2=build_width + slot_width,
        )
        self.text = text

    def show(self, view: OwnStatsView | None) -> None:
        """1試合の成績を出す。None(成績がない試合)なら、ないことを書く。"""
        setTextLines(self.text, _ownStatsLines(view))

    def clear(self) -> None:
        """何も出さない(試合を選んでいないとき)。"""
        setTextLines(self.text, [])

    def shownText(self) -> str:
        """出している文字(テストと確認用)。"""
        return self.text.get("1.0", "end-1c")


def _numberTabs(body_font: tkfont.Font) -> tuple[int | str, ...]:
    """数字の表のタブの位置。列ごとに、呼び名の始まり(左寄せ)と、値の終わり(右寄せ)。"""
    value_width = body_font.measure(VALUE_SAMPLE)
    tabs: list[int | str] = []
    position = 0
    for index, labels in enumerate(numberColumnLabels()):
        if index:
            tabs += [position, "left"]
        position += max(body_font.measure(label) for label in labels) + LABEL_GAP + value_width
        tabs += [position, "right"]
        position += COLUMN_GAP
    return tuple(tabs)


def _columnCells(blocks: tuple[StatBlock, ...]) -> list[NumberCell]:
    """1列分のセルを上から並べる。まとまりのあいだは1行空ける。"""
    cells: list[NumberCell] = []
    for index, block in enumerate(blocks):
        if index:
            cells.append(EMPTY_CELL)
        cells.append(((block.title, (TAG_HEADING,)), ("", ())))
        cells += [((label, (TAG_LABEL,)), (value, ())) for label, value in block.rows]
    return cells


def _numberLines(columns: tuple[tuple[StatBlock, ...], ...]) -> list[OwnStatsLine]:
    """数字の表。列ごとにまとまりを上から積み、横に並べる。

    1行は、列ごとに「呼び名(か見出し)、値」をタブでつないだもの。行の終わりの空いたところは削る。
    """
    cell_columns = [_columnCells(blocks) for blocks in columns]
    lines: list[OwnStatsLine] = []
    for row in range(max(len(cells) for cells in cell_columns)):
        parts: list[tuple[str, tuple[str, ...]]] = []
        for cells in cell_columns:
            parts += cells[row] if row < len(cells) else EMPTY_CELL
        while parts and not parts[-1][0]:
            parts.pop()
        segments: list[tuple[str, tuple[str, ...]]] = []
        for index, part in enumerate(parts):
            if index:
                segments.append(("\t", ()))
            segments.append(part)
        lines.append((TAG_NUMBERS, segments))
    return lines


def _buildLine(label: str, body: str) -> OwnStatsLine:
    return (TAG_BUILD, [(label, (TAG_LABEL,)), ("\t", ()), (body, ())])


def _ownStatsLines(view: OwnStatsView | None) -> list[OwnStatsLine]:
    """自分の成績のタブに出す行。成績がなければ、そう書いた1行。"""
    if view is None:
        return [("", [(NO_STATS_MESSAGE, ())])]
    build = view.build
    lines = _numberLines(view.columns)
    lines.append(("", []))
    lines.append((TAG_BUILD, [(BUILD_TITLE, (TAG_HEADING,))]))
    lines.append(_buildLine("武器", build.weapon))
    lines.append(_buildLine("戦術スキル", build.tactical))
    for index, (slot, name) in enumerate(build.equipment):
        lines.append(
            (
                TAG_EQUIPMENT,
                [
                    ("装備" if index == 0 else "", (TAG_LABEL,)),
                    ("\t", ()),
                    (slot, (TAG_LABEL,)),
                    ("\t", ()),
                    (name, ()),
                ],
            )
        )
    lines.append(_buildLine("特性", build.traits))
    lines.append(_buildLine("スキル", build.skills))
    return lines
