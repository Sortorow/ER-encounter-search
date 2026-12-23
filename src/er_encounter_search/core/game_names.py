"""名前の辞書(キャラクター、アイテム、特性、スキル、熟練度、戦術スキル)。

docs/PLAN.md 13章(A6)、PLAN_STATS.md 4.4節。

GET /v1/l10n/{language} が返す URL から言語データ(キーと値を ┃ で区切った行)を
ダウンロードし、`Character/Name/{番号}` などの行だけを取り出して DB(game_names)に保存する。

- ダウンロード先は API とは別のホスト(CloudFront)なので、APIキーは付けない。https 以外は取得しない。
- URL には版(日時)が入っているので、前回と同じ URL ならダウンロードしない。
  そのため、ふだんの呼び出しで増える通信は API の1回だけになる。
- ただし、取り出す名前の種類を足したとき(NAMES_VERSION を上げたとき)は、URL が同じでも取り直す。
- 戦術スキルの名前は、取り直すときに、ゲームデータの表も2つ取得して求める(core/tactical_names.py)。
  表を読めなくても、ほかの名前は保存し、戦術スキルは前の名前を残す。その印を meta に残し、
  次の同期では表だけを取り直す(言語データはダウンロードし直さない)。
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
from er_encounter_search.api.errors import ApiAuthError, ApiError, ApiRateLimitError
from er_encounter_search.core.tactical_names import TacticalNamesError, fetchTacticalNames
from er_encounter_search.store import meta_repo, name_repo
from er_encounter_search.store.db import transaction

L10N_LANGUAGE = "Japanese"
# 名前の種類と、言語データのキーの形(この後に番号が続く)。番号は、試合の行の値と同じ
NAME_KEY_PREFIXES = {
    name_repo.KIND_CHARACTER: "Character/Name/",  # characterNum
    name_repo.KIND_ITEM: "Item/Name/",  # equipment などのアイテムの番号
    name_repo.KIND_TRAIT: "Trait/Name/",  # traitFirstCore、traitFirstSub、traitSecondSub
    name_repo.KIND_SKILL: "Skill/Group/Name/",  # skillOrderInfo、skillLevelInfo のスキルの番号
}
# 熟練度(武器など)の番号と、その英語の名前。番号は bestWeapon と masteryLevel のキーの値。
# 公式リファレンス(2026-11-17 版)の 4.5節 MasteryCode の表から写した(12 は欠番)。
# 言語データのキーは番号ではなく英語の名前(MasteryType/Glove など)なので、この表で番号に直す
MASTERY_CODES = {
    0: "None",
    1: "Glove",
    2: "Tonfa",
    3: "Bat",
    4: "Whip",
    5: "HighAngleFire",
    6: "DirectFire",
    7: "Bow",
    8: "CrossBow",
    9: "Pistol",
    10: "AssaultRifle",
    11: "SniperRifle",
    13: "Hammer",
    14: "Axe",
    15: "OneHandSword",
    16: "TwoHandSword",
    17: "Polearm",
    18: "DualSword",
    19: "Spear",
    20: "Nunchaku",
    21: "Rapier",
    22: "Guitar",
    23: "Camera",
    24: "Arcana",
    25: "VFArm",
    101: "Craft",
    102: "Search",
    103: "Move",
    201: "Defense",
    202: "Hunt",
}
MASTERY_KEY_PREFIX = "MasteryType/"
# 言語データのキーから熟練度の番号を引く表
MASTERY_KEYS = {MASTERY_KEY_PREFIX + name: code for code, name in MASTERY_CODES.items()}
# 言語データだけで決まる名前の種類
L10N_NAME_KINDS = (*NAME_KEY_PREFIXES, name_repo.KIND_MASTERY)
# 名前の種類(表示の順)。戦術スキルは、ゲームデータの表も使って求める
NAME_KINDS = (*L10N_NAME_KINDS, name_repo.KIND_TACTICAL)
# 取り出す名前の種類の版。NAME_KEY_PREFIXES や MASTERY_CODES を変えたら上げる
# (URL が同じでも取り直すため)。2: 熟練度を足した。3: 戦術スキルを足した
NAMES_VERSION = 3
# 結果の表示に使う、種類の呼び名
KIND_LABELS = {
    name_repo.KIND_CHARACTER: "キャラ",
    name_repo.KIND_ITEM: "アイテム",
    name_repo.KIND_TRAIT: "特性",
    name_repo.KIND_SKILL: "スキル",
    name_repo.KIND_MASTERY: "熟練度",
    name_repo.KIND_TACTICAL: "戦術スキル",
}
SEPARATOR = "┃"
DOWNLOAD_TIMEOUT_SEC = (5.0, 60.0)  # (接続, 読み取り)
# 実測は 4.6MB(2026-12-14)。想定外に大きいものを読み続けないための上限
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
CHUNK_SIZE = 64 * 1024

NAMES_UPDATED = "updated"
NAMES_UNCHANGED = "unchanged"


class GameNamesError(Exception):
    """名前を取得できなかった(ダウンロードの失敗、または中身が想定と違う)。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


