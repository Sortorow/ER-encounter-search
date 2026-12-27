"""RP と順位の推移のグラフ(Canvas に描く)。docs/PLAN_STATS.md 4.5節、5.2節。

- 点の内容(試合か、順位の記録か)は知らない。値、日時、文字などは、タブが ChartPoint に入れて渡す。
- 横軸は点の順番(等間隔)。左端が期間の最初の点、右端が最後の点。目盛りには、その日の最初の
  点の位置に日付を出す(重なる分は間引く)。
- 縦軸は値。目盛りは、切りのよい数にする。順位では、小さい値(上位)を上にする。
- 前の点とつながらない所は、線を切る。日数が空いた所には、縦の点線と日数を出す。
- 点が多くて間隔が狭くなったら、点は描かず、線だけにする。
- マウスを重ねると、いちばん近い点の内容を出す。クリックすると、その点を選ぶ。

座標の計算は、画面がなくても試せるように関数に分ける。
"""

import math
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from tkinter import font as tkfont

# グラフが求める高さ(ピクセル)。置いた場所が広ければ、それに合わせて広がる
CHART_HEIGHT = 200
# 枠の外側の余白と、文字と枠のあいだ
MARGIN = 10
TEXT_GAP = 6
# 隣り合う日付のあいだ
LABEL_GAP = 14
# 縦軸の目盛りの数の目安と、いちばん細かい目盛り(値がほとんど動いていないときのため)
MAX_STEPS = 5
MIN_STEP = 10
# 点の間隔がこれより狭ければ、点を描かない(ピクセル)
MIN_POINT_SPACING = 7
POINT_RADIUS = 3
MARK_RADIUS = 5

BACKGROUND = "#ffffff"
GRID_COLOR = "#e4e4e4"
TEXT_COLOR = "#555555"
LINE_COLOR = "#1f5fa8"
IDLE_COLOR = "#999999"
SELECTED_COLOR = "#d9480f"
HOVER_BACKGROUND = "#fffbe6"
TAG_HOVER = "hover"
TAG_SELECTED = "selected"


@dataclass(frozen=True)
class ChartPoint:
    """グラフの1つの点。

    key: 点を見分ける文字列(選んだときに渡す)。
    follows_previous: 前の点と線でつなぐか。
    idle_days: 前の点との間に出す、空いた日数。0 なら出さない。
    text: マウスを重ねたときの文字。
    """

    key: str
    dtm: str  # オフセット付きの ISO 8601
    value: int
    follows_previous: bool
    idle_days: int
    text: str


def axisTicks(low: int, high: int) -> list[int]:
    """low から high までを含む、縦軸の目盛り(切りのよい数。下から順)。"""
    rough = max((high - low) / MAX_STEPS, MIN_STEP)
    base = 10 ** math.floor(math.log10(rough))
    step = next(base * scale for scale in (1, 2, 5, 10) if base * scale >= rough)
    first = math.floor(low / step)
    last = max(math.ceil(high / step), first + 1)
    return [index * step for index in range(first, last + 1)]


def pointX(index: int, count: int, left: float, right: float) -> float:
    """index 番目(0から)の点の横の位置。1つだけなら真ん中。"""
    if count <= 1:
        return (left + right) / 2
    return left + (right - left) * index / (count - 1)


def nearestPoint(x: float, count: int, left: float, right: float) -> int:
    """横の位置 x にいちばん近い点の番号(0から)。"""
    if count <= 1 or right <= left:
        return 0
    index = round((x - left) / (right - left) * (count - 1))
    return max(0, min(count - 1, index))


def pickLabels(
    labels: Sequence[tuple[float, float]], *, left: float, right: float, gap: float
) -> list[int]:
    """重ならずに出せる文字の番号。labels は (中央の位置, 幅) を左から並べたもの。

    left と right からはみ出す文字は出さない。
    """
    picked: list[int] = []
    edge = left - gap
    for index, (center, width) in enumerate(labels):
        if center - width / 2 >= edge + gap and center + width / 2 <= right:
            picked.append(index)
            edge = center + width / 2
    return picked


def dateLabels(points: Sequence[ChartPoint]) -> list[tuple[int, str]]:
    """日付の目盛りの候補: (その日の最初の点の番号, 文字)。年をまたぐなら、年も入れる。"""
    dates = [datetime.fromisoformat(point.dtm).date() for point in points]
    pattern = "%m/%d" if len({date.year for date in dates}) <= 1 else "%Y/%m/%d"
    return [
        (index, date.strftime(pattern))
        for index, date in enumerate(dates)
        if index == 0 or date != dates[index - 1]
    ]


