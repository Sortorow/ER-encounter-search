"""方式A: 試合詳細を取得し、同じ試合にいた参加者を保存する。docs/PLAN.md 4.2節。

自分の試合一覧の同期(手順1、my_games_sync)は、呼び出し側(CLI の sync、GUI)で先に行う。
この関数は手順2〜5(詳細の取得と保存)を行う。

- 対象は、モードが target_modes に含まれ、詳細がまだないか保留中、または失敗回数が上限未満の試合。
  古い順に1試合ずつ処理する。
- 1位のチームがいなければ進行中とみなし、参加者を保存せずに保留(pending)にする。
  ただし、試合開始から24時間を過ぎていれば、その時点の行で確定(complete)させる。
- エラーは、その試合だけの問題(failed にして次へ)と、同期全体の問題(止める)に分ける。
"""

import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiNotFoundError, ApiResponseError
from er_encounter_search.api.models import UserGameRow
from er_encounter_search.core.normalize import normalizeNickname
from er_encounter_search.store import repo
from er_encounter_search.store.db import transaction
from er_encounter_search.time_util import nowDatetime

DETAIL_MAX_ATTEMPTS = 3
PENDING_FALLBACK = timedelta(hours=24)

RELATION_ALLY = "ally"
RELATION_ENEMY = "enemy"


class MyRowNotFoundError(Exception):
    """試合詳細に、自分の行(当時の自分のニックネームの行)がない。"""


@dataclass(frozen=True)
class EncounterProgress:
    """1試合処理するごとに通知する進捗。"""

    done: int
    total: int
    game_id: int
    outcome: str  # repo.DETAIL_COMPLETE、DETAIL_PENDING、DETAIL_FAILED のどれか


@dataclass(frozen=True)
class EncounterSyncResult:
    total: int  # 対象の試合の数
    completed: int
    pending: int
    failed: int
    cancelled: bool


def buildEncounters(
    target: repo.DetailTarget, rows: Iterable[UserGameRow]
) -> list[repo.EncounterRow]:
    """試合詳細の行から、自分を除いた参加者の行を作る。

    同じニックネームの行が複数あれば、最初の行だけを使う。bot の行も同じように扱う。
    """
    encounters: list[repo.EncounterRow] = []
    seen: set[str] = set()
    for row in rows:
        if row.nickname == target.my_nickname or row.nickname in seen:
            continue
        seen.add(row.nickname)
        relation = RELATION_ALLY if row.team_number == target.my_team_number else RELATION_ENEMY
        encounters.append(
            repo.EncounterRow(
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
    target: repo.DetailTarget,
    rows: list[UserGameRow],
    now: datetime,
) -> str:
    """1試合分の行を保存し、新しい detail_status を返す。"""
    if not any(row.nickname == target.my_nickname for row in rows):
        raise MyRowNotFoundError(f"試合 {target.game_id} に自分の行がありません")

    elapsed = now - datetime.fromisoformat(target.start_dtm)
    if not _isFinished(rows) and elapsed < PENDING_FALLBACK:
        # 進行中: 参加者は保存せず、次回の同期で取り直す
        with transaction(conn):
            repo.setDetailStatus(conn, target.game_id, repo.DETAIL_PENDING)
        return repo.DETAIL_PENDING

    with transaction(conn):
        repo.replaceEncounters(conn, target.game_id, buildEncounters(target, rows))
        repo.setDetailStatus(conn, target.game_id, repo.DETAIL_COMPLETE)
    return repo.DETAIL_COMPLETE


def syncEncounters(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    target_modes: Iterable[int],
    should_cancel: Callable[[], bool] = lambda: False,
    on_progress: Callable[[EncounterProgress], None] | None = None,
    now: Callable[[], datetime] = nowDatetime,
) -> EncounterSyncResult:
    """対象の試合の詳細を1件ずつ取得し、参加者を保存する。

    キャンセルは試合の合間で受け付ける。中断しても、detail_status で続きから再開できる。
    ApiAuthError、ApiRateLimitError、その他の ApiError(5xx、通信エラー)は、その試合の状態を
    変えずにそのまま送出する(同期全体を止める)。
    """
    targets = repo.selectDetailTargets(conn, target_modes, DETAIL_MAX_ATTEMPTS)
    counts = {repo.DETAIL_COMPLETE: 0, repo.DETAIL_PENDING: 0, repo.DETAIL_FAILED: 0}

    def result(cancelled: bool) -> EncounterSyncResult:
        return EncounterSyncResult(
            total=len(targets),
            completed=counts[repo.DETAIL_COMPLETE],
            pending=counts[repo.DETAIL_PENDING],
            failed=counts[repo.DETAIL_FAILED],
            cancelled=cancelled,
        )

    for index, target in enumerate(targets):
        if should_cancel():
            return result(cancelled=True)
        try:
            rows = client.getGame(target.game_id)
            outcome = _processGame(conn, target, rows, now())
        except ApiNotFoundError, ApiResponseError, MyRowNotFoundError:
            # その試合だけの問題: 失敗として記録し、次の試合へ進む
            with transaction(conn):
                repo.markDetailFailed(conn, target.game_id)
            outcome = repo.DETAIL_FAILED
        counts[outcome] += 1
        if on_progress is not None:
            on_progress(EncounterProgress(index + 1, len(targets), target.game_id, outcome))

    return result(cancelled=False)
