"""自分のアカウント(accounts)の読み書き。docs/PLAN.md 13章「複数のアカウントを持てる DB の形」。

DB には、いつも1つ以上のアカウントがある(新しい DB にも、名前のない1つを作る)。
今は、どの処理も最初のアカウントだけを使う。複数を使い分けるのは、PLAN_REFACTORING.md の R5-2。
"""

import sqlite3
from dataclasses import dataclass
from typing import Literal

# 移行した DB と新しい DB にある、最初のアカウント
FIRST_ACCOUNT_ID = 1

type AccountColumn = Literal["nickname", "last_sync_at", "list_read_version", "deleted_before"]


@dataclass(frozen=True)
class Account:
    """自分のアカウント。

    nickname: 今の名前。まだ同期していなければ None。
    last_sync_at: 試合一覧の同期を最後まで終えた日時。
    list_read_version: 試合一覧を最後まで読み切ったときの、読み方の版(core/my_games_sync.py)。今の
        版と違えば(まだ読み切っていないときを含む)、次の同期で最後まで読む。
    deleted_before: データを削除した範囲(この日時より前の試合は削除済み)。「最新の情報を取得」は、
        この範囲の試合を取り直さない。「同期」(全体)が最後まで読めたら消す。
    """

    account_id: int
    nickname: str | None
    last_sync_at: str | None
    list_read_version: str | None
    deleted_before: str | None


def loadAccount(conn: sqlite3.Connection, account_id: int = FIRST_ACCOUNT_ID) -> Account:
    row = conn.execute(
        """
        SELECT account_id, nickname, last_sync_at, list_read_version, deleted_before
        FROM accounts WHERE account_id = ?
        """,
        (account_id,),
    ).fetchone()
    return Account(**dict(row))


def setAccountValue(
    conn: sqlite3.Connection,
    column: AccountColumn,
    value: str | None,
    account_id: int = FIRST_ACCOUNT_ID,
) -> None:
    """アカウントの1つの列を書き換える(列の名前は、AccountColumn のどれかに限る)。"""
    conn.execute(f"UPDATE accounts SET {column} = ? WHERE account_id = ?", (value, account_id))
