"""試合の履歴の、参加者の状態と並べ方。docs/PLAN_STATS.md 3.1節。

- 試合の一覧は、store/game_repo.py の listMyGames(絞り込みは GameFilter)。
- 参加者は、自分とほかの参加者を合わせ、順位の順に並べる。
  同じチームは同じ順位なので、チームがまとまって並ぶ。チームの番号は並べ替えにだけ使う。
- bot は除かない(試合の全体を見る画面のため)。行に bot の印を付ける。
"""

import sqlite3
from collections.abc import Collection

from er_encounter_search.domain import RELATION_ALLY, RELATION_ENEMY, RELATION_SELF
from er_encounter_search.store import game_repo, participant_repo
from er_encounter_search.store.game_repo import GameListItem
from er_encounter_search.store.participant_repo import Participant

# 参加者の状態(一覧の「参加者」の列に出す区分)
STATUS_COMPLETE = "complete"  # 取得済み
STATUS_NONE = "none"  # 未取得(次の同期で取得する)
STATUS_NOT_TARGET = "not_target"  # 対象外(対象モードではないので取得しない)
STATUS_PENDING = "pending"  # 進行中だったので保留
STATUS_FAILED = "failed"  # 取得に失敗

# 同じ順位(同じチーム)の中の並び: 自分、味方、敵の順
_RELATION_ORDER = {RELATION_SELF: 0, RELATION_ALLY: 1, RELATION_ENEMY: 2}


def participantStatus(game: GameListItem, target_modes: Collection[int]) -> str:
    """参加者の状態の区分(STATUS_...)を返す。

    未取得の試合は、対象モードなら次の同期で取得する(STATUS_NONE)。対象モードでなければ
    取得しない(STATUS_NOT_TARGET)。取得済みの試合は、対象モードから外しても取得済みのまま。
    """
    status = game.detail_status
    if status == game_repo.DETAIL_COMPLETE:
        return STATUS_COMPLETE
    if status == game_repo.DETAIL_PENDING:
        return STATUS_PENDING
    if status == game_repo.DETAIL_FAILED:
        return STATUS_FAILED
    return STATUS_NONE if game.matching_mode in target_modes else STATUS_NOT_TARGET


def participantOrder(participant: Participant) -> tuple[bool, int, int, int, str]:
    """参加者を並べるときに比べる値。"""
    # 順位がない行は最後。同じ順位の中は、自分、味方、敵の順。順位がない敵は、チームごとにまとめる
    return (
        participant.game_rank is None,
        participant.game_rank or 0,
        _RELATION_ORDER[participant.relation],
        participant.team_number or 0,
        participant.nickname,
    )


def listParticipants(
    conn: sqlite3.Connection, game_id: int, *, account_id: int
) -> list[Participant]:
    """そのアカウントから見た、その試合の参加者全員(自分を含む)を、順位の順に返す。

    参加者を取得していない試合では、自分の行だけになる。
    試合がなければ空のリスト。
    """
    participants = participant_repo.loadParticipants(conn, game_id, account_id=account_id)
    return sorted(participants, key=participantOrder)
