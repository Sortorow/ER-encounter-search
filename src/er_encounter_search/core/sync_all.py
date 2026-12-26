"""方式A の同期の手順(CLI の sync と GUI で共通)。docs/PLAN.md 4.2節。

1. 名前(キャラクター、アイテムなど)の確認
   名前は表示のためだけに使うので、取得に失敗しても警告して続ける。
   ただし、認証エラーとレート制限は、このあとの手順も失敗するので止める。
2. 自分の試合一覧の同期(full で、全体を読み直すか、差分だけを読むかを選ぶ。my_games_sync.py)
   - 全体: 画面の「同期」、CLI の sync。削除した範囲の試合も取り直す
   - 差分: 画面の「最新の情報を取得」、CLI の update。削除した範囲の試合は取り直さない
3. 試合詳細の取得

名前を最初にするのは、時間のかかる試合詳細の取得を途中で中断しても、
名前は取得済みにしておくため(通信はふだん1回で、すぐ終わる)。

進捗は on_event に、次の型の値で通知する。
- SyncStepStarted: 各手順の開始
- GameNamesOutcome: 手順1の結果
- MyGamesProgress、MyGamesSyncResult: 手順2の進捗と結果
- EncounterProgress、EncounterSyncResult: 手順3の進捗と結果
"""

import logging
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass

import requests

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiAuthError, ApiError, ApiRateLimitError
from er_encounter_search.config import ApiKeyNotFoundError, ConfigError
from er_encounter_search.core.encounter_sync import (
    EncounterProgress,
    EncounterSyncResult,
    syncEncounters,
)
from er_encounter_search.core.game_names import (
    NAMES_UPDATED,
    DownloadSession,
    GameNamesError,
    countSavedNames,
    describeCounts,
    refreshGameNames,
)
from er_encounter_search.core.my_games_sync import (
    MyGamesProgress,
    MyGamesSyncResult,
    MyNicknameNotFoundError,
    syncMyGames,
)
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.store import name_repo
from er_encounter_search.store.db import DbUpgradeError, SchemaVersionError
from er_encounter_search.store.sync_lock import SyncLockedError

STEP_COUNT = 3
STEP_GAME_NAMES = 1
STEP_MY_GAMES = 2
STEP_ENCOUNTERS = 3

logger = logging.getLogger(__name__)

NICKNAME_MISSING_MESSAGE = (
    "自分のニックネームが未設定です。"
    "python -m er_encounter_search config --my-nickname <名前> で設定してください"
)


@dataclass(frozen=True)
class SyncStepStarted:
    """手順の開始。index は1始まり。"""

    index: int
    total: int
    title: str


@dataclass(frozen=True)
class GameNamesOutcome:
    """手順1の結果。取得に失敗したときは error に理由が入る。"""

    status: str | None  # NAMES_UPDATED か NAMES_UNCHANGED。失敗したときは None
    counts: dict[str, int]  # 種類ごとの、使える名前の件数(失敗したときは保存済みの件数)
    error: str | None = None
    # 戦術スキルの名前だけを更新できなかったときの理由(ほかの名前は更新できている)
    tactical_error: str | None = None

    @property
    def ok(self) -> bool:
        """名前の手順が失敗しなかったか(戦術スキルだけの失敗は含まない)。"""
        return self.error is None

    @property
    def has_warning(self) -> bool:
        """利用者に知らせることがあるか(名前の手順の失敗か、戦術スキルだけの失敗)。"""
        return self.error is not None or self.tactical_error is not None

    def describe(self) -> str:
        if self.error is None:
            label = "更新しました" if self.status == NAMES_UPDATED else "変更なし"
            text = f"名前: {label}({describeCounts(self.counts)})"
            if self.tactical_error is not None:
                text += (
                    f"。戦術スキルの名前は更新できませんでした({self.tactical_error})。"
                    "次の同期で取り直します"
                )
            return text
        if self.counts.get(name_repo.KIND_CHARACTER, 0) > 0:
            fallback = "保存済みの名前を使います"
        else:
            fallback = "検索では番号で表示します"
        return f"名前(キャラクター、アイテムなど)を取得できませんでした({self.error})。{fallback}"


@dataclass(frozen=True)
class SyncAllResult:
    """同期全体の結果。キャンセルで手前の手順で止まったときは、その先の結果は None。"""

    names: GameNamesOutcome | None
    my_games: MyGamesSyncResult | None
    encounters: EncounterSyncResult | None
    cancelled: bool


type SyncEvent = (
    SyncStepStarted
    | GameNamesOutcome
    | MyGamesProgress
    | MyGamesSyncResult
    | EncounterProgress
    | EncounterSyncResult
)


def refreshGameNamesSafely(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]],
) -> GameNamesOutcome:
    """名前を取り直す。失敗しても例外にせず、理由を結果に入れて返す。

    ただし、認証エラーとレート制限は、このあとの同期も失敗するので、そのまま送出する。
    """
    try:
        result = refreshGameNames(client, conn, session_factory=session_factory)
    # 括弧なしで複数の例外を書く形(3.14 以降。ruff format がこうする)。どちらかなら送出し直す
    except ApiAuthError, ApiRateLimitError:
        raise
    except (ApiError, GameNamesError) as error:
        return GameNamesOutcome(None, countSavedNames(conn), str(error))
    return GameNamesOutcome(result.status, result.counts, tactical_error=result.tactical_error)


