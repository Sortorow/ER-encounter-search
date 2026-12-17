"""テスト用の偽の時計、偽の transport、偽の API サーバー。実際の API は呼ばない。"""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from er_encounter_search.api.client import ErApiClient, TransportResponse
from er_encounter_search.api.rate_limiter import TokenBucket

FIXTURE_DIR = Path(__file__).parent / "fixtures"
TEST_API_KEY = "TEST-KEY-must-not-leak-0123456789"
# 偽の言語データの URL(架空のホスト)。実際の URL と同じく、ファイル名に版を入れておく
L10N_URL_V1 = "https://cdn.example.invalid/l10n/l10n-Japanese-20261210171628.txt"
L10N_URL_V2 = "https://cdn.example.invalid/l10n/l10n-Japanese-20261224120000.txt"


def loadFixture(relative_path: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / relative_path).read_text(encoding="utf-8"))


def loadL10nSample() -> bytes:
    """実際の言語データから抜き出した16行(改行は CRLF のまま)。"""
    return (FIXTURE_DIR / "l10n_sample.txt").read_bytes()


class FakeClock:
    """偽の時計。sleep() は実際には待たず、時刻を進めて記録する。"""

    def __init__(self, start: float = 1000.0):
        self.current = start
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += max(0.0, seconds)

    def advance(self, seconds: float) -> None:
        self.current += seconds


def jsonResponse(
    body: Any, status_code: int = 200, headers: dict[str, str] | None = None
) -> TransportResponse:
    return TransportResponse(status_code, json.dumps(body), headers or {})


class QueuedTransport:
    """あらかじめ並べた応答を順に返す transport。"""

    def __init__(self, responses: list[TransportResponse | Exception]):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def get(self, url: str, headers: dict[str, str], timeout: float) -> TransportResponse:
        self.calls.append((url, dict(headers), timeout))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def makeClient(transport: Any, clock: FakeClock | None = None) -> ErApiClient:
    clock = clock if clock is not None else FakeClock()
    return ErApiClient(
        TEST_API_KEY, TokenBucket(rate_per_sec=1.0, clock=clock), transport, clock=clock
    )


def makeGameRow(game_id: int, **overrides: Any) -> dict[str, Any]:
    """匿名化したフィクスチャの1行を元に、試合の行(生の JSON 形式)を作る。"""
    template = loadFixture("user_games_page1.json")["userGames"][0]
    row = copy.deepcopy(template)
    row["gameId"] = game_id
    # game_id が大きいほど新しい試合になるように、開始時刻を決める
    minutes = game_id % 1440
    row["startDtm"] = f"2026-12-10T{minutes // 60:02d}:{minutes % 60:02d}:00.000+0900"
    row.update(overrides)
    return row


# 一覧の自分の行の成績(偽の値。キーの名前と値の形だけを実物に合わせる。PLAN_STATS.md 4.2節)
FAKE_OWN_STATS: dict[str, Any] = {
    "playerKill": 3,
    "playerAssistant": 5,
    "playerDeaths": 1,
    "damageToPlayer": 12345,
    "attackSpeed": 0.5,
    "gambit": False,
    "mmrBefore": 1000,
    "mmrGain": 15,
    "mmrAfter": 1015,
    "equipment": {"0": 101101, "1": 202202, "2": 203303, "3": 204404, "4": 205505},
    "equipFirstItemForLog": {"0": [101101], "1": [202202]},
    "traitFirstCore": 7000000,
    "traitFirstSub": [7000001, 7000002],
    "skillOrderInfo": {"1": 1099100, "2": 1099200},
    "foodCraftCount": [0, 1, 2],
    "eventMissionResult": {},
}
# 保存した後の形(killDetails、deathDetails は数値の辞書になる)
FAKE_OWN_STATS_SAVED: dict[str, Any] = {
    **FAKE_OWN_STATS,
    "killDetails": {"11": 2, "22": 1},
    "deathDetails": {"33": 1},
}
# 一覧の行にあっても保存しないもの(偽の値)
FAKE_EXCLUDED_FIELDS: dict[str, Any] = {
    "killer": "OtherPlayer",
    "killerCharacter": "SomeCharacter",
    "killerUserNum": 123,
    "placeOfDeath": "SomePlace",
    "serverName": "SomeServer",
    "creditSource": {"Kill": 1.0},
    "battleZone1Winner": 1,
    "gainedNormalMmrKFactor": 0.1,
    "mlbot": False,
    "unknownFutureKey": 1,
}


