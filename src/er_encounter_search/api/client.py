"""Eternal Return Open API の HTTP クライアント。

HTTP の呼び出しは _request() の1か所に集め、その中でレート制限、成功判定、
429 の再試行、403 での停止を行う。APIキーはログにも例外メッセージにも出さない。
"""

import json
import logging
import math
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol, TypeGuard
from urllib.parse import quote, urlencode

import requests

from er_encounter_search.api.errors import (
    ApiAuthError,
    ApiError,
    ApiNotFoundError,
    ApiRateLimitError,
    ApiResponseError,
)
from er_encounter_search.api.models import GameRows, parseUserGameRows
from er_encounter_search.api.rate_limiter import Clock, SystemClock, TokenBucket
from er_encounter_search.time_util import nowDatetime

BASE_URL = "https://open-api.bser.io"
# ランクの API に渡すチームの人数の種類(matchingTeamMode)。Rank は3人のチーム
RANK_TEAM_MODE = 3
DEFAULT_TIMEOUT_SEC = 30.0
MAX_RETRIES_429 = 3
RETRY_BACKOFF_SEC = (1.5, 3.0, 6.0)
# 429 の Retry-After を、これより長くは待たない(待っている間は、キャンセルも効かないため)
MAX_RETRY_AFTER_SEC = 60.0
# パスの中の userId(エラーの文とログには出さない)
_USER_ID_IN_PATH = re.compile(r"(/uid/)[^/]+")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TransportResponse:
    """HTTP レスポンスのうち、クライアントが使う部分。"""

    status_code: int
    text: str
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RankStanding:
    """あるシーズンの、今のランクの順位と RP。server_rank は、値がなければ None。"""

    rp: int
    rank: int
    server_rank: int | None


class TransportError(Exception):
    """接続失敗やタイムアウトなど、HTTP レスポンスを受け取れなかったことを表す。"""


class Transport(Protocol):
    """HTTP の送信部分。テストではフェイクに差し替える。"""

    def get(self, url: str, headers: dict[str, str], timeout: float) -> TransportResponse: ...


class RequestsTransport:
    """requests を使った実際の送信部分。"""

    def __init__(self) -> None:
        self._session = requests.Session()

    def get(self, url: str, headers: dict[str, str], timeout: float) -> TransportResponse:
        try:
            response = self._session.get(url, headers=headers, timeout=timeout)
        except requests.RequestException as error:
            # 例外の文字列にヘッダー(APIキー)が含まれないよう、種類だけを伝える
            raise TransportError(type(error).__name__) from None
        return TransportResponse(
            status_code=response.status_code,
            text=response.text,
            headers={key.lower(): value for key, value in response.headers.items()},
        )


