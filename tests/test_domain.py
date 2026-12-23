"""決まった値(domain.py)のテスト。モードを1つ足せば、画面と集計が付いてくることを確かめる。"""

from er_encounter_search import domain
from er_encounter_search.config import AppConfig
from er_encounter_search.gui.widgets import MODE_FILTERS, RANKED_MODE_FILTERS


def testModeNumbersAreUnique():
    assert len(domain.MODE_NAMES) == len(domain.GAME_MODES)


def testDefaultModesCanBeSelectedAndRanked():
    assert set(domain.DEFAULT_MODES) <= set(domain.SELECTABLE_MODES)
    assert not set(domain.DEFAULT_MODES) & domain.UNRANKED_MODES
    assert AppConfig().target_modes == list(domain.DEFAULT_MODES)


def testModeFiltersComeFromTheTable():
    """絞り込みの選択肢の文字は、前の版と同じ。"""
    assert MODE_FILTERS == (
        ("Normal と Rank", (2, 3)),
        ("Normal", (2,)),
        ("Rank", (3,)),
        ("Cobalt", (6,)),
        ("すべて", None),
    )
    assert RANKED_MODE_FILTERS == MODE_FILTERS[:3]
