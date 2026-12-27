"""自分の試合一覧の同期(方式A・B 共通)。docs/PLAN.md 2.3節。

読み方は2つある(画面のボタンと CLI のコマンドに対応する。PLAN.md 13章)。
- 差分(full=False。画面の「最新の情報を取得」、CLI の update と sync-my-games)
  - 停止条件は、一覧を今の読み方の版で最後まで読んだことがあるか(accounts の list_read_version)で
    切り替える。
    - あるとき: ページ内の全行が「保存済み」か「削除した範囲」なら止める
    - ないとき(初回、初回が中断された後、アプリの更新で版が上がった後): 最後のページまで読む
  - データを削除した範囲(accounts の deleted_before より前に始まった試合)は保存しない。
    削除した試合が、境目のページから戻ってこないようにするため。
- 全体(full=True。画面の「同期」、CLI の sync)
  - API が返す一覧(直近90日分)を最後まで読み、保存していない試合をすべて保存する。
    削除した範囲の試合も取り直す。最後まで読めたら deleted_before を消す。

自分の成績(PLAN_STATS.md 4.2節、4.3節):
- 新しい試合を保存するときに、その行の成績(own_stats)も account_game_stats に保存する。
- すでにある試合で、成績がまだないものと、古い許可リストの版で保存したものにも、成績を埋める。
- 差分でも、成績を埋めた試合があるページでは止まらない。

読めない行(API の仕様変更への備え。docs/PLAN_REFACTORING.md の R1):
- 形が想定と違う行は飛ばし、数を結果に入れる。新しいモードの試合が1つあるだけで、ほかの試合まで
  取れなくならないようにするため。1行も読めないページも飛ばして、次のページに進む。
- 最初から1行も読めないまま MAX_UNREADABLE_PAGES ページ続いたら、仕様の変更とみなして止める。
- 飛ばした試合は、アプリの更新で PARSER_VERSION が上がると、一覧を最後まで読み直して保存する。
"""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from er_encounter_search.api import models, own_stats
from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiResponseError
from er_encounter_search.api.models import UserGameRow
from er_encounter_search.store import account_repo, game_repo, meta_repo
from er_encounter_search.store.account_repo import Account
from er_encounter_search.store.db import transaction
from er_encounter_search.time_util import nowIso

# 1行も読めないページが最初からこれだけ続いたら、API の仕様が変わったとみなして止める
MAX_UNREADABLE_PAGES = 3

logger = logging.getLogger(__name__)


class MyNicknameNotFoundError(Exception):
    """自分のアカウントのニックネームで userId を取得できない。"""

    def __init__(self, nickname: str):
        super().__init__(
            f"ニックネーム {nickname!r} が見つかりません。"
            "ニックネームが変わっていないか確認してください(メンテナンス中の可能性もあります)"
        )
        self.nickname = nickname


@dataclass(frozen=True)
class MyGamesProgress:
    """1ページ処理するごとに通知する進捗。"""

    pages_read: int
    rows_read: int
    new_count: int
    # 成績を後から埋めた、すでにある試合の数(新しい試合の成績は含まない)
    stats_filled: int = 0


@dataclass(frozen=True)
class MyGamesSyncResult:
    new_game_ids: list[int]
    pages_read: int
    cancelled: bool
    backfill_done: bool  # 一覧を、今の読み方の版で最後まで読み終えているか
    # 削除した範囲にあったので保存しなかった試合の数(差分のとき)
    skipped_deleted: int = 0
    # 削除した範囲から取り直した試合の数(全体のとき。new_game_ids に含まれる)
    restored_count: int = 0
    # 成績を後から埋めた、すでにある試合の数(新しい試合の成績は含まない)
    stats_filled: int = 0
    # 形が想定と違って読めなかった(保存していない)試合の数
    unreadable_count: int = 0


@dataclass
class _Totals:
    """読みながら足していく数。"""

    new_game_ids: list[int] = field(default_factory=list)
    pages_read: int = 0
    rows_read: int = 0
    skipped_deleted: int = 0
    restored_count: int = 0
    stats_filled: int = 0
    unreadable_count: int = 0

    def toProgress(self) -> MyGamesProgress:
        return MyGamesProgress(
            self.pages_read, self.rows_read, len(self.new_game_ids), self.stats_filled
        )

    def toResult(self, *, cancelled: bool, backfill_done: bool) -> MyGamesSyncResult:
        return MyGamesSyncResult(
            new_game_ids=self.new_game_ids,
            pages_read=self.pages_read,
            cancelled=cancelled,
            backfill_done=backfill_done,
            skipped_deleted=self.skipped_deleted,
            restored_count=self.restored_count,
            stats_filled=self.stats_filled,
            unreadable_count=self.unreadable_count,
        )


@dataclass(frozen=True)
class _PagePlan:
    """1ページの行のうち、何をするか。"""

    new_rows: list[UserGameRow]  # 保存する新しい試合
    fill_rows: list[UserGameRow]  # すでにある試合で、成績を埋めるもの
    deleted_count: int  # 保存していない試合のうち、削除した範囲にあるものの数

    @property
    def has_work(self) -> bool:
        return bool(self.new_rows or self.fill_rows)


def _isBefore(start_dtm: str, boundary: datetime | None) -> bool:
    return boundary is not None and datetime.fromisoformat(start_dtm) < boundary


