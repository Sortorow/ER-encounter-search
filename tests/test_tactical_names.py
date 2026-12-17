"""戦術スキルの名前(core/tactical_names.py)のテスト。値はすべて偽のもの。"""

import pytest

from er_encounter_search.api.errors import ApiResponseError
from er_encounter_search.core import tactical_names as tn
from fakes import (
    FAKE_GAME_DATA,
    FAKE_L10N_SKILL_NAMES,
    FAKE_TACTICAL_NAMES,
    FakeErServer,
    QueuedTransport,
    jsonResponse,
    makeClient,
)

GROUP_ROWS = FAKE_GAME_DATA[tn.GROUP_TABLE]
SET_ROWS = FAKE_GAME_DATA[tn.SET_TABLE]


def testBuildNamesFollowsStartCodeAndSkillGroup():
    # 10 → 11 → 8001001 → 8001000、20 → 21 → "8002001, 8002011" → 8002000。
    # 900010 は、スキルの名前がないので飛ばす
    assert tn.buildTacticalNames(GROUP_ROWS, SET_ROWS, FAKE_L10N_SKILL_NAMES) == FAKE_TACTICAL_NAMES


def testParseSkillCodeAcceptsNumberOrLeadingNumberInText():
    assert tn.parseSkillCode(8001001) == 8001001
    assert tn.parseSkillCode("8002001, 8002011") == 8002001
    assert tn.parseSkillCode(" 7") == 7
    for value in ("abc", "", True, 0, -5, None, 1.5, [8001001]):
        assert tn.parseSkillCode(value) is None


def testSkillGroupDropsTheLastThreeDigits():
    assert tn.skillGroupOf(8001001) == 8001000
    assert tn.skillGroupOf(8001999) == 8001000
    assert tn.skillGroupOf(8002000) == 8002000


def testBuildNamesSkipsMalformedRows():
    groups = [
        {"group": "10", "startCode": 11},  # 番号が文字列
        {"group": True, "startCode": 11},  # 真偽値
        {"group": 20},  # startCode がない
        {"group": 30, "startCode": 99},  # Set の表にない
        {"group": 40, "startCode": 41},
    ]
    sets = [{"code": 41, "skillCode": 8001001}, {"code": "99", "skillCode": 8002001}]
    assert tn.buildTacticalNames(groups, sets, FAKE_L10N_SKILL_NAMES) == {40: "戦術スキルA"}


def testBuildNamesFailsWhenTablesAreEmptyOrNoNameIsFound():
    with pytest.raises(tn.TacticalNamesError, match="空"):
        tn.buildTacticalNames([], SET_ROWS, FAKE_L10N_SKILL_NAMES)
    with pytest.raises(tn.TacticalNamesError, match="空"):
        tn.buildTacticalNames(GROUP_ROWS, [], FAKE_L10N_SKILL_NAMES)
    with pytest.raises(tn.TacticalNamesError, match="1件も"):
        tn.buildTacticalNames(GROUP_ROWS, SET_ROWS, {})


def testFetchReadsTheTwoTables():
    api = FakeErServer({})
    assert tn.fetchTacticalNames(makeClient(api), FAKE_L10N_SKILL_NAMES) == FAKE_TACTICAL_NAMES
    assert api.requests == [
        "https://open-api.bser.io/v2/data/TacticalSkillSetGroup",
        "https://open-api.bser.io/v2/data/TacticalSkillSet",
    ]


def testGetGameDataKeepsOnlyRowsAndRejectsNonList():
    transport = QueuedTransport(
        [
            jsonResponse({"code": 200, "data": [{"code": 1}, "x", 2]}),
            jsonResponse({"code": 200, "data": {"code": 1}}),
        ]
    )
    client = makeClient(transport)
    assert client.getGameData("Some Table") == [{"code": 1}]
    # 表の名前は URL の1区切りとして符号化する
    assert transport.calls[0][0] == "https://open-api.bser.io/v2/data/Some%20Table"
    with pytest.raises(ApiResponseError):
        client.getGameData("Other")