def withOwnStats(row: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """試合の行(生の JSON 形式)に、偽の成績と、保存しないはずのフィールドを足す。"""
    return {
        **row,
        **FAKE_OWN_STATS,
        "killDetails": '{"11":2,"22":1}',
        "deathDetails": '{"33":1}',
        **FAKE_EXCLUDED_FIELDS,
        **overrides,
    }


class FakeErServer:
    """ニックネーム検索、試合一覧、試合詳細、言語データの URL に答える偽の API サーバー。

    transport として使う。
    games_by_nickname の各リストは、新しい順に並べておく。
    ページ送りの next は、リストの位置を表す整数にする。
    game_details は {gameId: 試合詳細の userGames}。ない gameId には本文の code 404 を返す。
    l10n_paths は {言語: 言語データの URL}。ない言語には本文の code 404 を返す。
    """

    def __init__(
        self,
        games_by_nickname: dict[str, list[dict[str, Any]]],
        page_size: int = 10,
        game_details: dict[int, list[dict[str, Any]]] | None = None,
        l10n_paths: dict[str, str] | None = None,
    ):
        self.games_by_nickname = games_by_nickname
        self.page_size = page_size
        self.game_details = game_details if game_details is not None else {}
        self.l10n_paths = l10n_paths if l10n_paths is not None else {"Japanese": L10N_URL_V1}
        self.user_ids = {
            nickname: f"uid/{index}+tmp" for index, nickname in enumerate(games_by_nickname)
        }
        self.requests: list[str] = []
        # n 回目(1始まり)のリクエストで、代わりに返す応答
        self.overrides: dict[int, TransportResponse | Callable[[], TransportResponse]] = {}

    def get(self, url: str, headers: dict[str, str], timeout: float) -> TransportResponse:
        self.requests.append(url)
        override = self.overrides.get(len(self.requests))
        if override is not None:
            return override() if callable(override) else override

        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if parts.path == "/v1/user/nickname":
            nickname = query["query"][0]
            if nickname not in self.user_ids:
                return jsonResponse({"code": 404, "message": "Not Found"})
            user = {"userId": self.user_ids[nickname], "nickname": nickname}
            return jsonResponse({"code": 200, "message": "Success", "user": user})

        prefix = "/v1/user/games/uid/"
        if parts.path.startswith(prefix):
            user_id = unquote(parts.path[len(prefix) :])
            nickname = next(name for name, uid in self.user_ids.items() if uid == user_id)
            games = self.games_by_nickname[nickname]
            start = int(query["next"][0]) if "next" in query else 0
            body: dict[str, Any] = {
                "code": 200,
                "message": "Success",
                "userGames": games[start : start + self.page_size],
            }
            if start + self.page_size < len(games):
                body["next"] = start + self.page_size
            return jsonResponse(body)

        game_prefix = "/v1/games/"
        if parts.path.startswith(game_prefix):
            rows = self.game_details.get(int(parts.path[len(game_prefix) :]))
            if rows is not None:
                return jsonResponse({"code": 200, "message": "Success", "userGames": rows})

        l10n_prefix = "/v1/l10n/"
        if parts.path.startswith(l10n_prefix):
            l10n_path = self.l10n_paths.get(unquote(parts.path[len(l10n_prefix) :]))
            if l10n_path is not None:
                return jsonResponse(
                    {"code": 200, "message": "Success", "data": {"l10Path": l10n_path}}
                )

        return jsonResponse({"code": 404, "message": "Not Found"})

    def requestedGameIds(self) -> list[int]:
        """試合詳細を要求した gameId を、要求した順に返す。"""
        prefix = "/v1/games/"
        return [
            int(urlsplit(url).path[len(prefix) :])
            for url in self.requests
            if urlsplit(url).path.startswith(prefix)
        ]

    def countRequests(self, path_prefix: str) -> int:
        return sum(1 for url in self.requests if urlsplit(url).path.startswith(path_prefix))


# フィクスチャの自分のニックネームと、詳細のフィクスチャがある試合
FIXTURE_MY_NICKNAME = "MyPlayer"
FIXTURE_RANK_GAME_ID = 1003
FIXTURE_NORMAL_GAME_ID = 1020


def loadFixtureListRows() -> list[dict[str, Any]]:
    """自分の試合一覧のフィクスチャ(2ページ、20件。新しい順)。"""
    return [
        row
        for name in ("user_games_page1.json", "user_games_page2.json")
        for row in loadFixture(name)["userGames"]
    ]


def loadFixtureGameDetails() -> dict[int, list[dict[str, Any]]]:
    return {
        FIXTURE_RANK_GAME_ID: loadFixture("game_rank.json")["userGames"],
        FIXTURE_NORMAL_GAME_ID: loadFixture("game_normal.json")["userGames"],
    }


def makeFixtureServer(*, only_detailed: bool = False) -> FakeErServer:
    """フィクスチャの自分の試合と試合詳細を返す偽のサーバー。

    only_detailed が False なら一覧は20件で、詳細があるのは2件だけ(ほかは本文の code 404)。
    True なら、詳細がある2件だけを一覧に入れる(全件が確定する)。
    """
    details = loadFixtureGameDetails()
    rows = loadFixtureListRows()
    if only_detailed:
        rows = [row for row in rows if row["gameId"] in details]
    return FakeErServer({FIXTURE_MY_NICKNAME: rows}, game_details=details)


class HookedTransport:
    """リクエストを送る前に before(url) を呼んでから、本物の偽サーバーに渡す transport。

    同期の途中でキャンセルしたり、スレッドを止めて待たせたりするテストに使う。
    """

    def __init__(self, server: FakeErServer, before: Callable[[str], None]):
        self.server = server
        self.before = before

    def get(self, url: str, headers: dict[str, str], timeout: float) -> TransportResponse:
        self.before(url)
        return self.server.get(url, headers, timeout)


class FakeDownloadResponse:
    """requests.Response のうち、ダウンロードで使う部分の偽物。"""

    def __init__(self, status_code: int, body: bytes, chunk_size: int = 7):
        self.status_code = status_code
        self.body = body
        # 分割して返しても正しく読めることを確かめるため、小さく区切る
        self.chunk_size = chunk_size
        self.headers = {"content-type": "plain/text"}
        self.closed = False

    def iter_content(self, chunk_size: int):
        for start in range(0, len(self.body), self.chunk_size):
            yield self.body[start : start + self.chunk_size]

    def close(self) -> None:
        self.closed = True


class FakeDownloadServer:
    """言語データのダウンロード先(CloudFront)の偽物。requests.Session の代わりに使う。

    files は {URL: 本文}。ない URL には HTTP 404 を返す。
    session_factory として `lambda: server` を渡す(with 文で使えるようにしてある)。
    """

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.responses: list[FakeDownloadResponse] = []

    def __enter__(self) -> FakeDownloadServer:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        return None

    def get(self, url: str, **kwargs: Any) -> FakeDownloadResponse:
        self.calls.append((url, kwargs))
        body = self.files.get(url)
        response = (
            FakeDownloadResponse(404, b"") if body is None else FakeDownloadResponse(200, body)
        )
        self.responses.append(response)
        return response