def _readVersion() -> str:
    """一覧の読み方の版。行の読み方と、成績の許可リストのどちらが変わっても変わる。"""
    return f"{models.PARSER_VERSION}.{own_stats.OWN_STATS_KEYS_VERSION}"


def _planPage(
    conn: sqlite3.Connection,
    rows: list[UserGameRow],
    *,
    account_id: int,
    full: bool,
    deleted_before: datetime | None,
) -> _PagePlan:
    """1ページの行を、保存する前の DB と比べて分ける。"""
    page_ids = {row.game_id for row in rows}
    existing_ids = game_repo.findExistingGameIds(conn, page_ids, account_id=account_id)
    current_stats_ids = game_repo.findGameIdsWithCurrentStats(conn, page_ids, account_id=account_id)
    unknown_rows = [row for row in rows if row.game_id not in existing_ids]
    kept_rows = [row for row in unknown_rows if not _isBefore(row.start_dtm, deleted_before)]
    return _PagePlan(
        new_rows=unknown_rows if full else kept_rows,
        fill_rows=[
            row
            for row in rows
            if row.game_id in existing_ids
            and row.game_id not in current_stats_ids
            and row.own_stats is not None
        ],
        deleted_count=len(unknown_rows) - len(kept_rows),
    )


def findUserId(client: ErApiClient, account: Account) -> str:
    """アカウントの一時的な userId を取得する。見つからなければ MyNicknameNotFoundError。

    DB に保存してはいけない。account は、名前のあるもの。
    """
    if account.nickname is None:
        raise ValueError("名前のないアカウントは同期できません")
    user_id = client.getUserId(account.nickname)
    if user_id is None:
        raise MyNicknameNotFoundError(account.nickname)
    return user_id


def syncMyGames(
    client: ErApiClient,
    conn: sqlite3.Connection,
    account: Account,
    *,
    user_id: str | None = None,
    full: bool = False,
    should_cancel: Callable[[], bool] = lambda: False,
    on_progress: Callable[[MyGamesProgress], None] | None = None,
    now: Callable[[], str] = nowIso,
) -> MyGamesSyncResult:
    """1つのアカウントの試合一覧を取得し、新しい試合を保存する。account は、名前のあるもの。

    user_id は、もう取得してあるとき(findUserId)に渡す。なければ、ここで取得する。
    full が True なら最後のページまで読み、削除した範囲の試合も取り直す(モジュールの説明を参照)。
    キャンセルはページの合間で受け付ける。中断しても、そのページまでの行は保存されている。
    API のエラーはそのまま送出する(それまでに保存したページは残る)。
    """
    account_id = account.account_id
    if user_id is None:
        user_id = findUserId(client, account)

    read_version = _readVersion()
    backfill_done = account.list_read_version == read_version
    deleted_before = (
        datetime.fromisoformat(account.deleted_before)
        if account.deleted_before is not None
        else None
    )
    read_to_end = full or not backfill_done
    totals = _Totals()
    first_error: str | None = None

    def raiseIfNothingIsReadable(min_pages: int) -> None:
        if totals.unreadable_count and not totals.rows_read and totals.pages_read >= min_pages:
            raise ApiResponseError(
                f"自分の試合一覧を1行も読めませんでした({first_error})。"
                "API の仕様が変わった可能性があります"
            )

    for page in client.iterUserGames(user_id):
        totals.pages_read += 1
        totals.rows_read += len(page.rows)
        totals.unreadable_count += page.skipped
        first_error = first_error or page.first_error
        if page.skipped:
            logger.warning(
                "試合一覧の %d ページ目で、%d 件を読めませんでした: %s",
                totals.pages_read,
                page.skipped,
                page.first_error,
            )
        plan = _planPage(
            conn, page.rows, account_id=account_id, full=full, deleted_before=deleted_before
        )
        if full:
            totals.restored_count += plan.deleted_count
        else:
            totals.skipped_deleted += plan.deleted_count
        fetched_at = now()
        with transaction(conn):
            totals.new_game_ids.extend(
                game_repo.insertMyGames(conn, plan.new_rows, fetched_at, account_id=account_id)
            )
            game_repo.saveMyGameStats(conn, plan.new_rows, fetched_at, account_id=account_id)
            totals.stats_filled += game_repo.saveMyGameStats(
                conn, plan.fill_rows, fetched_at, account_id=account_id
            )
            meta_repo.recordUnknownFields(conn, page.unknown_fields)

        if on_progress is not None:
            on_progress(totals.toProgress())
        raiseIfNothingIsReadable(MAX_UNREADABLE_PAGES)

        # 差分では、新しい試合も、成績を埋めた試合もないページに来たら止める。
        # 1行も読めなかったページでは、保存済みかどうか分からないので止めない
        if not read_to_end and page.rows and not plan.has_work:
            break
        if should_cancel():
            return totals.toResult(cancelled=True, backfill_done=backfill_done)

    raiseIfNothingIsReadable(1)
    with transaction(conn):
        if read_to_end:
            # ここに来るのは最後のページまで読み切ったときだけ
            account_repo.setAccountValue(
                conn, "list_read_version", read_version, account_id=account_id
            )
            backfill_done = True
        if full:
            # API が返す分はすべて取り直したので、削除した範囲の記録は要らない
            account_repo.setAccountValue(conn, "deleted_before", None, account_id=account_id)
        account_repo.setAccountValue(conn, "last_sync_at", now(), account_id=account_id)
    return totals.toResult(cancelled=False, backfill_done=backfill_done)
