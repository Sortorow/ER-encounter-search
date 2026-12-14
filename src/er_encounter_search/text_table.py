"""端末に表を出すための整形。日本語や韓国語などの全角の文字は、2文字分の幅として数える。"""

import unicodedata
from collections.abc import Collection, Sequence


def displayWidth(text: str) -> int:
    """端末での表示幅。全角(W、F)は2、結合文字は0、それ以外は1として数える。"""
    width = 0
    for char in text:
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def padRight(text: str, width: int) -> str:
    return text + " " * max(0, width - displayWidth(text))


def padLeft(text: str, width: int) -> str:
    return " " * max(0, width - displayWidth(text)) + text


def formatTable(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    right_aligned: Collection[int] = (),
) -> list[str]:
    """見出し、区切り線、各行を、列の幅をそろえた文字列のリストにする。

    right_aligned に入れた列番号(0始まり)は右寄せにする(数値の列など)。
    """
    # 列の数が見出しと違う行があれば、ValueError にする
    widths = [
        max(displayWidth(cell) for cell in column) for column in zip(headers, *rows, strict=True)
    ]
    lines: list[str] = []
    for cells in [headers, *rows]:
        parts = [
            padLeft(cell, width) if index in right_aligned else padRight(cell, width)
            for index, (cell, width) in enumerate(zip(cells, widths, strict=True))
        ]
        lines.append("  ".join(parts).rstrip())
    separator = "  ".join("-" * width for width in widths)
    lines.insert(1, separator)
    return lines
