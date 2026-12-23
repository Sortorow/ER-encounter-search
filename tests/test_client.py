from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from er_encounter_search.api.client import TransportError, TransportResponse
from er_encounter_search.api.errors import (
    ApiAuthError,
    ApiError,
    ApiNotFoundError,
    ApiRateLimitError,
    ApiResponseError,
)
from fakes import (
    FAKE_OWN_STATS,
    TEST_API_KEY,
    FakeClock,
    QueuedTransport,
    jsonResponse,
    loadFixture,
    makeClient,
    withOwnStats,
)

NICKNAME_OK = loadFixture("user_nickname.json")
NICKNAME_NOT_FOUND = loadFixture("user_nickname_not_found.json")
PAGE1 = loadFixture("user_games_page1.json")
PAGE2 = loadFixture("user_games_page2.json")
GAME_RANK = loadFixture("game_rank.json")


def testGetUserIdSuccessSendsKeyHeaderAndEncodesQuery():
    transport = QueuedTransport([jsonResponse(NICKNAME_OK)])
    client = makeClient(transport)
    assert client.getUserId("Me 日本語&x") == "anon-user-id-1"
    url, headers, timeout = transport.calls[0]
    parts = urlsplit(url)
    assert parts.path == "/v1/user/nickname"
    assert parse_qs(parts.query) == {"query": ["Me 日本語&x"]}
    assert headers["x-api-key"] == TEST_API_KEY
    assert timeout == 30.0


def testGetUserIdReturnsNoneOnBodyCode404():
    transport = QueuedTransport([jsonResponse(NICKNAME_NOT_FOUND)])
    assert makeClient(transport).getUserId("nobody") is None


def testGetUserIdReturnsNoneOnHttp404():
    transport = QueuedTransport([TransportResponse(404, "")])
    assert makeClient(transport).getUserId("nobody") is None


def testGetUserIdRequiresUserId():
    transport = QueuedTransport([jsonResponse({"code": 200, "user": {"nickname": "Me"}})])
    with pytest.raises(ApiResponseError):
        makeClient(transport).getUserId("Me")


def testRetryAfterHeaderIsRespected():
    clock = FakeClock()
    transport = QueuedTransport(
        [TransportResponse(429, "", {"retry-after": "2"}), jsonResponse(NICKNAME_OK)]
    )
    client = makeClient(transport, clock)
    assert client.getUserId("Me") is not None
    # 2秒(Retry-After)待ったあと、レート制限の待ちは発生しない(すでに1秒以上たっている)
    assert clock.sleeps == [2.0]
    assert len(transport.calls) == 2


def test429WithoutRetryAfterUsesBackoff():
    clock = FakeClock()
    transport = QueuedTransport([TransportResponse(429, ""), jsonResponse(NICKNAME_OK)])
    makeClient(transport, clock).getUserId("Me")
    assert clock.sleeps == [1.5]


def testBodyCode429IsRetried():
    clock = FakeClock()
    transport = QueuedTransport([jsonResponse({"code": 429}), jsonResponse(NICKNAME_OK)])
    makeClient(transport, clock).getUserId("Me")
    assert clock.sleeps == [1.5]


def test429ExceedingLimitRaises():
    clock = FakeClock()
    transport = QueuedTransport([TransportResponse(429, "")] * 4)
    with pytest.raises(ApiRateLimitError):
        makeClient(transport, clock).getUserId("Me")
    assert len(transport.calls) == 4
    assert clock.sleeps == [1.5, 3.0, 6.0]


def test403StopsWithoutRetry():
    transport = QueuedTransport([TransportResponse(403, "Forbidden")])
    with pytest.raises(ApiAuthError):
        makeClient(transport).getUserId("Me")
    assert len(transport.calls) == 1


def test5xxRaisesPlainApiError():
    transport = QueuedTransport([TransportResponse(503, "")])
    with pytest.raises(ApiError) as caught:
        makeClient(transport).getUserId("Me")
    assert type(caught.value) is ApiError
    assert len(transport.calls) == 1


def testTransportErrorRaisesPlainApiError():
    transport = QueuedTransport([TransportError("ConnectTimeout")])
    with pytest.raises(ApiError) as caught:
        makeClient(transport).getUserId("Me")
    assert type(caught.value) is ApiError


def testInvalidJsonRaisesResponseError():
    transport = QueuedTransport([TransportResponse(200, "<html>")])
    with pytest.raises(ApiResponseError):
        makeClient(transport).getUserId("Me")


