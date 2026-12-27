"""テスト用の偽の時計、偽の transport、偽の API サーバー。実際の API は呼ばない。"""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from er_encounter_search.api.client import ErApiClient, TransportResponse
from er_encounter_search.api.rate_limiter import TokenBucket

FIXTURE_DIR = Path(__file__).parent / "fixtures"
TEST_API_KEY = "TEST-KEY-must-not-leak-0123456789"
# 偽の言語データの URL(架空のホスト)。実際の URL と同じく、ファイル名に版を入れておく
L10N_URL_V1 = "https://cdn.example.invalid/l10n/l10n-Japanese-20261210171628.txt"
L10N_URL_V2 = "https://cdn.example.invalid/l10n/l10n-Japanese-20261224120000.txt"


def loadFixture(relative_path: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / relative_path).read_text(encoding="utf-8"))


# 言語データのサンプルに足す、偽のスキルの名前。戦術スキルの名前を求めるのに使う
# (FAKE_GAME_DATA の skillCode の下3桁を 000 にした番号)
FAKE_L10N_SKILL_NAMES = {8001000: "戦術スキルA", 8002000: "戦術スキルB"}


# 偽のゲームデータの戦術スキルの表。列の名前と形は実物(PLAN_STATS.md 10章)に合わせ、値は偽。
# グループ 900010 は、スキルの名前がないので名前を求められない(飛ばす)
def makeSeasonRow(
    season_id: int, name: str, start: str, end: str, *, is_current: int = 0
) -> dict[str, Any]:
    """偽の Season の表の行。"""
    return {
        "seasonID": season_id,
        "seasonName": name,
        "seasonStart": start,
        "seasonEnd": end,
        "isCurrent": is_current,
    }


FAKE_GAME_DATA: dict[str, list[dict[str, Any]]] = {
    "TacticalSkillSetGroup": [
        {"group": 10, "modeType": "1,2,3", "startCode": 11, "active": True},
        {"group": 20, "modeType": "1,2,3", "startCode": 21, "active": True},
        {"group": 900010, "modeType": 4, "startCode": 900011, "active": False},
    ],
    "TacticalSkillSet": [
        {"code": 11, "nextUpgradeCode": 12, "skillCode": 8001001},
        {"code": 12, "nextUpgradeCode": 0, "skillCode": 8001002},
        {"code": 21, "nextUpgradeCode": 0, "skillCode": "8002001, 8002011"},
        {"code": 900011, "nextUpgradeCode": 0, "skillCode": 8900001},
    ],
    # 列の名前と形は実物(PLAN_STATS.md 9章)に合わせ、期間は偽。同期のテストは本当の時刻で動く
    # ので、最後のシーズンは、ずっと続くことにする
    "Season": [
        makeSeasonRow(7, "Season21", "2026-08-13 12:00:00", "2026-11-12 09:00:00"),
        makeSeasonRow(8, "Pre-Season22", "2026-11-12 12:00:00", "2026-11-19 12:00:00"),
        makeSeasonRow(9, "Season22", "2026-11-19 12:00:00", "2099-01-01 09:00:00", is_current=1),
    ],
}
# FAKE_GAME_DATA から求まる戦術スキルの名前
FAKE_TACTICAL_NAMES = {10: "戦術スキルA", 20: "戦術スキルB"}
# loadL10nSample() と FAKE_GAME_DATA から取り出せる名前の件数の表示
SAMPLE_NAME_COUNTS_TEXT = (
    "キャラ 11 件、アイテム 1 件、特性 0 件、スキル 2 件、熟練度 0 件、戦術スキル 2 件"
)


