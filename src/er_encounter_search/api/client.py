"""Eternal Return Open API の HTTP クライアント。

HTTP の呼び出しは _request() の1か所に集め、その中でレート制限、成功判定、
429 の再試行、403 での停止を行う。APIキーはログにも例外メッセージにも出さない。
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, urlencode

import requests

from er_encounter_search.api.errors import (
    ApiAuthError,
    ApiError,
    ApiNotFoundError,
    ApiRateLimitError,
    ApiResponseError,
)
from er_encounter_search.api.models import UserGameRow, parseUserGameRow
from er_encounter_search.api.rate_limiter import Clock, SystemClock, TokenBucket

BASE_URL = "https://open-api.bser.io"
DEFAULT_TIMEOUT_SEC = 30.0
MAX_RETRIES_429 = 3
RETRY_BACKOFF_SEC = (1.5, 3.0, 6.0)


@dataclass(frozen=True)
class TransportResponse:
    """HTTP レスポンスのうち、クライアントが使う部分。"""

    status_code: int
    text: str
    headers: dict[str, str] = field(default_factory=dict)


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
    return seconds if seconds >= 0 else None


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
    ):
        self._api_key = api_key
        self.rate_limiter = rate_limiter
        self.transport = transport if transport is not None else RequestsTransport()
        self.clock = clock if clock is not None else SystemClock()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def __repr__(self) -> str:
        # APIキーを repr に出さない
        return f"ErApiClient(base_url={self.base_url!r})"

    def _request(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """GET を送り、成功した本文(dict)を返す。失敗は ApiError の派生クラスで送出する。"""
        url = self.base_url + path
        if params:
            url += "?" + urlencode(params)
        headers = {"x-api-key": self._api_key, "accept": "application/json"}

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
                self.clock.sleep(wait_seconds)
                continue
            if code == 403:
                raise ApiAuthError(f"403: APIキーまたは権限を確認してください: {path}")
            if code == 404:
                raise ApiNotFoundError(f"404: {path}")
            raise ApiError(f"想定外の応答(HTTP {response.status_code}, code={code!r}): {path}")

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

    def iterUserGames(
        self, user_id: str, start_cursor: str | None = None
    ) -> Iterator[list[UserGameRow]]:
        """ユーザーの試合一覧を、ページ単位で返す。行には、そのユーザーの成績も入れる。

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
            yield [parseUserGameRow(raw, with_own_stats=True) for raw in raw_rows]

            next_value = body.get("next")
            if next_value is None or next_value == "":
                return
            cursor = str(next_value)
            if cursor in seen_cursors:
                raise ApiResponseError("同じページ送りのカーソルが繰り返されました")
            seen_cursors.add(cursor)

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

    def getGame(self, game_id: int) -> list[UserGameRow]:
        """試合の全参加者の行を取得する。成績は取り出さない(他人の行を含むため)。"""
        body = self._request(f"/v1/games/{int(game_id)}")
        raw_rows = body.get("userGames")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise ApiResponseError(f"試合 {game_id} の userGames がありません")
        return [parseUserGameRow(raw) for raw in raw_rows]