@pytest.mark.parametrize(
    "response",
    [
        TransportResponse(403, ""),
        TransportResponse(429, ""),
        TransportResponse(500, ""),
        TransportResponse(200, "<html>"),
        TransportError("ConnectionError"),
    ],
)
def testApiKeyNeverAppearsInErrors(response):
    transport = QueuedTransport([response] * 4)
    client = makeClient(transport)
    with pytest.raises(ApiError) as caught:
        client.getUserId("Me")
    assert TEST_API_KEY not in str(caught.value)
    assert TEST_API_KEY not in repr(caught.value)
    assert TEST_API_KEY not in repr(client)


def testEveryRequestGoesThroughRateLimiter():
    clock = FakeClock()
    transport = QueuedTransport([jsonResponse(NICKNAME_OK)] * 3)
    client = makeClient(transport, clock)
    for _ in range(3):
        client.getUserId("Me")
    assert clock.sleeps == [pytest.approx(1.0), pytest.approx(1.0)]


def testIterUserGamesPagesAndEncodesUserId():
    # 2ページ目を最後のページにするため、next を取り除く
    last_page = {key: value for key, value in PAGE2.items() if key != "next"}
    transport = QueuedTransport([jsonResponse(PAGE1), jsonResponse(last_page)])
    pages = list(makeClient(transport).iterUserGames("uid/with+chars="))
    assert [[row.game_id for row in page.rows] for page in pages] == [
        list(range(1020, 1010, -1)),
        list(range(1010, 1000, -1)),
    ]
    first_url, second_url = (call[0] for call in transport.calls)
    assert urlsplit(first_url).path == "/v1/user/games/uid/uid%2Fwith%2Bchars%3D"
    assert urlsplit(first_url).query == ""
    assert parse_qs(urlsplit(second_url).query) == {"next": [str(PAGE1["next"])]}


def testIterUserGamesStopsOnEmptyPage():
    transport = QueuedTransport([jsonResponse({"code": 200, "userGames": [], "next": 5})])
    assert list(makeClient(transport).iterUserGames("uid")) == []
    assert len(transport.calls) == 1


def testIterUserGamesIsLazy():
    transport = QueuedTransport([jsonResponse(PAGE1), jsonResponse(PAGE2)])
    iterator = makeClient(transport).iterUserGames("uid")
    next(iterator)
    # 次のページは、求められるまで取得しない(キャンセルのため)
    assert len(transport.calls) == 1


def testIterUserGamesDetectsRepeatedCursor():
    transport = QueuedTransport([jsonResponse(PAGE1), jsonResponse(PAGE1)])
    with pytest.raises(ApiResponseError):
        list(makeClient(transport).iterUserGames("uid"))


def testGetGameReturnsAllRows():
    transport = QueuedTransport([jsonResponse(GAME_RANK)])
    game_rows = makeClient(transport).getGame(1003)
    assert len(game_rows.rows) == 24
    assert game_rows.skipped == 0
    assert urlsplit(transport.calls[0][0]).path == "/v1/games/1003"


def testGetGameNotFound():
    transport = QueuedTransport([jsonResponse({"code": 404})])
    with pytest.raises(ApiNotFoundError):
        makeClient(transport).getGame(1)


def testGetGameRequiresRows():
    transport = QueuedTransport([jsonResponse({"code": 200, "userGames": []})])
    with pytest.raises(ApiResponseError):
        makeClient(transport).getGame(1)


# 公式リファレンス(2.4.2節)の応答の形。URL は架空のもの
L10N_OK = {
    "code": 200,
    "message": "Success",
    "data": {"l10Path": "https://cdn.example.invalid/l10n/Japanese.txt"},
}


def testGetL10nPathReturnsDownloadUrl():
    transport = QueuedTransport([jsonResponse(L10N_OK)])
    assert makeClient(transport).getL10nPath("Japanese") == L10N_OK["data"]["l10Path"]
    url, headers, _ = transport.calls[0]
    assert urlsplit(url).path == "/v1/l10n/Japanese"
    # API 自体には APIキーを付ける(ダウンロードには付けない。それは呼び出し側の責任)
    assert headers["x-api-key"] == TEST_API_KEY


@pytest.mark.parametrize(
    "body",
    [
        {"code": 200},
        {"code": 200, "data": {}},
        {"code": 200, "data": {"l10Path": ""}},
        {"code": 200, "data": {"l10Path": 1}},
        {"code": 200, "data": "x"},
    ],
)
def testGetL10nPathRequiresPath(body):
    transport = QueuedTransport([jsonResponse(body)])
    with pytest.raises(ApiResponseError):
        makeClient(transport).getL10nPath("Japanese")


