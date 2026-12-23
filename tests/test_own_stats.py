"""自分の成績の取り出し(api/own_stats.py)のテスト。値はすべて偽の値。"""

import math

import pytest

from er_encounter_search.api.own_stats import (
    DETAIL_COUNT_KEYS,
    OWN_STATS_KEYS,
    extractOwnStats,
    findUnknownFields,
    isAllowedValue,
    parseDetailCounts,
)
from fakes import FAKE_EXCLUDED_FIELDS, FAKE_OWN_STATS, FAKE_OWN_STATS_SAVED, withOwnStats

# my_games にすでにあるキー(成績には入れない)
MY_GAMES_KEYS = (
    "gameId",
    "startDtm",
    "matchingMode",
    "matchingTeamMode",
    "seasonId",
    "characterNum",
    "gameRank",
    "teamNumber",
    "nickname",
)


def testKeepsAllowedValuesAndDropsTheRest():
    raw = withOwnStats({"gameId": 1, "nickname": "Me", "startDtm": "2026-12-10T21:00:00+09:00"})
    assert extractOwnStats(raw) == FAKE_OWN_STATS_SAVED


def testAllowListFollowsTheExclusionRules():
    assert len(OWN_STATS_KEYS) == 285
    for key in OWN_STATS_KEYS:
        lowered = key.lower()
        assert "killer" not in lowered, key
        assert "usernum" not in lowered, key
        assert not key.startswith("battleZone"), key
    for key in (*MY_GAMES_KEYS, *FAKE_EXCLUDED_FIELDS):
        assert key not in OWN_STATS_KEYS, key
    assert DETAIL_COUNT_KEYS <= OWN_STATS_KEYS
    # 偽の成績で使うキーは、許可リストにある(テストの前提)
    assert set(FAKE_OWN_STATS) <= OWN_STATS_KEYS


@pytest.mark.parametrize(
    "value",
    [
        0,
        -24,
        1.5,
        True,
        [],
        [1, 2.5, False],
        {},
        {"0": 1, "12": 2.5},
        {"0": [101], "1": []},
    ],
)
def testAllowedValueShapes(value):
    assert isAllowedValue(value)


@pytest.mark.parametrize(
    "value",
    [
        "text",
        None,
        math.nan,
        math.inf,
        ["a"],
        [[1]],
        [None],
        {"name": 1},
        {"1": "text"},
        {"1": {"2": 3}},
        {"1": [None]},
        {"１": 1},  # 全角の数字はキーとして認めない
    ],
)
def testRejectedValueShapes(value):
    assert not isAllowedValue(value)


def testValueOfUnexpectedShapeIsDroppedButOthersStay():
    raw = {"playerKill": "3", "playerDeaths": 1, "equipment": {"weapon": 101}}
    assert extractOwnStats(raw) == {"playerDeaths": 1}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('{"11":2,"22":1}', {"11": 2, "22": 1}),
        ("{}", {}),
        ({"11": 2}, {"11": 2}),  # 辞書で返るようになっても受け付ける
        ("not json", None),
        ('["11"]', None),
        ('{"name":1}', None),
        ('{"11":"2"}', None),
        ('{"11":true}', None),
        ('{"11":1.5}', None),
        (3, None),
        (None, None),
    ],
)
def testParseDetailCounts(value, expected):
    assert parseDetailCounts(value) == expected


def testUnreadableDetailCountsAreDropped():
    raw = {"killDetails": "broken", "deathDetails": '{"33":1}', "playerKill": 0}
    assert extractOwnStats(raw) == {"deathDetails": {"33": 1}, "playerKill": 0}


@pytest.mark.parametrize(
    "key",
    ["playerKill", "nickname", "killer2", "killerUserNum", "causeOfDeath3", "battleZone2Winner"],
)
def testKnownKeysAreNotReportedAsUnknown(key):
    assert findUnknownFields({key: "x"}) == {}


def testUnknownFieldsHaveOnlyNamesAndTypes():
    raw = {"fooCount": 1, "fooRate": 0.5, "fooFlag": True, "fooText": "Name", "fooNone": None}
    assert findUnknownFields(raw) == {
        "fooCount": "int",
        "fooRate": "float",
        "fooFlag": "bool",
        "fooText": "str",
        "fooNone": "null",
    }
