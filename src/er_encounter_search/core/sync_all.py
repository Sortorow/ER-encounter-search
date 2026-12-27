"""方式A の同期の手順(CLI の sync と GUI で共通)。docs/PLAN.md 4.2節。

すべてのアカウントを同期する。使っていないアカウントの試合が、90日を過ぎて取れなくなるのを防ぐため。

1. 名前(キャラクター、アイテムなど)とシーズンの期間の確認
   どちらも表示のためだけに使うので、取得に失敗しても警告して続ける。
   ただし、認証エラーとレート制限は、このあとの手順も失敗するので止める。
2. 自分の試合一覧の同期を、アカウントごとに順番に行う(full で、全体を読み直すか、
   差分だけを読むかを選ぶ。my_games_sync.py)
   - 全体: 画面の「同期」、CLI の sync。削除した範囲の試合も取り直す
   - 差分: 画面の「最新の情報を取得」、CLI の update。削除した範囲の試合は取り直さない
   名前が見つからないアカウントは飛ばし、残りを続ける。1つも見つからなければ止める
   一覧を読んだすぐ後に、そのアカウントの今の順位を記録する(rank_records.py)。過去の順位は後から
   分からないので、手順3を途中で中断しても残るようにするため。失敗しても、警告して続ける
   続けて、終わったシーズンの最後の順位も、まだ記録していなければ記録する(シーズンごとに1回だけ)
3. 試合詳細の取得(すべてのアカウントの試合をまとめて、古い順に。同じ試合は1回だけ取得する)

名前を最初にするのは、時間のかかる試合詳細の取得を途中で中断しても、
名前は取得済みにしておくため(通信はふだん1回で、すぐ終わる)。

進捗は on_event に、次の型の値で通知する。
- SyncStepStarted: 各手順の開始
- GameNamesOutcome、SeasonsFailed: 手順1の、名前の結果と、シーズンの期間を取得できなかったこと
- AccountSyncStarted: 手順2で、次のアカウントを始めた
- MyGamesProgress、MyGamesSyncResult: そのアカウントの、手順2の進捗と結果
- RankOutcome: そのアカウントの、順位の記録の結果(今の順位と、終わったシーズンの最後の順位)
- AccountNotFound: そのアカウントの名前が見つからなかった
- EncounterProgress、EncounterSyncResult: 手順3の進捗と結果
"""

import logging
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime

import requests

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiAuthError, ApiError, ApiRateLimitError
from er_encounter_search.config import ApiKeyNotFoundError, ConfigError
from er_encounter_search.core.accounts import AccountError, listNamedAccounts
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
    findUserId,
    syncMyGames,
)
from er_encounter_search.core.rank_records import (
    RANK_FAILED,
    RankOutcome,
    listSeasonsToFinish,
    recordFinalRank,
    recordRank,
)
from er_encounter_search.core.seasons import SeasonsError, refreshSeasons
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.store import name_repo
from er_encounter_search.store.db import DbUpgradeError, SchemaVersionError
from er_encounter_search.store.sync_lock import SyncLockedError
from er_encounter_search.time_util import nowDatetime

STEP_COUNT = 3
STEP_GAME_NAMES = 1
STEP_MY_GAMES = 2
STEP_ENCOUNTERS = 3

logger = logging.getLogger(__name__)

NO_ACCOUNT_MESSAGE = (
    "自分のアカウントがありません。"
    "python -m er_encounter_search account --add <ニックネーム> で追加してください"
)


class NoAccountError(Exception):
    """同期するアカウントがない。"""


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
class SeasonsFailed:
    """手順1で、シーズンの期間を取得できなかった。"""

    error: str

    def describe(self) -> str:
        return (
            f"シーズンの期間を取得できませんでした({self.error})。前に取得した期間を使います。"
            "次の同期で取り直します"
        )


@dataclass(frozen=True)
class AccountSyncStarted:
    """手順2で、あるアカウントの同期を始めた。index は1始まり。"""

    index: int
    total: int
    account_id: int
    nickname: str


@dataclass(frozen=True)
class AccountNotFound:
    """そのアカウントの名前が見つからなかったので、飛ばした。"""

    nickname: str


@dataclass(frozen=True)
class SyncAllResult:
    """同期全体の結果。キャンセルで手前の手順で止まったときは、その先の結果は None か空。

    my_games: 試合一覧の結果。(アカウントの名前, 結果) を、同期した順に並べたもの。
    missing: 見つからなかったアカウントの名前。
    """

    names: GameNamesOutcome | None
    my_games: tuple[tuple[str, MyGamesSyncResult], ...]
    encounters: EncounterSyncResult | None
    cancelled: bool
    missing: tuple[str, ...] = field(default=())