def loadL10nSample() -> bytes:
    """実際の言語データから抜き出した16行(改行は CRLF のまま)に、偽のスキルの名前の行を足す。"""
    data = (FIXTURE_DIR / "l10n_sample.txt").read_bytes()
    if not data.endswith(b"\n"):
        data += b"\r\n"
    lines = [f"Skill/Group/Name/{code}┃{name}" for code, name in FAKE_L10N_SKILL_NAMES.items()]
    return data + "\r\n".join(lines).encode("utf-8") + b"\r\n"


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
        game_data: dict[str, list[dict[str, Any]]] | None = None,
    ):
        self.games_by_nickname = games_by_nickname
        self.page_size = page_size
        self.game_details = game_details if game_details is not None else {}
        self.l10n_paths = l10n_paths if l10n_paths is not None else {"Japanese": L10N_URL_V1}
        # ゲームデータの表(/v2/data/{表の名前})。ない表には本文の code 404 を返す
        self.game_data = copy.deepcopy(FAKE_GAME_DATA) if game_data is None else game_data
        self.user_ids = {
            nickname: f"uid/{index}+tmp" for index, nickname in enumerate(games_by_nickname)
        }
        # 今のランク({ニックネーム: userRank})。ないニックネームには本文の code 404 を返す
        self.ranks: dict[str, dict[str, Any]] = {}
        # 終わったシーズンのランク({シーズンの番号: userRank})。ないシーズンには ranks の値を返す
        self.past_ranks: dict[int, dict[str, Any]] = {}
        self.requests: list[str] = []
        # n 回目(1始まり)のリクエストで、代わりに返す応答
        self.overrides: dict[int, TransportResponse | Callable[[], TransportResponse]] = {}

    def addNickname(self, nickname: str, games: list[dict[str, Any]]) -> None:
        """検索で見つかるアカウントを足す。"""
        self.games_by_nickname[nickname] = games
        self.user_ids[nickname] = f"uid/{len(self.user_ids)}+tmp"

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

        rank_prefix = "/v1/rank/uid/"
        if parts.path.startswith(rank_prefix):
            uid_part, season_part, _team_mode = parts.path[len(rank_prefix) :].split("/")
            user_id = unquote(uid_part)
            nickname = next(name for name, uid in self.user_ids.items() if uid == user_id)
            standing = self.past_ranks.get(int(season_part), self.ranks.get(nickname))
            if standing is not None:
                rank = {"nickname": nickname, **standing}
                return jsonResponse({"code": 200, "message": "Success", "userRank": rank})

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

        data_prefix = "/v2/data/"
        if parts.path.startswith(data_prefix):
            rows = self.game_data.get(unquote(parts.path[len(data_prefix) :]))
            if rows is not None:
                return jsonResponse({"code": 200, "message": "Success", "data": rows})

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


def makeSubAccountRows(nickname: str, own_game_id: int) -> list[dict[str, Any]]:
    """2つ目の自分のアカウントの試合一覧。Rank のフィクスチャの試合と、そのアカウントだけの1試合。

    nickname は、Rank のフィクスチャの参加者の1人。own_game_id の試合詳細はない(404 になる)。
    """
    rows = loadFixture("game_rank.json")["userGames"]
    seat = next(row for row in rows if row["nickname"] == nickname)
    keys = ("nickname", "teamNumber", "gameRank", "characterNum", "startDtm", "matchingMode")
    shared = makeGameRow(FIXTURE_RANK_GAME_ID, **{key: seat[key] for key in keys})
    own = makeGameRow(own_game_id, nickname=nickname, matchingMode=2)
    return [own, shared]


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


def privateTexts(server: FakeErServer, *extra: str) -> list[str]:
    """ログに出てはいけない文字: 偽のサーバーにある全員のニックネームと userId、キーなど。"""
    rows = [row for games in server.games_by_nickname.values() for row in games]
    rows += [row for game in server.game_details.values() for row in game]
    names = {str(row["nickname"]) for row in rows if row.get("nickname")}
    user_ids = {text for uid in server.user_ids.values() for text in (uid, quote(uid, safe=""))}
    return sorted(names | set(server.games_by_nickname) | user_ids | set(extra))
