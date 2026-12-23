"""方式A: 試合詳細を取得し、同じ試合にいた参加者を保存する。docs/PLAN.md 4.2節。

自分の試合一覧の同期(手順1、my_games_sync)は、呼び出し側(CLI の sync、GUI)で先に行う。
この関数は手順2〜5(詳細の取得と保存)を行う。

- 対象は、モードが target_modes に含まれ、詳細がまだないか保留中、または失敗回数が上限未満の試合。
  古い順に1試合ずつ処理する。
- 1位のチームがいなければ進行中とみなし、参加者を保存せずに保留(pending)にする。
  ただし、試合開始から24時間を過ぎていれば、その時点の行で確定(complete)させる。
- エラーは、その試合だけの問題(failed にして次へ)と、同期全体の問題(止める)に分ける。

API の仕様変更への備え(docs/PLAN_REFACTORING.md の R1):
- 参加者の1行を読めなければ、その行だけを飛ばして取得済みにし、数を結果に入れる。
- 形の問題(試合の全部の行を読めない、自分の行がない)が MAX_SHAPE_FAILURES 件続いたら、最も新しい
  試合を1件試す。それも形の問題で失敗したら、仕様の変更とみなして同期を止める。どの試合の失敗回数も
  増やさない(全部の試合を、3回の同期であきらめてしまわないため)。新しい試合を読めれば、続いた
  失敗は古い試合だけの問題なので、失敗として記録して続ける。
- 取得をあきらめた試合は、全体の同期(full=True)と、PARSER_VERSION が上がった後の同期で取り直す。
  参加者の一部を読めなかった試合は、PARSER_VERSION が上がった後の同期でだけ取り直す。
"""

import logging
import sqlite3
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from er_encounter_search.api import models
from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiNotFoundError, ApiResponseError
from er_encounter_search.api.models import GameRows, UserGameRow
from er_encounter_search.app_log import describeError
from er_encounter_search.core.normalize import normalizeNickname
from er_encounter_search.domain import RELATION_ALLY, RELATION_ENEMY
from er_encounter_search.store import game_repo, meta_repo, participant_repo
from er_encounter_search.store.db import transaction
from er_encounter_search.time_util import nowDatetime

DETAIL_MAX_ATTEMPTS = 3
# 形の問題での失敗がこれだけ続いたら、API の仕様が変わったかを確かめる
MAX_SHAPE_FAILURES = 5
PENDING_FALLBACK = timedelta(hours=24)

logger = logging.getLogger(__name__)