class DownloadSession(Protocol):
    """ダウンロードに使う HTTP セッション(requests.Session と同じ形)。テストでは偽物にする。"""

    def get(self, url: str, *, timeout: tuple[float, float], stream: bool) -> Any: ...


@dataclass(frozen=True)
class GameNamesResult:
    status: str  # NAMES_UPDATED か NAMES_UNCHANGED
    counts: dict[str, int]  # 種類ごとの、保存済みの名前の件数
    # 戦術スキルの名前だけを更新できなかったときの理由(ほかの名前は更新できている)
    tactical_error: str | None = None


@dataclass(frozen=True)
class _TacticalAttempt:
    names: dict[int, str] | None  # 失敗したときは None
    error: str | None = None
    # 認証エラーとレート制限。このあとの同期も失敗するので、保存した後に送出し直す
    fatal: ApiError | None = None


def parseGameNames(text: str) -> dict[str, dict[int, str]]:
    """言語データから、種類ごとに、番号と名前の対を取り出す。

    - 行は最初の ┃ でキーと値に分ける(値の中の ┃ はそのまま残る)。┃ のない行は読み飛ばす。
    - キーが NAME_KEY_PREFIXES のどれかに半角数字が続く形の行だけを使う。
      `Character/Name┃実験名` のような番号のない行や、`Skill/Group/Desc/…` のような説明の行は
      対象外。
    - 熟練度は、キーが MASTERY_KEYS のどれかと完全に一致する行だけを使う
      (`MasteryType/Glove/Desc` などの説明の行や、表にない熟練度は対象外)。
    - 同じ番号が複数あれば後の行を使う。名前の前後の空白は取り除き、空の名前は使わない。
    - 返す辞書には、名前が1件もない種類も(空の辞書で)入れる。戦術スキルは入れない
      (ゲームデータの表も使うため。refreshGameNames で求める)。
    """
    names: dict[str, dict[int, str]] = {kind: {} for kind in L10N_NAME_KINDS}
    for line in text.splitlines():
        key, separator, value = line.partition(SEPARATOR)
        if not separator:
            continue
        key = key.strip()
        name = value.strip()
        if not name:
            continue
        mastery_code = MASTERY_KEYS.get(key)
        if mastery_code is not None:
            names[name_repo.KIND_MASTERY][mastery_code] = name
            continue
        for kind, prefix in NAME_KEY_PREFIXES.items():
            if not key.startswith(prefix):
                continue
            suffix = key[len(prefix) :]
            # isdecimal() は全角数字も通すので、半角数字だけを番号とみなす
            if re.fullmatch(r"[0-9]+", suffix) is not None:
                names[kind][int(suffix)] = name
            break
    return names


def describeCounts(counts: dict[str, int]) -> str:
    """種類ごとの件数の表示(「キャラ 96 件、アイテム 1126 件、…」)。"""
    return "、".join(f"{KIND_LABELS[kind]} {counts.get(kind, 0)} 件" for kind in NAME_KINDS)


def countSavedNames(conn: sqlite3.Connection) -> dict[str, int]:
    return {kind: name_repo.countGameNames(conn, kind) for kind in NAME_KINDS}


def downloadL10nText(
    url: str, session: DownloadSession, max_bytes: int = MAX_DOWNLOAD_BYTES
) -> str:
    """言語データをダウンロードし、テキストとして返す。

    APIキーは付けない(ヘッダーを渡さない)。URL の先は API とは別のホストのため。
    """
    if urlsplit(url).scheme != "https":
        raise GameNamesError("https 以外の URL からはダウンロードしません")
    try:
        response = session.get(url, timeout=DOWNLOAD_TIMEOUT_SEC, stream=True)
    except requests.RequestException as error:
        raise GameNamesError(f"通信エラー({type(error).__name__})") from None
    try:
        if response.status_code != 200:
            raise GameNamesError(
                f"言語データのダウンロードに失敗しました(HTTP {response.status_code})"
            )
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
            total += len(chunk)
            if total > max_bytes:
                raise GameNamesError(f"言語データが {max_bytes} バイトを超えたので中止しました")
            chunks.append(chunk)
    except requests.RequestException as error:
        raise GameNamesError(f"受信中の通信エラー({type(error).__name__})") from None
    finally:
        response.close()
    try:
        return b"".join(chunks).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise GameNamesError("言語データを UTF-8 として読めません") from None


