"""自分のアカウントの追加、名前の変更、削除。docs/PLAN.md 13章「複数のアカウントを使う」。

- 「追加」と「名前を変える」は別の操作にする。設定の名前が変わったとき、改名なのか別のアカウント
  なのかを、プログラムでは見分けられないため。
- DB には、いつも1つ以上のアカウントがある。まだ名前のないアカウントがあれば、「追加」はそこに名前を
  付ける。はじめて使うときと、最後の1つを消した後がこれに当たる。
- 削除すると、そのアカウントの試合と成績を消す。ほかのアカウントも出ていた試合は、そちらの分を残す
  (消したアカウントは、その試合の参加者の1人として残る)。データの削除(data_deletion.py)と同じく、
  形を新しくする前の DB の控えも消し、DB を詰め直す。
- 前の版では、自分の名前を設定ファイル(config.json)に書いていた。DB を開いたときに、1回だけ
  アカウントに移す(adoptConfigNickname)。
"""

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from er_encounter_search.app_log import describeError
from er_encounter_search.config import AppConfig, dropLegacyNickname
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.store import account_repo, game_repo, meta_repo
from er_encounter_search.store.account_repo import Account
from er_encounter_search.store.db import compactDb, findBackup, transaction
from er_encounter_search.store.game_filter import GameFilter

logger = logging.getLogger(__name__)


class AccountError(Exception):
    """アカウントを追加できない、名前を変えられないなど。メッセージはそのまま画面や端末に出す。"""


@dataclass(frozen=True)
class AccountInfo:
    """アカウントと、保存してある試合の数。"""

    account: Account
    game_count: int


@dataclass(frozen=True)
class AccountRemoval:
    """アカウントの削除の対象(または削除した結果)の件数。"""

    nickname: str | None
    game_count: int  # そのアカウントの試合の数
    shared_count: int  # game_count のうち、ほかのアカウントも出ていた試合の数
    unrecoverable_count: int  # game_count のうち、直近90日より前の試合の数(同期しても戻らない)
    has_backup: bool  # 形を新しくする前の DB の控えがあるか(一緒に消す)


def listNamedAccounts(conn: sqlite3.Connection) -> list[Account]:
    """名前を決めてあるアカウント(同期の対象と、画面で選べるもの)。"""
    return [account for account in account_repo.listAccounts(conn) if account.nickname is not None]


def listAccountInfos(conn: sqlite3.Connection) -> list[AccountInfo]:
    """一覧に出すアカウント。名前も試合もないもの(まだ何もしていないとき)は除く。"""
    infos = [
        AccountInfo(account, game_repo.countMyGames(conn, account_id=account.account_id))
        for account in account_repo.listAccounts(conn)
    ]
    return [info for info in infos if info.account.nickname is not None or info.game_count > 0]


def _checkNickname(conn: sqlite3.Connection, text: str, *, own_id: int | None = None) -> str:
    """入力した名前から前後の空白を除いて返す。使えなければ AccountError。"""
    nickname = text.strip()
    if not nickname:
        raise AccountError("ニックネームを入力してください")
    for account in account_repo.listAccounts(conn):
        if account.nickname == nickname and account.account_id != own_id:
            raise AccountError(f"「{nickname}」は、もう一覧にあります")
    return nickname


def addAccount(conn: sqlite3.Connection, text: str) -> int:
    """アカウントを足し、その account_id を返す。名前のないアカウントがあれば、それを使う。"""
    with transaction(conn):
        nickname = _checkNickname(conn, text)
        for account in account_repo.listAccounts(conn):
            if account.nickname is None:
                account_repo.setAccountValue(
                    conn, "nickname", nickname, account_id=account.account_id
                )
                return account.account_id
        return account_repo.insertAccount(conn, nickname)


def renameAccount(conn: sqlite3.Connection, account_id: int, text: str) -> None:
    """アカウントの今の名前を変える。保存してある試合は、当時の名前のまま変えない。"""
    with transaction(conn):
        nickname = _checkNickname(conn, text, own_id=account_id)
        account_repo.setAccountValue(conn, "nickname", nickname, account_id=account_id)


def previewRemoval(conn: sqlite3.Connection, account_id: int, now: datetime) -> AccountRemoval:
    """アカウントの削除の対象を数える(何も消さない)。"""
    history_start = (now - timedelta(days=API_HISTORY_DAYS)).isoformat(timespec="seconds")
    summary = game_repo.summarizeGames(
        conn, GameFilter(account_id=account_id), older_than=history_start
    )
    return AccountRemoval(
        nickname=account_repo.loadAccount(conn, account_id).nickname,
        game_count=summary.game_count,
        shared_count=game_repo.countSharedGames(conn, account_id=account_id),
        unrecoverable_count=summary.older_than_count,
        has_backup=findBackup(conn) is not None,
    )


def removeAccount(conn: sqlite3.Connection, account_id: int, now: datetime) -> AccountRemoval:
    """アカウントと、そのアカウントの試合を消し、DB を詰め直す。戻り値は、消した件数。

    呼び出し側で同期のロックを取っておくこと。
    """
    # 先に消す。控えだけが残ると、名前が消えていないことに気づけない
    backup_path = findBackup(conn)
    if backup_path is not None:
        backup_path.unlink()
    with transaction(conn):
        removal = previewRemoval(conn, account_id, now)
        account_repo.deleteAccount(conn, account_id)
        game_repo.deleteGamesWithoutAccount(conn)
        # 番号は後で別のアカウントに使われることがあるので、表示の記録も消す
        meta_repo.deleteMeta(conn, meta_repo.META_SELECTED_ACCOUNT)
        if not account_repo.listAccounts(conn):
            account_repo.insertAccount(conn, None)
    compactDb(conn)
    return removal


def adoptConfigNickname(conn: sqlite3.Connection, config: AppConfig, config_path: Path) -> None:
    """前の版の設定ファイルにある自分の名前を、1回だけアカウントに移し、設定ファイルから消す。

    移すまでは、設定ファイルの名前が今の名前(DB の名前は、最後に同期したときのもの)。
    移した後に設定ファイルに名前が残っていても(消せなかったときなど)、もう使わない。
    """
    if config.legacy_nickname is None:
        return
    with transaction(conn):
        if meta_repo.getMeta(conn, meta_repo.META_CONFIG_NICKNAME_MOVED) is None:
            accounts = account_repo.listAccounts(conn)
            if len(accounts) == 1:
                account_repo.setAccountValue(
                    conn, "nickname", config.legacy_nickname, account_id=accounts[0].account_id
                )
            meta_repo.setMeta(conn, meta_repo.META_CONFIG_NICKNAME_MOVED, "1")
            logger.info("設定ファイルにあった自分の名前を、アカウントに移しました")
    config.legacy_nickname = None
    try:
        dropLegacyNickname(config_path)
    except OSError as error:
        logger.warning("設定ファイルから自分の名前を消せませんでした: %s", describeError(error))
