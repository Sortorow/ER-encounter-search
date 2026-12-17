"""自分の試合一覧の同期(方式A・B 共通)。docs/PLAN.md 2.3節。

読み方は2つある(画面のボタンと CLI のコマンドに対応する。PLAN.md 13章)。
- 差分(full=False。画面の「最新の情報を取得」、CLI の update と sync-my-games)
  - 停止条件は meta の my_games_backfill_done で切り替える。
    - 1 のとき: ページ内の全行が「保存済み」か「削除した範囲」なら止める
    - 1 でないとき(初回、または初回が中断された後): 最後のページまで読み、読み切ったら 1 にする
  - データを削除した範囲(meta の deleted_before より前に始まった試合)は保存しない。
    削除した試合が、境目のページから戻ってこないようにするため。
- 全体(full=True。画面の「同期」、CLI の sync)
  - API が返す一覧(直近90日分)を最後まで読み、保存していない試合をすべて保存する。
    削除した範囲の試合も取り直す。最後まで読めたら deleted_before を消す。

自分の成績(PLAN_STATS.md 4.2節、4.3節):
- 新しい試合を保存するときに、その行の成績(own_stats)も my_game_stats に保存する。
- すでにある試合で成績がまだないもの(成績を保存する前に取得した試合)にも、成績を埋める。
- 差分でも、成績を埋めた試合があるページでは止まらない。また、meta の own_stats_backfill_done が
  1 になるまで(成績を埋めるために一覧を最後まで読み切るまで)は、最後まで読む。途中でキャンセル
  しても、次の差分で続きを埋めるため。
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.models import UserGameRow
from er_encounter_search.store import repo
from er_encounter_search.store.db import transaction
from er_encounter_search.time_util import nowIso


class MyNicknameNotFoundError(Exception):
    """設定にある自分のニックネームで userId を取得できない。"""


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
    backfill_done: bool
    # 削除した範囲にあったので保存しなかった試合の数(差分のとき)
    skipped_deleted: int = 0
    # 削除した範囲から取り直した試合の数(全体のとき。new_game_ids に含まれる)
    restored_count: int = 0
    # 成績を後から埋めた、すでにある試合の数(新しい試合の成績は含まない)
    stats_filled: int = 0


def _isBefore(start_dtm: str, boundary: datetime | None) -> bool:
    return boundary is not None and datetime.fromisoformat(start_dtm) < boundary


def syncMyGames(
    client: ErApiClient,
    conn: sqlite3.Connection,
    my_nickname: str,
    *,
    full: bool = False,
    should_cancel: Callable[[], bool] = lambda: False,
    on_progress: Callable[[MyGamesProgress], None] | None = None,
    now: Callable[[], str] = nowIso,
) -> MyGamesSyncResult:
    """自分の試合一覧を取得し、新しい試合を my_games に保存する。

    full が True なら最後のページまで読み、削除した範囲の試合も取り直す(モジュールの説明を参照)。
    キャンセルはページの合間で受け付ける。中断しても、そのページまでの行は保存されている。
    API のエラーはそのまま送出する(それまでに保存したページは残る)。
    """
    user_id = client.getUserId(my_nickname)
    if user_id is None:
        raise MyNicknameNotFoundError(
            f"ニックネーム {my_nickname!r} が見つかりません。"
            "ニックネームが変わっていないか確認してください(メンテナンス中の可能性もあります)"
        )

    backfill_done = repo.getMeta(conn, repo.META_MY_GAMES_BACKFILL_DONE) == "1"
    stats_backfill_done = repo.getMeta(conn, repo.META_OWN_STATS_BACKFILL_DONE) == "1"
    deleted_before_text = repo.getMeta(conn, repo.META_DELETED_BEFORE)
    deleted_before = (
        datetime.fromisoformat(deleted_before_text) if deleted_before_text is not None else None
    )
    read_to_end = full or not backfill_done or not stats_backfill_done
    new_game_ids: list[int] = []
    skipped_deleted = 0
    restored_count = 0
    stats_filled = 0
    pages_read = 0
    rows_read = 0

    for page in client.iterUserGames(user_id):
        pages_read += 1
        rows_read += len(page)
        page_ids = {row.game_id for row in page}
        # 保存する前に、既存の行かどうかと、成績があるかを調べる(停止条件の判定に使う)
        existing_ids = repo.findExistingGameIds(conn, page_ids)
        ids_with_stats = repo.findGameIdsWithStats(conn, page_ids)
        unknown_rows = [row for row in page if row.game_id not in existing_ids]
        deleted_ids = {
            row.game_id for row in unknown_rows if _isBefore(row.start_dtm, deleted_before)
        }
        new_rows: list[UserGameRow]
        if full:
            new_rows = unknown_rows
            restored_count += len(deleted_ids)
        else:
            new_rows = [row for row in unknown_rows if row.game_id not in deleted_ids]
            skipped_deleted += len(deleted_ids)
        # すでにある試合で、成績がまだないもの
        fill_rows = [
            row
            for row in page
            if row.game_id in existing_ids
            and row.game_id not in ids_with_stats
            and row.own_stats is not None
        ]
        fetched_at = now()
        with transaction(conn):
            new_game_ids.extend(repo.insertMyGames(conn, new_rows, fetched_at=fetched_at))
            repo.insertMyGameStats(conn, new_rows, fetched_at=fetched_at)
            stats_filled += repo.insertMyGameStats(conn, fill_rows, fetched_at=fetched_at)

        if on_progress is not None:
            on_progress(MyGamesProgress(pages_read, rows_read, len(new_game_ids), stats_filled))

        # 差分では、新しい試合も、成績を埋めた試合もないページに来たら止める
        if not read_to_end and len(new_rows) == 0 and len(fill_rows) == 0:
            break
        if should_cancel():
            return MyGamesSyncResult(
                new_game_ids,
                pages_read,
                True,
                backfill_done,
                skipped_deleted,
                restored_count,
                stats_filled,
            )

    with transaction(conn):
        if read_to_end:
            # ここに来るのは最後のページまで読み切ったときだけ
            repo.setMeta(conn, repo.META_MY_GAMES_BACKFILL_DONE, "1")
            repo.setMeta(conn, repo.META_OWN_STATS_BACKFILL_DONE, "1")
            backfill_done = True
        if full:
            # API が返す分はすべて取り直したので、削除した範囲の記録は要らない
            repo.deleteMeta(conn, repo.META_DELETED_BEFORE)
        repo.setMeta(conn, repo.META_LAST_SYNC_AT, now())
    return MyGamesSyncResult(
        new_game_ids,
        pages_read,
        False,
        backfill_done,
        skipped_deleted,
        restored_count,
        stats_filled,
    )
