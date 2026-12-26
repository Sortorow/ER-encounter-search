"""タブの上に置く、絞り込みの欄。docs/PLAN_STATS.md 2章。

- 左から順に、見出しと選択肢の組を並べる。どのタブでも、見出しの付け方と間隔をそろえる。
- モードと期間は、ほとんどのタブにあるので、この部品が値を持ち、GameFilter まで作る(rangeFilter)。
  タブに固有の項目(表示、キャラ、順位など)は、値と意味をタブが持ち、置く場所だけを任せる。
- 選んだときは on_change を呼ぶ(タブが読み直す)。
"""

import tkinter as tk
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from tkinter import ttk

from er_encounter_search.gui.widgets import (
    ALL_FILTER,
    DEFAULT_MODE_FILTER,
    DEFAULT_PERIOD_FILTER,
    PERIOD_FILTERS,
    makeChoiceCombo,
    sinceForPeriod,
)
from er_encounter_search.store.game_filter import GameFilter

# モードの選択肢: (表示, モードの番号の組。None なら全部)
type ModeChoices = Sequence[tuple[str, tuple[int, ...] | None]]


class FilterBar:
    """絞り込みの欄。frame をタブに置き、add… を呼んだ順に、左から並べる。

    get_account_id は、表示中のアカウント。now は「直近N日」の基準の時刻。
    """

    # 項目と項目のあいだ、見出しと選択肢のあいだ(ピクセル)
    ITEM_GAP = 12
    LABEL_GAP = 4

    def __init__(
        self,
        parent: ttk.Frame,
        *,
        get_account_id: Callable[[], int],
        now: Callable[[], datetime],
        on_change: Callable[[], None],
    ):
        self._get_account_id = get_account_id
        self._now = now
        self._on_change = on_change
        self._combos: list[ttk.Combobox] = []
        self._checks: list[ttk.Checkbutton] = []
        self._next_column = 0
        self._mode_choices: ModeChoices = ()
        self.frame = ttk.Frame(parent)
        self.mode_var = tk.StringVar(value=DEFAULT_MODE_FILTER)
        self.period_var = tk.StringVar(value=DEFAULT_PERIOD_FILTER)

    # ---- 部品を並べる ----

    def addCombo(
        self,
        label: str,
        variable: tk.StringVar,
        choices: Iterable[str],
        *,
        on_select: Callable[[], None] | None = None,
    ) -> ttk.Combobox:
        """見出しと選択肢を足す。on_select がなければ、選んだときに on_change を呼ぶ。"""
        ttk.Label(self.frame, text=label).grid(
            row=0, column=self._next_column, padx=(self._leftGap(), self.LABEL_GAP)
        )
        combo = makeChoiceCombo(
            self.frame,
            variable,
            choices,
            column=self._next_column + 1,
            on_select=on_select or self._on_change,
        )
        self._combos.append(combo)
        self._next_column += 2
        return combo

    def addMode(self, choices: ModeChoices) -> ttk.Combobox:
        """モードの選択肢を足す。choices はタブで違う(順位を数えないモードを除くなど)。"""
        self._mode_choices = choices
        return self.addCombo("モード:", self.mode_var, (label for label, _modes in choices))

    def addPeriod(self) -> ttk.Combobox:
        return self.addCombo("期間:", self.period_var, (label for label, _days in PERIOD_FILTERS))

    def addCheck(
        self, label: str, variable: tk.BooleanVar, *, on_toggle: Callable[[], None]
    ) -> ttk.Checkbutton:
        check = ttk.Checkbutton(self.frame, text=label, variable=variable, command=on_toggle)
        check.grid(row=0, column=self._next_column, padx=(self._leftGap(), 0))
        self._checks.append(check)
        self._next_column += 1
        return check

    def addRightText(self, variable: tk.StringVar) -> ttk.Label:
        """右端に寄せた文字(試合の数など)を足す。最後に呼ぶ。"""
        label = ttk.Label(self.frame, textvariable=variable)
        label.grid(row=0, column=self._next_column, sticky="e")
        self.frame.columnconfigure(self._next_column, weight=1)
        self._next_column += 1
        return label

    def _leftGap(self) -> int:
        return self.ITEM_GAP if self._next_column else 0

    # ---- 値 ----

    def rangeFilter(self) -> GameFilter:
        """表示中のアカウントと、今のモードと期間の条件。addMode がなければ、モードは見ない。"""
        return GameFilter(
            account_id=self._get_account_id(),
            modes=dict(self._mode_choices)[self.mode_var.get()] if self._mode_choices else None,
            since=sinceForPeriod(self.period_var.get(), self._now()),
        )

    def clearRange(self) -> None:
        """モードと期間を「すべて」にする(on_change は呼ばない)。

        「すべて」を選べるモードの選択肢(MODE_FILTERS)を置いたタブで使う。
        """
        self.mode_var.set(ALL_FILTER)
        self.period_var.set(ALL_FILTER)

    def setEnabled(self, enabled: bool) -> None:
        for combo in self._combos:
            combo.configure(state="readonly" if enabled else "disabled")
        for check in self._checks:
            check.configure(state="normal" if enabled else "disabled")
