"""データの削除(方式A の A6。任意の機能)。docs/PLAN.md 13章。

- 消すのは、自分の試合一覧の行と、その試合の参加者(外部キーの ON DELETE CASCADE で一緒に消える)。
  順位の記録(rank_records)も、同じ範囲を消す。名前の辞書(キャラクター名など)、シーズンの期間、
  最終同期の日時、設定は残す。
- 範囲は「N 日より前の試合」か「すべての試合」。試合の開始日時で判定する。すべてのアカウントの試合が
  対象(1つのアカウントだけを消すのは、core/accounts.py の removeAccount)。
- 削除した範囲(この日時より前)を accounts の deleted_before に記録する。
  - 「最新の情報を取得」(差分)は、この範囲の試合を取り直さない。
  - 「同期」(全体)は、API が返す直近90日分を取り直し、最後まで読めたら記録を消す
    (core/my_games_sync.py)。90日より前の試合は、同期しても戻らない。
  - 削除はいつも「ある日時より前」なので、記録は日時1つで足りる(何度消したら、いちばん新しい日時)。
- 削除の後で DB を詰め直し(VACUUM)、WAL も空にする。SQLite は行を消しても、ファイルの中に
  元のデータが残るため。
- 形を新しくする前の DB の控え(store/db.py)があれば、一緒に消す。残すと、消したはずの名前が
  ディスクに残るため。
- 同期と同時には行わない。呼び出し側で同期のロック(store/sync_lock.py)を取る。
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.store import account_repo, game_repo, rank_repo
from er_encounter_search.store.db import compactDb, findBackup, transaction
from er_encounter_search.store.game_filter import GameFilter

# 画面の「N 日より前」の初期値
DEFAULT_OLDER_THAN_DAYS = 365


class DeletionRangeError(Exception):
    """削除の範囲の入力が不正。メッセージはそのまま画面や端末に出す。"""


@dataclass(frozen=True)
class DeletionRange:
    """削除する範囲。older_than_days が None なら、すべての試合。"""

    older_than_days: int | None

    def __post_init__(self) -> None:
        if self.older_than_days is not None and self.older_than_days < 1:
            raise DeletionRangeError("日数は1以上の整数で入力してください")

    def cutoff(self, now: datetime) -> datetime:
        """この日時より前に始まった試合を消す(すべてのときは now)。"""
        if self.older_than_days is None:
            return now
        return now - timedelta(days=self.older_than_days)

    def toFilter(self, now: datetime) -> GameFilter:
        until = None if self.older_than_days is None else _toIso(self.cutoff(now))
        return GameFilter(account_id=None, until=until)


@dataclass(frozen=True)
class DeletionSummary:
    """削除の対象(または削除した結果)の件数。"""

    deletion_range: DeletionRange
    cutoff: str  # オフセット付きの ISO 8601
    game_count: int
    encounter_count: int  # 参加者の延べ人数(bot を含む)
    player_count: int  # 異なるニックネームの数
    unrecoverable_count: int  # 直近90日より前の試合の数(同期しても戻らない)
    has_backup: bool = False  # 形を新しくする前の DB の控えがあるか(一緒に消す)
    rank_record_count: int = 0  # 順位の記録の数(同期しても戻らない)

    @property
    def is_empty(self) -> bool:
        return self.game_count == 0 and self.rank_record_count == 0


def parseOlderThanDays(text: str) -> DeletionRange:
    """画面の入力(日数)を読む。不正なら DeletionRangeError。"""
    try:
        days = int(text.strip())
    except ValueError:
        raise DeletionRangeError("日数は1以上の整数で入力してください") from None
    return DeletionRange(days)


def _toIso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def previewDeletion(
    conn: sqlite3.Connection, deletion_range: DeletionRange, now: datetime
) -> DeletionSummary:
    """削除の対象を数える(何も消さない)。"""
    cutoff = deletion_range.cutoff(now)
    game_filter = deletion_range.toFilter(now)
    history_start = now - timedelta(days=API_HISTORY_DAYS)
    summary = game_repo.summarizeGames(conn, game_filter, older_than=_toIso(history_start))
    return DeletionSummary(
        deletion_range=deletion_range,
        cutoff=_toIso(cutoff),
        game_count=summary.game_count,
        encounter_count=summary.encounter_count,
        player_count=summary.player_count,
        unrecoverable_count=summary.older_than_count,
        has_backup=findBackup(conn) is not None,
        rank_record_count=rank_repo.countRankRecords(conn, until=game_filter.until),
    )


def deleteData(
    conn: sqlite3.Connection, deletion_range: DeletionRange, now: datetime
) -> DeletionSummary:
    """範囲の試合とその参加者、順位の記録を消し、削除した範囲を記録してから、DB を詰め直す。

    対象が0件なら何もしない。戻り値は、消した件数。
    呼び出し側で同期のロックを取っておくこと。
    """
    summary = previewDeletion(conn, deletion_range, now)
    if summary.is_empty:
        return summary
    # 先に消す。控えだけが残ると、名前が消えていないことに気づけない
    backup_path = findBackup(conn)
    if backup_path is not None:
        backup_path.unlink()
    with transaction(conn):
        # 数えてから消すまでの間に、ほかの接続が書き込まないように、同じトランザクションで数え直す
        summary = previewDeletion(conn, deletion_range, now)
        game_filter = deletion_range.toFilter(now)
        game_repo.deleteMyGames(conn, game_filter)
        rank_repo.deleteRankRecords(conn, until=game_filter.until)
        cutoff = datetime.fromisoformat(summary.cutoff)
        for account in account_repo.listAccounts(conn):
            current = account.deleted_before
            # 何度消しても、記録するのはいちばん新しい日時(範囲はいつも「ある日時より前」なので)
            if current is None or datetime.fromisoformat(current) < cutoff:
                account_repo.setAccountValue(
                    conn, "deleted_before", summary.cutoff, account_id=account.account_id
                )
    compactDb(conn)
    return summary
