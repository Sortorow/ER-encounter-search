import pytest

from er_encounter_search.api.errors import ApiResponseError
from er_encounter_search.api.models import normalizeStartDtm, parseUserGameRow
from fakes import FAKE_OWN_STATS, loadFixture, withOwnStats


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-10T21:34:56.051+0900", "2026-12-10T21:34:56+09:00"),
        ("2026-12-10T21:34:56+09:00", "2026-12-10T21:34:56+09:00"),
        ("2026-12-10T12:34:56Z", "2026-12-10T12:34:56+00:00"),
        ("2026-12-10T12:34:56.999999-0500", "2026-12-10T12:34:56-05:00"),
    ],
)
def testNormalizeStartDtmKeepsOffset(raw, expected):
    assert normalizeStartDtm(raw) == expected


@pytest.mark.parametrize("raw", ["2026-12-10T21:34:56", "not a date", "", None, 1700000000])
def testNormalizeStartDtmRejectsInvalid(raw):
    with pytest.raises(ApiResponseError):
        normalizeStartDtm(raw)


def firstRow() -> dict:
    return dict(loadFixture("user_games_page1.json")["userGames"][0])


def testParseUserGameRowFromFixture():
    row = parseUserGameRow(firstRow())
    assert row.game_id == 1020
    assert row.nickname == "MyPlayer"
    assert row.matching_mode == 2
    assert row.matching_team_mode == 3
    assert row.team_number == 3
    assert row.game_rank == 5
    assert row.pre_made == 1
    # 実際の表記(+0900、秒未満3桁)から正規化される
    assert row.start_dtm == "2026-12-12T17:22:02+09:00"


@pytest.mark.parametrize(
    "missing_key", ["gameId", "nickname", "matchingMode", "teamNumber", "startDtm"]
)
def testParseUserGameRowRequiresFields(missing_key):
    raw = firstRow()
    del raw[missing_key]
    with pytest.raises(ApiResponseError):
        parseUserGameRow(raw)


def testParseUserGameRowRejectsBoolAsInt():
    raw = firstRow()
    raw["teamNumber"] = True
    with pytest.raises(ApiResponseError):
        parseUserGameRow(raw)


def testParseUserGameRowReadsBotValues():
    # 試合一覧の行には mlbot だけがあり、isMLBot と botLevel はない
    row = parseUserGameRow(firstRow())
    assert (row.ml_bot, row.is_ml_bot, row.bot_level) == (False, None, None)

    detail = loadFixture("game_rank.json")["userGames"][0]
    row = parseUserGameRow(detail)
    assert (row.ml_bot, row.is_ml_bot, row.bot_level) == (False, False, 0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(True, True), (False, False), (1, True), (0, False), (2, None), ("true", None), (None, None)],
)
def testBotFlagIsLenient(value, expected):
    raw = firstRow()
    raw["isMLBot"] = value
    raw["botLevel"] = "high"  # 型が想定外でもエラーにしない
    row = parseUserGameRow(raw)
    assert row.is_ml_bot is expected
    assert row.bot_level is None


def testParseUserGameRowAllowsMissingOptionalFields():
    raw = firstRow()
    for key in ("preMade", "gameRank", "characterNum", "victory", "giveUp", "seasonId"):
        del raw[key]
    row = parseUserGameRow(raw)
    assert row.pre_made is None
    assert row.game_rank is None


def testOwnStatsAreExtractedOnlyWhenAsked():
    raw = withOwnStats(firstRow())
    assert parseUserGameRow(raw).own_stats is None
    stats = parseUserGameRow(raw, with_own_stats=True).own_stats
    assert stats is not None
    assert stats["playerKill"] == FAKE_OWN_STATS["playerKill"]
    assert stats["killDetails"] == {"11": 2, "22": 1}
    assert "killer" not in stats and "nickname" not in stats


def testUnexpectedOwnStatsDoNotFailTheRow():
    # 成績の値の形が想定外でも、試合の行の読み取りは失敗にしない
    raw = withOwnStats(firstRow(), playerKill="many", killDetails="broken")
    row = parseUserGameRow(raw, with_own_stats=True)
    assert row.game_id == firstRow()["gameId"]
    assert "playerKill" not in row.own_stats and "killDetails" not in row.own_stats


def testUnexpectedVictoryDoesNotFailTheRow():
    # 使っていない値なので、型が変わっても行は読める
    raw = firstRow()
    raw["victory"] = "won"
    assert parseUserGameRow(raw).victory is None
