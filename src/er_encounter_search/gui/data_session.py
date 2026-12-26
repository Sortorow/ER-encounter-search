"""画面が使っている保存先(設定と DB)。docs/PLAN.md 2.3節、13章「保存先を変える機能」。

Tk には依存しない。確認の答えは ask で受け取り、結果の表示は呼び出し側(app.py)が行う。

- 今の保存先、設定、画面のスレッド用の DB の接続を持つ。タブや同期は、ここから今のものを引く
  (保存先を変えると、接続も入れ替わるため)。同期のスレッドは、自分で別の接続を開く。
- 起動したときに、記録した保存先のフォルダがなければ、既定の場所に戻して始めるかを聞く
  (黙って空の DB を作らない)。
- 表示中のアカウント(account_id)は、DB に覚えておき、次に起動したときも同じものを表示する。
- アカウントの削除、データの削除、保存先の変更は、同期のロックを取ってから行う。
- ログ(app_log.py): 保存先を開いたときに、そこに書き始める。設定の write_log でやめられる。
"""

import logging
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from er_encounter_search.app_log import logStart, startLogging
from er_encounter_search.config import (
    AppConfig,
    DataDirMissingError,
    describeForLog,
    getConfigPath,
    getDataDir,
    getDbPath,
    getDefaultDataDir,
    loadConfig,
    saveDataDir,
)
from er_encounter_search.core.accounts import (
    AccountInfo,
    AccountRemoval,
    addAccount,
    listAccountInfos,
    previewRemoval,
    removeAccount,
    renameAccount,
)
from er_encounter_search.core.data_deletion import (
    DeletionRange,
    DeletionSummary,
    deleteData,
    previewDeletion,
)
from er_encounter_search.core.data_move import (
    OPEN_ERRORS,
    DataDirChange,
    OpenedData,
    hasData,
    openDataDir,
    prepareDataDir,
    removeOldData,
)
from er_encounter_search.core.sync_all import logStoppedError
from er_encounter_search.setting_items import iterSettings
from er_encounter_search.store import account_repo
from er_encounter_search.store.sync_lock import acquireSyncLock

MISSING_DATA_DIR_TITLE = "保存先が見つかりません"

logger = logging.getLogger(__name__)


def describeMissingDataDir(data_dir: Path, default_dir: Path) -> str:
    """起動したときに、記録した保存先がないときの確認の文。"""
    return "\n".join(
        [
            f"保存先のフォルダが見つかりません: {data_dir}",
            "",
            "外付けのドライブなどにあるなら、「いいえ」を押して、つないでから起動し直してください。",
            "",
            f"「はい」を押すと、保存先を既定の場所({default_dir})に戻して始めます。"
            "見つからないフォルダのデータは消しません。後でそのフォルダを保存先に選べば、"
            "またそのデータを使えます。",
        ]
    )


