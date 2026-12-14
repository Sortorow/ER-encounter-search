"""表示用の整形(display.py)のテスト。"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from er_encounter_search.display import (
    describeStaleSync,
    formatCharacter,
    formatDtm,
    formatDuration,
    formatElapsed,
    formatMode,
    formatParty,
    formatRank,
    formatRelation,
)

JST = timezone(timedelta(hours=9))


@pytest.mark.parametrize(
    ("pre_made", "expected"),
    [(1, "ソロ"), (2, "2人組"), (3, "3人組"), (0, "-"), (None, "-")],
)
def testFormatParty(pre_made, expected):
    assert formatParty(pre_made) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(420, "約7分"), (90, "約2分"), (89, "約89秒"), (30, "約30秒"), (0.2, "約1秒")],
)
def testFormatDuration(seconds, expected):
    assert formatDuration(seconds) == expected


def testFormatDtmKeepsOffset():
    # UTC に変換せず、保存したオフセットのまま表示する
    assert formatDtm("2026-12-07T20:17:05+09:00") == "2026-12-07 20:17"
    assert formatDtm("2026-12-07T11:17:05+00:00") == "2026-12-07 11:17"


@pytest.mark.parametrize(
    ("mode", "expected"), [(2, "Normal"), (3, "Rank"), (6, "Cobalt"), (99, "99")]
)
def testFormatMode(mode, expected):
    assert formatMode(mode) == expected


def testFormatRelationAndRank():
    assert formatRelation("ally") == "味方"
    assert formatRelation("enemy") == "敵"
    assert formatRank(1) == "#1"
    assert formatRank(None) == "-"


def testFormatCharacterFallsBackToNumber():
    assert formatCharacter("ビヒョン", 88) == "ビヒョン"
    assert formatCharacter(None, 88) == "88"
    assert formatCharacter(None, None) == "-"


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        (timedelta(seconds=-30), "たった今"),  # 時計のずれで未来になった
        (timedelta(seconds=59), "たった今"),
        (timedelta(minutes=1), "1分前"),
        (timedelta(minutes=59, seconds=59), "59分前"),
        (timedelta(hours=1), "1時間前"),
        (timedelta(hours=23, minutes=59), "23時間前"),
        (timedelta(days=1), "1日前"),
        (timedelta(days=81, hours=5), "81日前"),
    ],
)
def testFormatElapsed(elapsed, expected):
    since = datetime(2026, 12, 14, 12, 0, tzinfo=JST)
    assert formatElapsed(since, since + elapsed) == expected


@pytest.mark.parametrize(
    ("elapsed", "expected_start"),
    [
        (timedelta(days=79, hours=23), None),
        (timedelta(days=80), None),  # ちょうど80日はまだ出さない(「80日を超えたら」)
        (timedelta(days=80, seconds=1), "最終同期から80日を超えました。90日を超えると"),
        (timedelta(days=90), "最終同期から80日を超えました。"),
        (timedelta(days=90, seconds=1), "最終同期から90日を超えました。取りこぼした試合が"),
    ],
)
def testDescribeStaleSync(elapsed, expected_start):
    last_sync = datetime(2026, 9, 1, 21, 0, tzinfo=JST)
    message = describeStaleSync(last_sync, last_sync + elapsed)
    if expected_start is None:
        assert message is None
    else:
        assert message.startswith(expected_start)
        assert message.endswith("早めに最新の情報を取得してください")


def testFormatElapsedComparesAcrossOffsets():
    # 12:00(+09:00)は 03:00(UTC)。オフセットが違っても時刻として比べるので、05:00(UTC)なら2時間前
    since = datetime(2026, 12, 14, 12, 0, tzinfo=JST)
    now = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)
    assert formatElapsed(since, now) == "2時間前"
