"""自分のアカウント(accounts)の読み書き。docs/PLAN.md 13章「複数のアカウントを持てる DB の形」。

DB には、いつも1つ以上のアカウントがある(新しい DB にも、名前のない1つを作る)。名前のない
アカウントは、はじめに追加した名前のものになる(core/accounts.py)。
"""

import sqlite3
from dataclasses import dataclass
from typing import Literal

from er_encounter_search.store import meta_repo

type AccountColumn = Literal["nickname", "last_sync_at", "list_read_version", "deleted_before"]

_SELECT = """
    SELECT account_id, nickname, last_sync_at, list_read_version, deleted_before FROM accounts
"""


@dataclass(frozen=True)
class Account:
    """自分のアカウント。

    nickname: 今の名前。まだ決めていなければ None。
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


def listAccounts(conn: sqlite3.Connection) -> list[Account]:
    """すべてのアカウントを、追加した順に返す。"""
    return [Account(**dict(row)) for row in conn.execute(f"{_SELECT} ORDER BY account_id")]


def loadAccount(conn: sqlite3.Connection, account_id: int) -> Account:
    """そのアカウント。なければ LookupError。"""
    row = conn.execute(f"{_SELECT} WHERE account_id = ?", (account_id,)).fetchone()
    if row is None:
        raise LookupError(f"アカウント {account_id} がありません")
    return Account(**dict(row))


def setAccountValue(
    conn: sqlite3.Connection, column: AccountColumn, value: str | None, *, account_id: int
) -> None:
    """アカウントの1つの列を書き換える(列の名前は、AccountColumn のどれかに限る)。"""
    conn.execute(f"UPDATE accounts SET {column} = ? WHERE account_id = ?", (value, account_id))


def insertAccount(conn: sqlite3.Connection, nickname: str | None) -> int:
    """アカウントを足し、その account_id を返す。"""
    row = conn.execute(
        "INSERT INTO accounts(nickname) VALUES (?) RETURNING account_id", (nickname,)
    ).fetchone()
    return int(row["account_id"])


def deleteAccount(conn: sqlite3.Connection, account_id: int) -> None:
    """アカウントを消す。そのアカウントから見た試合と成績も、外部キーで一緒に消える。"""
    conn.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))


def loadSelectedAccountId(conn: sqlite3.Connection) -> int:
    """画面に表示するアカウント。選んだものがなければ、最初のアカウント。"""
    row = conn.execute(
        """
        SELECT account_id FROM accounts
        ORDER BY account_id = CAST(:selected AS INTEGER) DESC, account_id LIMIT 1
        """,
        {"selected": meta_repo.getMeta(conn, meta_repo.META_SELECTED_ACCOUNT) or "0"},
    ).fetchone()
    return int(row["account_id"])


def saveSelectedAccountId(conn: sqlite3.Connection, account_id: int) -> None:
    meta_repo.setMeta(conn, meta_repo.META_SELECTED_ACCOUNT, str(account_id))