def tryTacticalNames(client: ErApiClient, skill_names: dict[int, str]) -> _TacticalAttempt:
    """戦術スキルの名前を求める。失敗しても例外にせず、理由を返す(ほかの名前と切り離すため)。"""
    try:
        return _TacticalAttempt(fetchTacticalNames(client, skill_names))
    except (ApiAuthError, ApiRateLimitError) as error:
        return _TacticalAttempt(None, str(error), error)
    except (ApiError, TacticalNamesError) as error:
        return _TacticalAttempt(None, str(error))


def refreshGameNames(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    language: str = L10N_LANGUAGE,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]] = requests.Session,
) -> GameNamesResult:
    """名前を取り直して保存する。次のどれかのときだけダウンロードする。

    - 言語データの URL が前回と違う(ゲームが更新された)
    - キャラクター名がまだない
    - 取り出す名前の種類が前回と違う(NAMES_VERSION が上がった)

    API は毎回1回呼ぶ(URL を知るため)。ダウンロードしたときは、戦術スキルのために
    ゲームデータの表も2つ取得する(API 2回)。API のエラー(ApiError)は、そのまま送出する。
    キャラクター名が1件も取れなければ、保存済みの名前を消さずに GameNamesError を送出する。
    ほかの種類は、名前がなくても失敗にしない。

    戦術スキルの名前を求められなかったときは、ほかの名前だけを更新し、戦術スキルは前の名前を
    残して、結果の tactical_error に理由を入れる。次の呼び出しでは(ダウンロードが要らなくても)
    表だけを取り直す。ただし、表の取得が認証エラーかレート制限で失敗したときは、ほかの名前を
    保存した後に、その例外を送出する。
    """
    l10n_path = client.getL10nPath(language)
    saved = countSavedNames(conn)
    if (
        saved[name_repo.KIND_CHARACTER] > 0
        and meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == l10n_path
        and meta_repo.getMeta(conn, meta_repo.META_L10N_NAMES_VERSION) == str(NAMES_VERSION)
    ):
        if meta_repo.getMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING) is None:
            return GameNamesResult(NAMES_UNCHANGED, saved)
        return _retryTacticalNames(client, conn, saved)

    with session_factory() as session:
        text = downloadL10nText(l10n_path, session)
    names = parseGameNames(text)
    if not names[name_repo.KIND_CHARACTER]:
        raise GameNamesError("言語データにキャラクター名がありませんでした")
    tactical = tryTacticalNames(client, names[name_repo.KIND_SKILL])
    with transaction(conn):
        if tactical.names is None:
            # 戦術スキルは前の名前を残し、次の同期で表だけを取り直す
            names[name_repo.KIND_TACTICAL] = name_repo.loadGameNames(conn, name_repo.KIND_TACTICAL)
            meta_repo.setMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING, "1")
        else:
            names[name_repo.KIND_TACTICAL] = tactical.names
            meta_repo.deleteMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING)
        name_repo.replaceGameNames(conn, names, l10n_path)
        meta_repo.setMeta(conn, meta_repo.META_L10N_NAMES_VERSION, str(NAMES_VERSION))
    if tactical.fatal is not None:
        raise tactical.fatal
    return GameNamesResult(
        NAMES_UPDATED,
        {kind: len(kind_names) for kind, kind_names in names.items()},
        tactical.error,
    )


def _retryTacticalNames(
    client: ErApiClient, conn: sqlite3.Connection, saved: dict[str, int]
) -> GameNamesResult:
    """前回求められなかった戦術スキルの名前を、表だけを取り直して求める。

    スキルの名前は DB に保存済みなので、言語データはダウンロードし直さない。
    """
    tactical = tryTacticalNames(client, name_repo.loadGameNames(conn, name_repo.KIND_SKILL))
    if tactical.fatal is not None:
        raise tactical.fatal
    if tactical.names is None:
        return GameNamesResult(NAMES_UNCHANGED, saved, tactical.error)
    with transaction(conn):
        name_repo.replaceGameNamesOfKind(conn, name_repo.KIND_TACTICAL, tactical.names)
        meta_repo.deleteMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING)
    return GameNamesResult(NAMES_UPDATED, countSavedNames(conn))
