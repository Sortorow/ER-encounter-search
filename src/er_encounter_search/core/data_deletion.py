"""データの削除(方式A の A6。任意の機能)。docs/PLAN.md 13章。

- 消すのは、自分の試合一覧の行と、その試合の参加者(外部キーの ON DELETE CASCADE で一緒に消える)。
  名前の辞書(キャラクター名など)、最終同期の日時、設定は残す。
- 範囲は「N 日より前の試合」か「すべての試合」。試合の開始日時で判定する。
- 削除した範囲(この日時より前)を meta の deleted_before に記録する。
  - 「最新の情報を取得」(差分)は、この範囲の試合を取り直さない。
  - 「同期」(全体)は、API が返す直近90日分を取り直し、最後まで読めたら記録を消す
    (core/my_games_sync.py)。90日より前の試合は、同期しても戻らない。
  - 削除はいつも「ある日時より前」なので、記録は日時1つで足りる(何度消したら、いちばん新しい日時)。
- 削除の後で DB を詰め直し(VACUUM)、WAL も空にする。SQLite は行を消しても、ファイルの中に
  元のデータが残るため。
- 同期と同時には行わない。呼び出し側で同期のロック(store/sync_lock.py)を取る。
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from er_encounter_search.display import API_HISTORY_DAYS, formatDtm
from er_encounter_search.store import repo
from er_encounter_search.store.db import transaction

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


@dataclass(frozen=True)
class DeletionSummary:
    """削除の対象(または削除した結果)の件数。"""

    deletion_range: DeletionRange
    cutoff: str  # オフセット付きの ISO 8601
    game_count: int
    encounter_count: int  # 参加者の延べ人数(bot を含む)
    player_count: int  # 異なるニックネームの数
    unrecoverable_count: int  # 直近90日より前の試合の数(同期しても戻らない)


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
    history_start = now - timedelta(days=API_HISTORY_DAYS)
    summary = repo.summarizeGamesBefore(
        conn,
        None if deletion_range.older_than_days is None else _toIso(cutoff),
        _toIso(history_start),
    )
    return DeletionSummary(
        deletion_range=deletion_range,
        cutoff=_toIso(cutoff),
        game_count=summary.game_count,
        encounter_count=summary.encounter_count,
        player_count=summary.player_count,
        unrecoverable_count=summary.older_than_count,
    )


def deleteData(
    conn: sqlite3.Connection, deletion_range: DeletionRange, now: datetime
) -> DeletionSummary:
    """範囲の試合とその参加者を消し、削除した範囲を記録してから、DB を詰め直す。

    対象が0件なら何もしない。戻り値は、消した件数。
    呼び出し側で同期のロックを取っておくこと。
    """
    summary = previewDeletion(conn, deletion_range, now)
    if summary.game_count == 0:
        return summary
    with transaction(conn):
        # 数えてから消すまでの間に、ほかの接続が書き込まないように、同じトランザクションで数え直す
        summary = previewDeletion(conn, deletion_range, now)
        before = None if deletion_range.older_than_days is None else summary.cutoff
        repo.deleteMyGamesBefore(conn, before)
        current = repo.getMeta(conn, repo.META_DELETED_BEFORE)
        cutoff = datetime.fromisoformat(summary.cutoff)
        # 何度消しても、記録するのはいちばん新しい日時(範囲はいつも「ある日時より前」なので)
        if current is None or datetime.fromisoformat(current) < cutoff:
            repo.setMeta(conn, repo.META_DELETED_BEFORE, summary.cutoff)
    compactDb(conn)
    return summary


def compactDb(conn: sqlite3.Connection) -> None:
    """DB を詰め直し、WAL を空にする。消した行の中身を、ファイルから取り除くため。

    ほかの接続が読み取りの途中だと WAL を空にしきれないことがあるが、その分も、
    次に書き込んだときに上書きされる。
    """
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()


def describeTarget(summary: DeletionSummary) -> str:
    """対象の説明(「2025-12-15 21:03 より前の試合 3 件(参加者 延べ 60 人)」など)。"""
    if summary.deletion_range.older_than_days is None:
        games = f"すべての試合 {summary.game_count} 件"
    else:
        games = f"{formatDtm(summary.cutoff)} より前の試合 {summary.game_count} 件"
    return f"{games}(参加者 延べ {summary.encounter_count} 人)"


def describeConfirmation(summary: DeletionSummary) -> str:
    """削除する前の確認の文。"""
    lines = [
        f"{describeTarget(summary)}を削除します。試合ごとの自分の成績も消えます。元に戻せません。"
    ]
    recoverable = summary.game_count - summary.unrecoverable_count
    if summary.unrecoverable_count == 0:
        lines.append("直近90日の試合なので、「同期」を押すと取り直せます。")
    elif recoverable == 0:
        lines.append(f"どれも{API_HISTORY_DAYS}日より前の試合なので、同期しても戻りません。")
    else:
        lines.append(
            f"このうち {summary.unrecoverable_count} 件は{API_HISTORY_DAYS}日より前の試合なので、"
            f"同期しても戻りません(残りの {recoverable} 件は「同期」で取り直せます)。"
        )
    lines.append("「最新の情報を取得」では、削除した試合は取り直しません。")
    return "\n".join(lines)


def describeResult(summary: DeletionSummary) -> str:
    """削除した後の文。"""
    if summary.game_count == 0:
        return "削除する試合はありませんでした"
    return (
        f"試合 {summary.game_count} 件と、その参加者 延べ {summary.encounter_count} 人を"
        "削除しました"
    )