def _parseRetryAfter(headers: dict[str, str]) -> float | None:
    """Retry-After ヘッダーを秒数として読む。秒数でなければ None。"""
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _isInt(value: Any) -> TypeGuard[int]:
    """整数か(真偽値は除く)。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _describeLongWait(wait_seconds: float, now: datetime) -> str:
    """長く待つように言われたときの文。いつまでかを、日時で出す。"""
    try:
        until = f"{now + timedelta(seconds=wait_seconds):%Y-%m-%d %H:%M} ごろまで"
    except OverflowError:
        until = "とても長い間"
    return f"429: API から、{until}待つように求められました"


class ErApiClient:
    """Eternal Return Open API のクライアント。"""

    def __init__(
        self,
        api_key: str,
        rate_limiter: TokenBucket,
        transport: Transport | None = None,
        clock: Clock | None = None,
        base_url: str = BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        now: Callable[[], datetime] = nowDatetime,
    ):
        self._api_key = api_key
        self.rate_limiter = rate_limiter
        self.transport = transport if transport is not None else RequestsTransport()
        self.clock = clock if clock is not None else SystemClock()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._now = now

    def __repr__(self) -> str:
        # APIキーを repr に出さない
        return f"ErApiClient(base_url={self.base_url!r})"

    def _request(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """GET を送り、成功した本文(dict)を返す。失敗は ApiError の派生クラスで送出する。"""
        url = self.base_url + path
        if params:
            url += "?" + urlencode(params)
        headers = {"x-api-key": self._api_key, "accept": "application/json"}
        # ここから先でパスを使うのは、エラーの文だけ
        path = _USER_ID_IN_PATH.sub(r"\1…", path)

        for attempt in range(MAX_RETRIES_429 + 1):
            self.rate_limiter.acquire()
            try:
                response = self.transport.get(url, headers, self.timeout)
            except TransportError as error:
                raise ApiError(f"通信エラー({error}): {path}") from None

            body: dict[str, Any] | None = None
            code: Any = response.status_code
            if response.status_code == 200:
                body = self._parseBody(response.text, path)
                code = body.get("code")

            if code == 200 and body is not None:
                return body
            if code == 429:
                if attempt >= MAX_RETRIES_429:
                    raise ApiRateLimitError(
                        f"429 が {MAX_RETRIES_429} 回の再試行後も続きました: {path}"
                    )
                wait_seconds = _parseRetryAfter(response.headers)
                if wait_seconds is None:
                    wait_seconds = RETRY_BACKOFF_SEC[min(attempt, len(RETRY_BACKOFF_SEC) - 1)]
                elif wait_seconds > MAX_RETRY_AFTER_SEC:
                    raise ApiRateLimitError(
                        f"{_describeLongWait(wait_seconds, self._now())}: {path}"
                    )
                logger.warning(
                    "429 を受け取りました。%.1f 秒待って、もう一度試します", wait_seconds
                )
                self.clock.sleep(wait_seconds)
                continue
            if code == 403:
                raise ApiAuthError(f"403: APIキーまたは権限を確認してください: {path}")
            if code == 404:
                raise ApiNotFoundError(f"404: {path}")
            code_text = code if isinstance(code, int) else type(code).__name__
            raise ApiError(f"想定外の応答(HTTP {response.status_code}, code={code_text}): {path}")

        # ループは必ず return か raise で抜けるので、ここには来ない
        raise AssertionError("unreachable")

    @staticmethod
    def _parseBody(text: str, path: str) -> dict[str, Any]:
        try:
            body = json.loads(text)
        except ValueError:
            raise ApiResponseError(f"JSON として解釈できません: {path}") from None
        if not isinstance(body, dict):
            raise ApiResponseError(f"本文がオブジェクトではありません: {path}")
        return body

    def getUserId(self, nickname: str) -> str | None:
        """ニックネームから一時的な userId を取得する。見つからなければ None。

        userId は一時的な値なので、DB に保存してはいけない。
        """
        try:
            body = self._request("/v1/user/nickname", {"query": nickname})
        except ApiNotFoundError:
            return None
        user = body.get("user")
        user_id = user.get("userId") if isinstance(user, dict) else None
        if not isinstance(user_id, str) or user_id == "":
            raise ApiResponseError("user.userId がありません")
        return user_id

    def iterUserGames(self, user_id: str, start_cursor: str | None = None) -> Iterator[GameRows]:
        """ユーザーの試合一覧を、ページ単位で返す。行には、そのユーザーの成績も入れる。

        読めない行は飛ばして数える。1行も読めないページも、そのまま返す(止めるかどうかは
        呼び出し側で決める。新しいモードの試合だけが並ぶこともあるため)。
        次のページは、呼び出し側が次の要素を求めたときに初めて取得する。
        """
        path = "/v1/user/games/uid/" + quote(user_id, safe="")
        cursor = start_cursor
        seen_cursors: set[str] = {start_cursor} if start_cursor is not None else set()
        while True:
            params = {"next": cursor} if cursor is not None else None
            body = self._request(path, params)
            raw_rows = body.get("userGames")
            if raw_rows is None:
                return
            if not isinstance(raw_rows, list):
                raise ApiResponseError("userGames が配列ではありません")
            if not raw_rows:
                return
            yield parseUserGameRows(raw_rows, with_own_stats=True)

            next_value = body.get("next")
            if next_value is None or next_value == "":
                return
            cursor = str(next_value)
            if cursor in seen_cursors:
                raise ApiResponseError("同じページ送りのカーソルが繰り返されました")
            seen_cursors.add(cursor)

    def getRank(self, user_id: str, season_id: int) -> RankStanding | None:
        """そのシーズンの順位を取得する。順位がなければ(Rank の試合をしていないなど)None。"""
        path = f"/v1/rank/uid/{quote(user_id, safe='')}/{int(season_id)}/{RANK_TEAM_MODE}"
        try:
            body = self._request(path)
        except ApiNotFoundError:
            return None
        user_rank = body.get("userRank")
        if user_rank is None:
            return None
        if not isinstance(user_rank, dict):
            raise ApiResponseError("userRank がオブジェクトではありません")
        rp, rank, server_rank = (user_rank.get(key) for key in ("mmr", "rank", "serverRank"))
        if not _isInt(rp) or not _isInt(rank):
            raise ApiResponseError("userRank の mmr か rank が整数ではありません")
        # 順位は1から。0 は「順位なし」とみなす
        if rank < 1:
            return None
        return RankStanding(rp, rank, server_rank if _isInt(server_rank) and server_rank else None)

    def getL10nPath(self, language: str) -> str:
        """言語データ(キーと値のテキスト)のダウンロード用 URL を取得する。

        URL の先は API とは別のホストかもしれない。ダウンロードには APIキーを付けないこと。
        """
        body = self._request("/v1/l10n/" + quote(language, safe=""))
        data = body.get("data")
        l10n_path = data.get("l10Path") if isinstance(data, dict) else None
        if not isinstance(l10n_path, str) or l10n_path == "":
            raise ApiResponseError("data.l10Path がありません")
        return l10n_path

    def getGameData(self, meta_type: str) -> list[dict[str, Any]]:
        """ゲームデータの表(GET /v2/data/{metaType})の行を取得する。

        ゲームの公開データで、自分の情報は使わない。行の形は表ごとに違うので、辞書のまま返す。
        """
        body = self._request("/v2/data/" + quote(meta_type, safe=""))
        data = body.get("data")
        if not isinstance(data, list):
            raise ApiResponseError(f"{meta_type} の data が配列ではありません")
        return [row for row in data if isinstance(row, dict)]

    def getGame(self, game_id: int, *, with_stats: bool = False) -> GameRows:
        """試合の全参加者の行を取得する。

        成績は、ふだんは取り出さない(他人の行を含むため)。with_stats は、1試合の比較
        (core/game_comparison.py)でだけ True にする。取り出した成績は保存しないこと。
        読めない行は飛ばして数える。1行も読めなければ ApiResponseError。
        """
        body = self._request(f"/v1/games/{int(game_id)}")
        raw_rows = body.get("userGames")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise ApiResponseError(f"試合 {game_id} の userGames がありません")
        game_rows = parseUserGameRows(raw_rows, with_own_stats=with_stats)
        if not game_rows.rows:
            raise ApiResponseError(
                f"試合 {game_id} の行を1つも読めませんでした({game_rows.first_error})"
            )
        return game_rows
