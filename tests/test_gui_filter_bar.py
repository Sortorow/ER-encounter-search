"""絞り込みの欄(gui/filter_bar.py)のテスト。"""

import tkinter as tk
from datetime import datetime, timedelta, timezone
from tkinter import ttk

import pytest

from er_encounter_search.domain import API_HISTORY_DAYS, DEFAULT_MODES, MODE_COBALT
from er_encounter_search.gui.filter_bar import FilterBar
from er_encounter_search.gui.widgets import ALL_FILTER, MODE_FILTERS
from er_encounter_search.store.game_filter import GameFilter
from game_data import ACCOUNT_ID

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone(timedelta(hours=9)))


@pytest.fixture
def tk_root():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    root.withdraw()
    yield root
    root.destroy()


def makeBar(root, calls):
    bar = FilterBar(
        ttk.Frame(root),
        get_account_id=lambda: ACCOUNT_ID,
        now=lambda: NOW,
        on_change=lambda: calls.append("change"),
    )
    bar.addMode(MODE_FILTERS)
    bar.addPeriod()
    return bar


def testRangeFilterFollowsModeAndPeriod(tk_root):
    calls = []
    bar = makeBar(tk_root, calls)
    since = (NOW - timedelta(days=API_HISTORY_DAYS)).isoformat()
    assert bar.rangeFilter() == GameFilter(modes=DEFAULT_MODES, since=since, account_id=ACCOUNT_ID)

    bar.mode_var.set("Cobalt")
    bar.period_var.set("直近7日")
    since = (NOW - timedelta(days=7)).isoformat()
    assert bar.rangeFilter() == GameFilter(modes=(MODE_COBALT,), since=since, account_id=ACCOUNT_ID)

    bar.clearRange()
    assert bar.mode_var.get() == bar.period_var.get() == ALL_FILTER
    assert bar.rangeFilter() == GameFilter(account_id=ACCOUNT_ID)
    assert calls == []  # 値を直接変えただけでは、読み直さない


def testSelectingCallsOnChangeUnlessTheItemHasItsOwn(tk_root):
    calls = []
    bar = makeBar(tk_root, calls)
    own = bar.addCombo(
        "表示:", tk.StringVar(tk_root), ("A", "B"), on_select=lambda: calls.append("own")
    )
    mode_combo = bar.frame.grid_slaves(row=0, column=1)[0]
    for combo in (mode_combo, own):
        combo.event_generate("<<ComboboxSelected>>")
    assert calls == ["change", "own"]


def testSetEnabledCoversEveryItem(tk_root):
    bar = makeBar(tk_root, [])
    check = bar.addCheck("だけ", tk.BooleanVar(tk_root), on_toggle=lambda: None)
    combos = [w for w in bar.frame.winfo_children() if isinstance(w, ttk.Combobox)]
    assert len(combos) == 2
    bar.setEnabled(False)
    assert {str(w.cget("state")) for w in (*combos, check)} == {"disabled"}
    bar.setEnabled(True)
    assert {str(w.cget("state")) for w in combos} == {"readonly"}
    assert str(check.cget("state")) == "normal"