def syncAll(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    my_nickname: str,
    target_modes: Iterable[int],
    full: bool,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]] = requests.Session,
    should_cancel: Callable[[], bool] = lambda: False,
    on_event: Callable[[SyncEvent], None] | None = None,
) -> SyncAllResult:
    """名前の確認、自分の試合一覧の同期、試合詳細の取得を続けて行う。

    full が True なら自分の試合一覧を全体で読み直し(同期)、False なら差分だけを読む
    (最新の情報を取得)。

    キャンセルは、手順の合間と、各手順の区切り(ページや試合の合間)で受け付ける。
    API のエラー(名前の取得で起きた、認証エラーとレート制限以外のものを除く)と
    MyNicknameNotFoundError は、そのまま送出する。それまでに保存した分は残る。
    """
    modes = list(target_modes)
    names: GameNamesOutcome | None = None
    my_games: MyGamesSyncResult | None = None
    encounters: EncounterSyncResult | None = None

    def emit(event: SyncEvent) -> None:
        if on_event is not None:
            on_event(event)

    def finish(cancelled: bool) -> SyncAllResult:
        logger.info("同期をキャンセルしました" if cancelled else "同期を終えました")
        return SyncAllResult(names, my_games, encounters, cancelled)

    logger.info("同期を始めます: %s、対象モード %s", "全体" if full else "差分", modes)
    if should_cancel():
        return finish(True)
    emit(
        SyncStepStarted(STEP_GAME_NAMES, STEP_COUNT, "名前(キャラクター、アイテムなど)を確認します")
    )
    names = refreshGameNamesSafely(client, conn, session_factory=session_factory)
    logger.log(logging.WARNING if names.has_warning else logging.INFO, "%s", names.describe())
    emit(names)

    if should_cancel():
        return finish(True)
    emit(SyncStepStarted(STEP_MY_GAMES, STEP_COUNT, describeMyGamesStep(full)))
    my_games = syncMyGames(
        client, conn, my_nickname, full=full, should_cancel=should_cancel, on_progress=emit
    )
    logger.info(
        "自分の試合一覧: %d ページ、新規 %d 件、成績を埋めた試合 %d 件、読めなかった試合 %d 件",
        my_games.pages_read,
        len(my_games.new_game_ids),
        my_games.stats_filled,
        my_games.unreadable_count,
    )
    emit(my_games)

    if my_games.cancelled or should_cancel():
        return finish(True)
    emit(SyncStepStarted(STEP_ENCOUNTERS, STEP_COUNT, f"試合詳細を取得します(対象モード: {modes})"))
    encounters = syncEncounters(
        client,
        conn,
        target_modes=modes,
        full=full,
        should_cancel=should_cancel,
        on_progress=emit,
    )
    logger.info(
        "試合詳細: 対象 %d 件、確定 %d 件、保留 %d 件、失敗 %d 件、読めなかった参加者 延べ %d 人",
        encounters.total,
        encounters.completed,
        encounters.pending,
        encounters.failed,
        encounters.unreadable_count,
    )
    emit(encounters)
    return finish(encounters.cancelled)


def describeMyGamesStep(full: bool) -> str:
    """手順2の見出し。"""
    if full:
        return f"自分の試合一覧を、直近{API_HISTORY_DAYS}日分すべて読み直します"
    return "自分の試合一覧の、新しい分を取得します"


def describeUnreadable(games: int, participants: int) -> str | None:
    """形が想定と違って読めなかった行があることを知らせる文。なければ None(CLI と GUI で共通)。"""
    parts = []
    if games:
        parts.append(f"試合 {games} 件")
    if participants:
        parts.append(f"参加者 延べ {participants} 人")
    if not parts:
        return None
    return (
        f"{'と、'.join(parts)}は、応答の形が想定外で読めませんでした"
        "(アプリの更新で読めることがあります)"
    )


# 利用者が直せるか、時間をおけば直るエラー。これ以外は、アプリの不具合とみなす
EXPECTED_ERRORS = (
    ApiError,
    MyNicknameNotFoundError,
    ConfigError,
    ApiKeyNotFoundError,
    SyncLockedError,
    SchemaVersionError,
    DbUpgradeError,
)


def logStoppedError(error: BaseException) -> None:
    """処理を止めたエラーを、種類と起きた場所が分かるようにログに書く。"""
    if isinstance(error, EXPECTED_ERRORS):
        logger.warning("処理を中断しました", exc_info=error)
    else:
        logger.error("想定外のエラーで止まりました", exc_info=error)


def describeSyncError(error: Exception) -> str:
    """同期を止めた例外を、画面や端末に出す文に直す(CLI と GUI で同じ文面にする)。

    APIキーの値は、どの例外のメッセージにも入らない(client.py と config.py で出さない)。
    """
    if isinstance(error, EXPECTED_ERRORS) and not isinstance(error, ApiError):
        return str(error)
    if isinstance(error, ApiAuthError):
        return f"認証エラー: {error}"
    if isinstance(error, ApiRateLimitError):
        return f"レート制限: {error}。時間をおいて再実行してください"
    if isinstance(error, ApiError):
        return f"API エラー: {error}。保存済みの分は残っています"
    return describeUnexpectedError(error)


def describeUnexpectedError(error: BaseException) -> str:
    """想定外のエラーを、種類と内容だけの短い文にする(画面の状態の欄に出す)。"""
    return f"予期しないエラー({type(error).__name__}): {error}"