class DataSession:
    """今の保存先と、その設定と DB の接続。

    ask は、確認(題, 文)に答える関数。now は今の時刻(テストで差し替える)。
    """

    def __init__(self, *, ask: Callable[[str, str], bool], now: Callable[[], datetime]):
        self._ask = ask
        self._now = now
        self.config = AppConfig()
        # 今の保存先。開けていないときは conn が None で、open_error に理由が入る
        self.conn: sqlite3.Connection | None = None
        self.data_dir: Path | None = None
        self.db_path: Path | None = None
        self.open_error: str | None = None
        # 表示中のアカウント。DB を開いている間だけ意味がある
        self.account_id = 0

    # ---- 開く、閉じる ----

    def openAtStartup(self) -> bool:
        """起動したときに、今の保存先を開く。開けなければ False(理由は open_error)。"""
        log_started = False
        try:
            self.data_dir = self._resolveDataDir()
            self.data_dir.mkdir(parents=True, exist_ok=True)
            # DB の形を新しくしたことも残るように、DB を開く前にログを始める
            self._applyConfig(loadConfig(getConfigPath(self.data_dir)))
            logStart("画面")
            log_started = True
            opened = openDataDir(self.data_dir)
        except OPEN_ERRORS as error:
            if isinstance(error, DataDirMissingError):
                self.data_dir = error.data_dir
            self.open_error = str(error)
            if not log_started:
                # 設定を読めていない。保存先のフォルダがなければ、既定の保存先に書く
                has_dir = self.data_dir is not None and self.data_dir.is_dir()
                startLogging(self.data_dir if has_dir else getDefaultDataDir())
                logStart("画面")
            logStoppedError(error)
            return False
        self._use(opened)
        return True

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def _use(self, opened: OpenedData) -> None:
        """開いた保存先を使い始める。"""
        self.data_dir = opened.data_dir
        self.db_path = getDbPath(opened.data_dir)
        self.conn = opened.conn
        self.account_id = account_repo.loadSelectedAccountId(opened.conn)
        self.open_error = None
        self._applyConfig(opened.config)
        logger.info("設定: %s", describeForLog(opened.config))
        for problem in opened.config.problems:
            logger.warning("%s", problem)

    def _resolveDataDir(self) -> Path:
        """今の保存先。記録したフォルダがなければ、既定の場所に戻して始めるかを聞く。"""
        try:
            return getDataDir()
        except DataDirMissingError as error:
            default_dir = getDefaultDataDir()
            message = describeMissingDataDir(error.data_dir, default_dir)
            if not self._ask(MISSING_DATA_DIR_TITLE, message):
                raise
            saveDataDir(default_dir)
            return getDataDir()

    # ---- 設定 ----

    def useSavedConfig(self, config: AppConfig) -> None:
        """設定のウィンドウで保存した設定に切り替える。"""
        changed = [
            name
            for name, _item in iterSettings(config)
            if getattr(config, name) != getattr(self.config, name)
        ]
        # ログをやめたことも残るように、書いてから切り替える
        logger.info("設定を保存しました。変えた項目: %s", "、".join(changed) or "なし")
        self._applyConfig(config)

    def _applyConfig(self, config: AppConfig) -> None:
        self.config = config
        startLogging(self.data_dir if config.write_log else None)

    # ---- アカウント ----

    def selectAccount(self, account_id: int) -> None:
        """表示するアカウントを変える。覚えられなくても(ほかの画面が書いている間など)、表示は変える。"""
        conn, _db_path = self._requireDb()
        self.account_id = account_id
        try:
            account_repo.saveSelectedAccountId(conn, account_id)
        except sqlite3.Error as error:
            logger.warning("表示するアカウントを保存できませんでした: %s", error)

    def listAccountInfos(self) -> list[AccountInfo]:
        return listAccountInfos(self.conn) if self.conn is not None else []

    def addAccount(self, nickname: str) -> None:
        conn, _db_path = self._requireDb()
        addAccount(conn, nickname)
        logger.info("アカウントを追加しました")

    def renameAccount(self, account_id: int, nickname: str) -> None:
        conn, _db_path = self._requireDb()
        renameAccount(conn, account_id, nickname)
        logger.info("アカウントの名前を変えました")

    def previewAccountRemoval(self, account_id: int) -> AccountRemoval:
        conn, _db_path = self._requireDb()
        return previewRemoval(conn, account_id, self._now())

    def removeAccount(self, account_id: int) -> AccountRemoval:
        """アカウントと、その試合を消す。同期と同時には消さない(deleteData と同じ)。"""
        conn, db_path = self._requireDb()
        with acquireSyncLock(db_path):
            try:
                removal = removeAccount(conn, account_id, self._now())
            finally:
                # 表示中のアカウントを消したら、残っているものを表示する
                if account_id == self.account_id:
                    self.account_id = account_repo.loadSelectedAccountId(conn)
                else:
                    account_repo.saveSelectedAccountId(conn, self.account_id)
        logger.info("アカウントを削除しました: 試合 %d 件", removal.game_count)
        return removal

    # ---- データの削除 ----

    def _requireDb(self) -> tuple[sqlite3.Connection, Path]:
        if self.conn is None or self.db_path is None:
            # DB を開けないときは、設定のウィンドウに削除の欄を出さないので、ふつうは起きない
            raise sqlite3.ProgrammingError("DB を開いていません")
        return self.conn, self.db_path

    def previewDeletion(self, deletion_range: DeletionRange) -> DeletionSummary:
        conn, _db_path = self._requireDb()
        return previewDeletion(conn, deletion_range, self._now())

    def deleteData(self, deletion_range: DeletionRange) -> DeletionSummary:
        """試合とその参加者を消す。

        同期と同時には消さない。別の画面か CLI が同期していれば SyncLockedError を送出する
        (設定のウィンドウを開いている間は、この画面では同期を始められない)。
        """
        conn, db_path = self._requireDb()
        with acquireSyncLock(db_path):
            summary = deleteData(conn, deletion_range, self._now())
        logger.info("データを削除しました: 試合 %d 件", summary.game_count)
        return summary

    # ---- 保存先の変更 ----

    def changeDataDir(self, new_dir: Path, *, move: bool) -> DataDirChange:
        """保存先を new_dir に変え、DB を開き直す(PLAN.md 13章「保存先を変える機能」)。

        move なら、今のデータを new_dir に写し、保存先を書き換えてから、元のフォルダのファイルを
        消す。そうでなければ、new_dir にあるデータを使う(なければ空の状態から始める。今のデータは
        残す)。new_dir のデータを開けることを確かめるまでは、今の保存先のまま変えない。
        同期と同時には行わない。別の画面か CLI が同期していれば SyncLockedError、変えられなければ
        DataMoveError を送出する(どちらも、保存先は元のまま)。
        """
        old_dir = self.data_dir
        is_new = not move and not hasData(new_dir)
        if self.conn is None or self.db_path is None:
            # 今のデータを開けていないので、今のデータには触らない
            opened = prepareDataDir(None, new_dir, move=False)
        else:
            with acquireSyncLock(self.db_path):
                opened = prepareDataDir(old_dir, new_dir, move=move)
        self.close()
        remaining = removeOldData(old_dir, new_dir) if move and old_dir is not None else ()
        self._use(opened)
        logger.info(
            "保存先を変えました(%s)",
            "データを移した" if move else "空の状態から" if is_new else "そこにあるデータを使う",
        )
        return DataDirChange(new_dir=new_dir, moved=move, is_new=is_new, remaining=remaining)