type SyncEvent = (
    SyncStepStarted
    | GameNamesOutcome
    | SeasonsFailed
    | AccountSyncStarted
    | AccountNotFound
    | MyGamesProgress
    | MyGamesSyncResult
    | RankOutcome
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


def refreshSeasonsSafely(client: ErApiClient, conn: sqlite3.Connection) -> SeasonsFailed | None:
    """シーズンの期間を取り直す。失敗したら理由を返す(例外は refreshGameNamesSafely と同じ)。"""
    try:
        refreshSeasons(client, conn)
    except ApiAuthError, ApiRateLimitError:
        raise
    except (ApiError, SeasonsError) as error:
        return SeasonsFailed(str(error))
    return None


def syncAll(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    target_modes: Iterable[int],
    full: bool,
    session_factory: Callable[[], AbstractContextManager[DownloadSession]] = requests.Session,
    should_cancel: Callable[[], bool] = lambda: False,
    on_event: Callable[[SyncEvent], None] | None = None,
    now: Callable[[], datetime] = nowDatetime,
) -> SyncAllResult:
    """名前の確認、すべてのアカウントの試合一覧の同期、試合詳細の取得を続けて行う。

    full が True なら自分の試合一覧を全体で読み直し(同期)、False なら差分だけを読む
    (最新の情報を取得)。

    キャンセルは、手順の合間と、各手順の区切り(ページや試合の合間)で受け付ける。
    API のエラー(名前、シーズン、順位の取得で起きた、認証エラーとレート制限以外のものを除く)と
    MyNicknameNotFoundError(どのアカウントの名前も見つからないとき)は、そのまま送出する。
    それまでに保存した分は残る。アカウントが1つもなければ NoAccountError。
    """
    modes = list(target_modes)
    names: GameNamesOutcome | None = None
    my_games: list[tuple[str, MyGamesSyncResult]] = []
    missing: list[str] = []
    encounters: EncounterSyncResult | None = None

    def emit(event: SyncEvent) -> None:
        if on_event is not None:
            on_event(event)

    def reportRank(outcome: RankOutcome, index: int) -> None:
        logger.log(
            logging.WARNING if outcome.status == RANK_FAILED else logging.INFO,
            "アカウント %d/%d: %s",
            index,
            len(accounts),
            outcome.describe(),
        )
        emit(outcome)

    def finish(cancelled: bool) -> SyncAllResult:
        logger.info("同期をキャンセルしました" if cancelled else "同期を終えました")
        return SyncAllResult(names, tuple(my_games), encounters, cancelled, tuple(missing))

    accounts = listNamedAccounts(conn)
    if not accounts:
        raise NoAccountError(NO_ACCOUNT_MESSAGE)
    logger.info("同期を始めます: %s、対象モード %s", "全体" if full else "差分", modes)
    if should_cancel():
        return finish(True)
    emit(
        SyncStepStarted(
            STEP_GAME_NAMES, STEP_COUNT, "名前(キャラクター、アイテムなど)とシーズンを確認します"
        )
    )
    names = refreshGameNamesSafely(client, conn, session_factory=session_factory)
    logger.log(logging.WARNING if names.has_warning else logging.INFO, "%s", names.describe())
    emit(names)
    if should_cancel():
        return finish(True)
    seasons_failed = refreshSeasonsSafely(client, conn)
    if seasons_failed is not None:
        logger.warning("%s", seasons_failed.describe())
        emit(seasons_failed)

    if should_cancel():
        return finish(True)
    emit(SyncStepStarted(STEP_MY_GAMES, STEP_COUNT, describeMyGamesStep(full)))
    not_found: MyNicknameNotFoundError | None = None
    for index, account in enumerate(accounts, start=1):
        # 名前のあるアカウントだけを選んでいる
        nickname = account.nickname or ""
        emit(AccountSyncStarted(index, len(accounts), account.account_id, nickname))
        try:
            user_id = findUserId(client, account)
        except MyNicknameNotFoundError as error:
            # 名前はログに書かない
            logger.warning("アカウント %d/%d: 名前が見つかりません", index, len(accounts))
            not_found = error
            missing.append(nickname)
            emit(AccountNotFound(nickname))
            continue
        result = syncMyGames(
            client,
            conn,
            account,
            user_id=user_id,
            full=full,
            should_cancel=should_cancel,
            on_progress=emit,
        )
        my_games.append((nickname, result))
        logger.info(
            "アカウント %d/%d の試合一覧: %d ページ、新規 %d 件、成績を埋めた試合 %d 件、"
            "読めなかった試合 %d 件",
            index,
            len(accounts),
            result.pages_read,
            len(result.new_game_ids),
            result.stats_filled,
            result.unreadable_count,
        )
        emit(result)
        if result.cancelled or should_cancel():
            return finish(True)
        rank = recordRank(
            client,
            conn,
            account_id=account.account_id,
            nickname=nickname,
            user_id=user_id,
            now=now,
        )
        reportRank(rank, index)
        if should_cancel():
            return finish(True)
        for season in listSeasonsToFinish(conn, account.account_id, now()):
            final_rank = recordFinalRank(
                client,
                conn,
                season,
                account_id=account.account_id,
                nickname=nickname,
                user_id=user_id,
            )
            reportRank(final_rank, index)
            if should_cancel():
                return finish(True)
    if not_found is not None and not my_games:
        raise not_found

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
    NoAccountError,
    AccountError,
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
