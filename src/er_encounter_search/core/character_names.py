"""キャラクター名(A6)。docs/PLAN.md 13章。

GET /v1/l10n/{language} が返す URL から言語データ(キーと値を ┃ で区切った行)を
ダウンロードし、`Character/Name/{番号}` の行だけを取り出して DB に保存する。

- ダウンロード先は API とは別のホスト(CloudFront)なので、APIキーは付けない。https 以外は取得しない。
- URL には版(日時)が入っているので、前回と同じ URL ならダウンロードしない。
  そのため、ふだんの呼び出しで増える通信は API の1回だけになる。
"""

import re
import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import requests

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.store import repo
from er_encounter_search.store.db import transaction

L10N_LANGUAGE = "Japanese"
CHARACTER_NAME_PREFIX = "Character/Name/"
SEPARATOR = "┃"
DOWNLOAD_TIMEOUT_SEC = (5.0, 60.0)  # (接続, 読み取り)
# 実測は 4.6MB(2026-12-14)。想定外に大きいものを読み続けないための上限
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
CHUNK_SIZE = 64 * 1024

NAMES_UPDATED = "updated"
NAMES_UNCHANGED = "unchanged"


class CharacterNamesError(Exception):
    """キャラクター名を取得できなかった(ダウンロードの失敗、または中身が想定と違う)。"""


class DownloadSession(Protocol):
    """ダウンロードに使う HTTP セッション(requests.Session と同じ形)。テストでは偽物にする。"""

    def get(self, url: str, *, timeout: tuple[float, float], stream: bool) -> Any: ...


@dataclass(frozen=True)
class CharacterNamesResult:
    status: str  # NAMES_UPDATED か NAMES_UNCHANGED
    count: int  # 保存済みの名前の件数


def parseCharacterNames(text: str) -> dict[int, str]:
    """言語データから、キャラクター番号と名前の対を取り出す。

    - 行は最初の ┃ でキーと値に分ける(値の中の ┃ はそのまま残る)。┃ のない行は読み飛ばす。
    - キーが `Character/Name/` に半角数字が続く形の行だけを使う。
      `Character/Name┃実験名` のような番号のない行は対象外。
    - 同じ番号が複数あれば後の行を使う。名前の前後の空白は取り除き、空の名前は使わない。
    """
    names: dict[int, str] = {}
    for line in text.splitlines():
        key, separator, value = line.partition(SEPARATOR)
        if not separator:
            continue
        key = key.strip()
        if not key.startswith(CHARACTER_NAME_PREFIX):
            continue
        suffix = key[len(CHARACTER_NAME_PREFIX) :]
        # isdecimal() は全角数字も通すので、半角数字だけを番号とみなす
        if re.fullmatch(r"[0-9]+", suffix) is None:
            continue
        name = value.strip()
        if name:
            names[int(suffix)] = name
    return names


def downloadL10nText(
    url: str, session: DownloadSession, max_bytes: int = MAX_DOWNLOAD_BYTES
) -> str:
    """言語データをダウンロードし、テキストとして返す。

    APIキーは付けない(ヘッダーを渡さない)。URL の先は API とは別のホストのため。
    """
    if urlsplit(url).scheme != "https":
        raise CharacterNamesError("https 以外の URL からはダウンロードしません")
    try:
        response = session.get(url, timeout=DOWNLOAD_TIMEOUT_SEC, stream=True)
    except requests.RequestException as error:
        raise CharacterNamesError(f"通信エラー({type(error).__name__})") from None
    try:
        if response.status_code != 200:
            raise CharacterNamesError(
                f"言語データのダウンロードに失敗しました(HTTP {response.status_code})"
            )
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
            total += len(chunk)
            if total > max_bytes:
                raise CharacterNamesError(
                    f"言語データが {max_bytes} バイトを超えたので中止しました"
                )
            chunks.append(chunk)
    except requests.RequestException as error:
        raise CharacterNamesError(f"受信中の通信エラー({type(error).__name__})") from None
    finally:
        response.close()
    try:
        return b"".join(chunks).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CharacterNamesError("言語データを UTF-8 として読めません") from None


def refreshCharacterNames(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    language: str = L10N_LANGUAGE,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]] = requests.Session,
) -> CharacterNamesResult:
    """言語データの URL が前回と違うとき(または名前が未保存のとき)だけ、名前を取り直して保存する。

    API は毎回1回呼ぶ(URL を知るため)。API のエラー(ApiError)は、そのまま送出する。
    キャラクター名が1件も取れなければ、保存済みの名前を消さずに CharacterNamesError を送出する。
    """
    l10n_path = client.getL10nPath(language)
    saved_count = repo.countCharacterNames(conn)
    if saved_count > 0 and repo.getMeta(conn, repo.META_L10N_PATH) == l10n_path:
        return CharacterNamesResult(NAMES_UNCHANGED, saved_count)

    with session_factory() as session:
        text = downloadL10nText(l10n_path, session)
    names = parseCharacterNames(text)
    if not names:
        raise CharacterNamesError("言語データにキャラクター名がありませんでした")
    with transaction(conn):
        repo.replaceCharacterNames(conn, names, l10n_path)
    return CharacterNamesResult(NAMES_UPDATED, len(names))