class MyRowNotFoundError(Exception):
    """試合詳細に、自分の行(当時の自分のニックネームの行)がない。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


@dataclass(frozen=True)
class EncounterProgress:
    """1試合処理するごとに通知する進捗。"""

    done: int
    total: int
    game_id: int
    outcome: str  # game_repo.DETAIL_COMPLETE、DETAIL_PENDING、DETAIL_FAILED のどれか


@dataclass(frozen=True)
class EncounterSyncResult:
    total: int  # 対象の試合の数
    completed: int
    pending: int
    failed: int
    cancelled: bool
    # 形が想定と違って読めなかった(保存していない)参加者の延べ人数
    unreadable_count: int = 0


def buildEncounters(
    target: game_repo.DetailTarget, rows: Iterable[UserGameRow]
) -> list[participant_repo.EncounterRow]:
    """試合詳細の行から、自分を除いた参加者の行を作る。

    同じニックネームの行が複数あれば、最初の行だけを使う。bot の行も同じように扱う。
    """
    encounters: list[participant_repo.EncounterRow] = []
    seen: set[str] = set()
    for row in rows:
        if row.nickname == target.my_nickname or row.nickname in seen:
            continue
        seen.add(row.nickname)
        relation = RELATION_ALLY if row.team_number == target.my_team_number else RELATION_ENEMY
        encounters.append(
            participant_repo.EncounterRow(
                game_id=target.game_id,
                nickname=row.nickname,
                nickname_norm=normalizeNickname(row.nickname),
                relation=relation,
                team_number=row.team_number,
                character_num=row.character_num,
                game_rank=row.game_rank,
                pre_made=row.pre_made,
                give_up=row.give_up,
                ml_bot=row.ml_bot,
                is_ml_bot=row.is_ml_bot,
                bot_level=row.bot_level,
            )
        )
    return encounters


def _isFinished(rows: Iterable[UserGameRow]) -> bool:
    """1位のチーム(gameRank == 1 の行)があれば、試合は終わっている。"""
    return any(row.game_rank == 1 for row in rows)


def _processGame(
    conn: sqlite3.Connection,
    target: game_repo.DetailTarget,
    game_rows: GameRows,
    now: datetime,
) -> str:
    """1試合分の行を保存し、新しい detail_status を返す。"""
    rows = game_rows.rows
    if not any(row.nickname == target.my_nickname for row in rows):
        raise MyRowNotFoundError(f"試合 {target.game_id} に自分の行がありません")

    elapsed = now - datetime.fromisoformat(target.start_dtm)
    if not _isFinished(rows) and elapsed < PENDING_FALLBACK:
        # 進行中: 参加者は保存せず、次回の同期で取り直す
        with transaction(conn):
            game_repo.setDetailStatus(conn, target.game_id, game_repo.DETAIL_PENDING)
        return game_repo.DETAIL_PENDING

    with transaction(conn):
        participant_repo.replaceEncounters(conn, target.game_id, buildEncounters(target, rows))
        game_repo.setDetailComplete(conn, target.game_id, partial=game_rows.skipped > 0)
    return game_repo.DETAIL_COMPLETE


def _recordFailures(conn: sqlite3.Connection, targets: Iterable[game_repo.DetailTarget]) -> None:
    """失敗を記録する。取得済みの試合の取り直しに失敗したときは、前に保存した参加者を使い続ける。"""
    failed_ids = [target.game_id for target in targets if not target.is_partial]
    if not failed_ids:
        return
    with transaction(conn):
        for game_id in failed_ids:
            game_repo.markDetailFailed(conn, game_id)


def syncEncounters(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    target_modes: Iterable[int],
    full: bool = False,
    should_cancel: Callable[[], bool] = lambda: False,
    on_progress: Callable[[EncounterProgress], None] | None = None,
    now: Callable[[], datetime] = nowDatetime,
) -> EncounterSyncResult:
    """対象の試合の詳細を1件ずつ取得し、参加者を保存する。

    full が True なら、取得をあきらめた試合も取り直す(モジュールの説明を参照)。
    キャンセルは試合の合間で受け付ける。中断しても、detail_status で続きから再開できる。
    ApiAuthError、ApiRateLimitError、その他の ApiError(5xx、通信エラー)は、その試合の状態を
    変えずにそのまま送出する(同期全体を止める)。仕様の変更とみなしたときは ApiResponseError を
    送出する。
    """
    read_version = str(models.PARSER_VERSION)
    version_changed = meta_repo.getMeta(conn, meta_repo.META_DETAIL_READ_VERSION) != read_version
    if full or version_changed:
        game_repo.resetDetailFailures(conn)
    targets = deque(
        game_repo.selectDetailTargets(
            conn, target_modes, DETAIL_MAX_ATTEMPTS, include_partial=version_changed
        )
    )
    total = len(targets)
    counts = {game_repo.DETAIL_COMPLETE: 0, game_repo.DETAIL_PENDING: 0, game_repo.DETAIL_FAILED: 0}
    unreadable_count = 0
    # 形の問題で、続けて失敗した試合。仕様の変更ではないと分かるまで、失敗を記録しない
    suspects: list[game_repo.DetailTarget] = []

    def finish(cancelled: bool) -> EncounterSyncResult:
        # 仕様の変更かを確かめる前にキャンセルされたら、記録しない(次の同期で確かめる)
        if len(suspects) < MAX_SHAPE_FAILURES:
            _recordFailures(conn, suspects)
        return EncounterSyncResult(
            total=total,
            completed=counts[game_repo.DETAIL_COMPLETE],
            pending=counts[game_repo.DETAIL_PENDING],
            failed=counts[game_repo.DETAIL_FAILED],
            cancelled=cancelled,
            unreadable_count=unreadable_count,
        )

    last_error: Exception | None = None
    while targets:
        if should_cancel():
            return finish(cancelled=True)
        # 失敗が続いているときは、最も新しい試合で、仕様の変更かどうかを確かめる
        is_probe = len(suspects) >= MAX_SHAPE_FAILURES
        target = targets.pop() if is_probe else targets.popleft()
        try:
            game_rows = client.getGame(target.game_id)
            outcome = _processGame(conn, target, game_rows, now())
        except ApiNotFoundError:
            logger.warning("試合 %d の詳細がありません(404)", target.game_id)
            _recordFailures(conn, [target])
            outcome = game_repo.DETAIL_FAILED
        except (ApiResponseError, MyRowNotFoundError) as error:
            logger.warning(
                "試合 %d の詳細を読めませんでした: %s", target.game_id, describeError(error)
            )
            suspects.append(target)
            last_error = error
            outcome = game_repo.DETAIL_FAILED
            if is_probe:
                break
        else:
            if game_rows.skipped:
                logger.warning(
                    "試合 %d の参加者 %d 人を読めませんでした: %s",
                    target.game_id,
                    game_rows.skipped,
                    game_rows.first_error,
                )
            unreadable_count += game_rows.skipped
            _recordFailures(conn, suspects)
            suspects.clear()
        counts[outcome] += 1
        if on_progress is not None:
            on_progress(EncounterProgress(sum(counts.values()), total, target.game_id, outcome))

    if len(suspects) >= MAX_SHAPE_FAILURES:
        raise ApiResponseError(
            f"試合詳細を {len(suspects)} 件続けて読めませんでした({last_error})。"
            "API の仕様が変わった可能性があるので、取得をやめました"
        )
    if version_changed:
        meta_repo.setMeta(conn, meta_repo.META_DETAIL_READ_VERSION, read_version)
    return finish(cancelled=False)