def testUserGamesRowsCarryOwnStatsButGameRowsDoNot():
    page = {
        "code": 200,
        "userGames": [withOwnStats(row) for row in PAGE1["userGames"]],
    }
    game = {"code": 200, "userGames": [withOwnStats(row) for row in GAME_RANK["userGames"]]}
    transport = QueuedTransport([jsonResponse(page), jsonResponse(game)])
    client = makeClient(transport)

    (page_rows,) = list(client.iterUserGames("uid"))
    rows = page_rows.rows
    assert all(row.own_stats is not None for row in rows)
    assert rows[0].own_stats["playerKill"] == FAKE_OWN_STATS["playerKill"]
    # 試合詳細の行(他人の行を含む)からは取り出さない
    assert all(row.own_stats is None for row in client.getGame(1003).rows)


# ---- API の仕様変更への備え(docs/PLAN_REFACTORING.md の R1) ----


@pytest.mark.parametrize("seconds", ["61", "86400", "1e300"])
def testLongRetryAfterStopsWithoutWaiting(seconds):
    clock = FakeClock()
    transport = QueuedTransport([TransportResponse(429, "", {"retry-after": seconds})])
    client = makeClient(transport, clock)
    client._now = lambda: datetime.fromisoformat("2026-12-20T09:00:00+09:00")
    with pytest.raises(ApiRateLimitError) as caught:
        client.getUserId("Me")
    assert clock.sleeps == []
    assert len(transport.calls) == 1
    if seconds == "86400":
        assert "2026-12-21 09:00 ごろまで待つように" in str(caught.value)


def testRetryAfterAtLimitIsStillWaited():
    clock = FakeClock()
    transport = QueuedTransport(
        [TransportResponse(429, "", {"retry-after": "60"}), jsonResponse(NICKNAME_OK)]
    )
    makeClient(transport, clock).getUserId("Me")
    assert clock.sleeps == [60.0]


@pytest.mark.parametrize("value", ["inf", "nan", "-1", "Wed, 23 Dec 2026 00:00:00 GMT"])
def testUnusableRetryAfterFallsBackToBackoff(value):
    clock = FakeClock()
    transport = QueuedTransport(
        [TransportResponse(429, "", {"retry-after": value}), jsonResponse(NICKNAME_OK)]
    )
    makeClient(transport, clock).getUserId("Me")
    assert clock.sleeps == [1.5]


def withoutKey(row: dict, key: str) -> dict:
    return {name: value for name, value in row.items() if name != key}


def testUnreadableListRowIsSkippedAndCounted():
    rows = [dict(row) for row in PAGE1["userGames"]]
    rows[3] = withoutKey(rows[3], "teamNumber")
    rows[5] = "broken"
    transport = QueuedTransport([jsonResponse({"code": 200, "userGames": rows})])
    (page,) = list(makeClient(transport).iterUserGames("uid"))
    assert len(page.rows) == 8
    assert page.skipped == 2
    assert "teamNumber" in page.first_error


def testUnreadablePageIsReturnedAndTheNextPageIsRead():
    broken = [withoutKey(row, "teamNumber") for row in PAGE1["userGames"]]
    transport = QueuedTransport(
        [
            jsonResponse({**PAGE1, "userGames": broken}),
            jsonResponse(withoutKey(PAGE2, "next")),
        ]
    )
    pages = list(makeClient(transport).iterUserGames("uid"))
    assert [(len(page.rows), page.skipped) for page in pages] == [(0, 10), (10, 0)]


def testGetGameSkipsUnreadableParticipant():
    rows = [dict(row) for row in GAME_RANK["userGames"]]
    rows[0]["nickname"] = ""
    transport = QueuedTransport([jsonResponse({"code": 200, "userGames": rows})])
    game_rows = makeClient(transport).getGame(1003)
    assert (len(game_rows.rows), game_rows.skipped) == (23, 1)


def testGetGameFailsWhenNoRowIsReadable():
    rows = [withoutKey(row, "teamNumber") for row in GAME_RANK["userGames"]]
    transport = QueuedTransport([jsonResponse({"code": 200, "userGames": rows})])
    with pytest.raises(ApiResponseError, match="1つも読めませんでした.*teamNumber"):
        makeClient(transport).getGame(1003)


def testUnknownFieldsAreCollectedOnlyFromTheList():
    rows = [withOwnStats(row) for row in PAGE1["userGames"]]
    rows[1] = withoutKey({**rows[1], "newModeInfo": {"x": "SomeName"}}, "teamNumber")
    game = [withOwnStats(row) for row in GAME_RANK["userGames"]]
    transport = QueuedTransport(
        [
            jsonResponse({"code": 200, "userGames": rows}),
            jsonResponse({"code": 200, "userGames": game}),
        ]
    )
    client = makeClient(transport)
    (page,) = list(client.iterUserGames("uid"))
    # 読めない行からも集める。値は持たない
    assert page.unknown_fields == {"unknownFutureKey": "int", "newModeInfo": "dict"}
    assert client.getGame(1003).unknown_fields == {}