class LineChart:
    """推移のグラフ。canvas をタブに置く。

    on_select は、グラフの点をクリックしたときに呼ぶ関数(引数は点の key)。
    format_value は、縦軸の値の書き方。is_rank なら、値を順位(1から)とみなし、1に近いほど上に描く。
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_select: Callable[[str], None],
        format_value: Callable[[int], str] = "{:,}".format,
        is_rank: bool = False,
    ):
        self._on_select = on_select
        self._format_value = format_value
        self._is_rank = is_rank
        self._points: list[ChartPoint] = []
        self._message = ""
        self._selected_key: str | None = None
        # 描いた点の位置(古い順)と、描いた範囲
        self._positions: list[tuple[float, float]] = []
        self._area = (0.0, 0.0, 0.0, 0.0)
        self._font = tkfont.nametofont("TkDefaultFont")
        # 幅は置いた場所に合わせて広げる(グラフの幅でウィンドウの幅を決めないため)
        self.canvas = tk.Canvas(
            parent,
            width=1,
            height=CHART_HEIGHT,
            background=BACKGROUND,
            highlightthickness=1,
            highlightbackground=IDLE_COLOR,
        )
        self.canvas.bind("<Configure>", lambda _event: self._draw())
        self.canvas.bind("<Motion>", self.onHover)
        self.canvas.bind("<Leave>", lambda _event: self.canvas.delete(TAG_HOVER))
        self.canvas.bind("<ButtonPress-1>", self.onClick)

    def show(self, points: Sequence[ChartPoint], *, message: str = "") -> None:
        """古い順の points を描く。1件もなければ、代わりに message を真ん中に出す。"""
        self._points = list(points)
        self._message = message
        self._draw()

    def select(self, key: str | None) -> None:
        """選んだ点に印を付ける(on_select は呼ばない)。"""
        self._selected_key = key
        self._drawSelected()

    # ---- マウス ----

    def onHover(self, event: tk.Event) -> None:
        self.canvas.delete(TAG_HOVER)
        index = self._pointAt(event)
        if index is not None:
            self._drawHover(index)

    def onClick(self, event: tk.Event) -> None:
        index = self._pointAt(event)
        if index is not None:
            self._on_select(self._points[index].key)

    def _pointAt(self, event: tk.Event) -> int | None:
        if not self._positions:
            return None
        left, _top, right, _bottom = self._area
        return nearestPoint(event.x, len(self._points), left, right)

    # ---- 描く ----

    def _draw(self) -> None:
        canvas = self.canvas
        canvas.delete("all")
        self._positions = []
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if not self._points:
            canvas.create_text(
                width / 2,
                height / 2,
                text=self._message,
                fill=TEXT_COLOR,
                font=self._font,
                width=max(width - MARGIN * 4, 1),
                justify="center",
            )
            return
        values = [point.value for point in self._points]
        ticks = axisTicks(min(values), max(values))
        if self._is_rank:
            # 0位はないので、いちばん上の目盛りは1位にする
            ticks = [max(tick, 1) for tick in ticks]
        line_height = self._font.metrics("linespace")
        tick_width = max(self._font.measure(self._format_value(tick)) for tick in ticks)
        left = MARGIN + tick_width + TEXT_GAP * 2
        right = width - MARGIN * 2
        # 上は空いた日数、下は日付の1行分を空ける
        top = MARGIN + line_height
        bottom = height - MARGIN - line_height - TEXT_GAP
        if right <= left or bottom <= top:
            # 置いた直後など、まだ描ける大きさになっていない
            return
        self._area = (left, top, right, bottom)

        def valueY(value: int) -> float:
            ratio = (value - ticks[0]) / (ticks[-1] - ticks[0])
            return top + (bottom - top) * (ratio if self._is_rank else 1 - ratio)

        for tick in ticks:
            y = valueY(tick)
            canvas.create_line(left, y, right, y, fill=GRID_COLOR)
            canvas.create_text(
                left - TEXT_GAP,
                y,
                text=self._format_value(tick),
                anchor="e",
                fill=TEXT_COLOR,
                font=self._font,
            )
        count = len(self._points)
        self._positions = [
            (pointX(index, count, left, right), valueY(value)) for index, value in enumerate(values)
        ]
        self._drawDates(bottom, width)
        self._drawIdle(top, bottom, width)
        self._drawLines()
        self._drawSelected()

    def _drawDates(self, bottom: float, width: int) -> None:
        labels = [
            (self._positions[index][0], text, float(self._font.measure(text)))
            for index, text in dateLabels(self._points)
        ]
        spans = [(x, text_width) for x, _text, text_width in labels]
        for index in pickLabels(spans, left=0, right=width, gap=LABEL_GAP):
            x, text, _text_width = labels[index]
            self.canvas.create_line(x, bottom, x, bottom + TEXT_GAP / 2, fill=TEXT_COLOR)
            self.canvas.create_text(
                x, bottom + TEXT_GAP, text=text, anchor="n", fill=TEXT_COLOR, font=self._font
            )

    def _drawIdle(self, top: float, bottom: float, width: int) -> None:
        """日数が空いた所の点線と日数。日数の文字が重なる所は、点線だけにする。"""
        labels = []
        for index, point in enumerate(self._points):
            if index and point.idle_days:
                x = (self._positions[index - 1][0] + self._positions[index][0]) / 2
                text = f"{point.idle_days}日"
                labels.append((x, text, float(self._font.measure(text))))
                self.canvas.create_line(x, top, x, bottom, fill=IDLE_COLOR, dash=(2, 3))
        spans = [(x, text_width) for x, _text, text_width in labels]
        for index in pickLabels(spans, left=0, right=width, gap=TEXT_GAP):
            x, text, _text_width = labels[index]
            self.canvas.create_text(
                x, top - 2, text=text, anchor="s", fill=TEXT_COLOR, font=self._font
            )

    def _drawLines(self) -> None:
        run: list[tuple[float, float]] = []
        for point, position in zip(self._points, self._positions, strict=True):
            if not point.follows_previous:
                self._drawRun(run)
                run = []
            run.append(position)
        self._drawRun(run)
        left, _top, right, _bottom = self._area
        count = len(self._points)
        if count == 1 or (right - left) / (count - 1) >= MIN_POINT_SPACING:
            for x, y in self._positions:
                self._drawDot(x, y, POINT_RADIUS, LINE_COLOR)

    def _drawRun(self, run: list[tuple[float, float]]) -> None:
        """つながっている点を線で結ぶ。1つだけなら、線がなくて見えないので点を描く。"""
        if len(run) == 1:
            self._drawDot(*run[0], POINT_RADIUS, LINE_COLOR)
        elif run:
            self.canvas.create_line(
                *[value for xy in run for value in xy], fill=LINE_COLOR, width=2
            )

    def _drawDot(self, x: float, y: float, radius: int, color: str, tag: str = "point") -> None:
        self.canvas.create_oval(
            x - radius, y - radius, x + radius, y + radius, fill=color, outline=BACKGROUND, tags=tag
        )

    def _drawSelected(self) -> None:
        self.canvas.delete(TAG_SELECTED)
        for point, (x, y) in zip(self._points, self._positions, strict=False):
            if point.key == self._selected_key:
                self._drawDot(x, y, MARK_RADIUS, SELECTED_COLOR, TAG_SELECTED)

    def _drawHover(self, index: int) -> None:
        canvas = self.canvas
        x, y = self._positions[index]
        self._drawDot(x, y, MARK_RADIUS, LINE_COLOR, TAG_HOVER)
        text = canvas.create_text(
            0,
            0,
            text=self._points[index].text,
            anchor="nw",
            font=self._font,
            tags=TAG_HOVER,
        )
        x1, y1, x2, y2 = canvas.bbox(text)
        box_width, box_height = x2 - x1 + TEXT_GAP * 2, y2 - y1 + TEXT_GAP * 2
        # 点の右上に出す。はみ出すなら、左と下に出す
        box_x = x + MARGIN
        if box_x + box_width > canvas.winfo_width():
            box_x = max(x - MARGIN - box_width, 0)
        box_y = y - MARGIN - box_height
        if box_y < 0:
            box_y = y + MARGIN
        canvas.coords(text, box_x + TEXT_GAP, box_y + TEXT_GAP)
        box = canvas.create_rectangle(
            box_x,
            box_y,
            box_x + box_width,
            box_y + box_height,
            fill=HOVER_BACKGROUND,
            outline=IDLE_COLOR,
            tags=TAG_HOVER,
        )
        canvas.tag_lower(box, text)
