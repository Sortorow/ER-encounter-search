"""順位の記録(rank_records)の読み書き。docs/PLAN_STATS.md 5.2節。"""

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class RankRecord:
    """同期したときの、ランクの順位と RP。

    taken_at: 記録した日時(オフセット付きの ISO 8601)。
    server_rank: サーバーの中での順位。API が返さなければ None(画面には出していない)。
    is_final: 終わったシーズンの最後の順位か。taken_at は、そのシーズンの最後の時刻にする。
    """

    taken_at: str
    season_id: int
    rp: int
    rank: int
    server_rank: int | None
    is_final: bool = False


# 終わったシーズンに順位がなかったときも、毎回取得しないように、順位が 0 の行を印として残す。
# 印は、記録として返さず、数えない
NO_RANK = 0

_SELECT = "SELECT taken_at, season_id, rp, rank, server_rank, is_final FROM rank_records"
_BEFORE = "WHERE (:until IS NULL OR unixepoch(taken_at) < unixepoch(:until))"


def saveRankRecord(conn: sqlite3.Connection, record: RankRecord, *, account_id: int) -> None:
    """記録を足す。同じ日時の記録があれば、新しい値にする。"""
    conn.execute(
        """
        INSERT INTO rank_records(account_id, taken_at, season_id, rp, rank, server_rank, is_final)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(account_id, taken_at) DO UPDATE SET
          season_id = excluded.season_id, rp = excluded.rp, rank = excluded.rank,
          server_rank = excluded.server_rank, is_final = excluded.is_final
        """,
        (
            account_id,
            record.taken_at,
            record.season_id,
            record.rp,
            record.rank,
            record.server_rank,
            record.is_final,
        ),
    )


def _toRecord(row: sqlite3.Row) -> RankRecord:
    return RankRecord(**{**dict(row), "is_final": bool(row["is_final"])})


def listRankRecords(
    conn: sqlite3.Connection, *, account_id: int, since: str | None, until: str | None
) -> list[RankRecord]:
    """その期間の記録を、古い順に返す(始まりは含み、終わりは含まない。None は、限らないこと)。"""
    rows = conn.execute(
        f"""
        {_SELECT}
        WHERE account_id = :account_id AND rank > {NO_RANK}
          AND (:since IS NULL OR unixepoch(taken_at) >= unixepoch(:since))
          AND (:until IS NULL OR unixepoch(taken_at) < unixepoch(:until))
        ORDER BY unixepoch(taken_at)
        """,
        {"account_id": account_id, "since": since, "until": until},
    )
    return [_toRecord(row) for row in rows]


def loadLatestRecord(conn: sqlite3.Connection, *, account_id: int) -> RankRecord | None:
    row = conn.execute(
        f"""
        {_SELECT} WHERE account_id = ? AND rank > {NO_RANK}
        ORDER BY unixepoch(taken_at) DESC LIMIT 1
        """,
        (account_id,),
    ).fetchone()
    return _toRecord(row) if row is not None else None


def countRankRecords(conn: sqlite3.Connection, *, until: str | None) -> int:
    """すべてのアカウントの、その日時より前の記録の数(None なら全部)。"""
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM rank_records {_BEFORE} AND rank > {NO_RANK}", {"until": until}
    ).fetchone()
    return row["n"]


def deleteRankRecords(conn: sqlite3.Connection, *, until: str | None) -> None:
    """すべてのアカウントの、その日時より前の記録を消す(None なら全部)。"""
    conn.execute(f"DELETE FROM rank_records {_BEFORE}", {"until": until})
