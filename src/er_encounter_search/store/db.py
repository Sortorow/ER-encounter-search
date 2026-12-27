"""DB の接続、スキーマ作成、マイグレーション。

接続はスレッドをまたいで共有しない。スレッドごとに openDb() で開く(WAL モード)。

前の版の DB の形を新しくするとき(docs/PLAN.md 13章):
- 同期のロックを取る。別の画面が形を新しくしている途中なら、終わるのを少し待つ。
- 先に、DB の控え(encounters.db.backup)を作って確かめる。作れなければ、形を変えない。
- 全体を1つのトランザクションで行い、失敗したら元に戻す。
- 控えは「データの削除」をするまで残す(core/data_deletion.py。他人の名前が入っているため、
  データを消すときは一緒に消す)。戻すときは、控えの名前を encounters.db にする。
"""

import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, closing, contextmanager, nullcontext
from pathlib import Path
from typing import Any

from er_encounter_search.store.account_migration import migrateToAccounts
from er_encounter_search.store.sync_lock import SyncLock, SyncLockedError, acquireSyncLock

SCHEMA_VERSION = 8
# 形を新しくする前の DB の控え(DB のファイル名に付ける)
BACKUP_SUFFIX = ".backup"
# 別の画面が形を新しくしているときに、待つ時間
UPGRADE_LOCK_WAIT_SEC = 10.0
UPGRADE_LOCK_RETRY_SEC = 0.2

logger = logging.getLogger(__name__)

# バージョンごとのマイグレーション。キーは「そのバージョンにするための SQL か関数」
_MIGRATIONS: dict[int, tuple[str, ...] | Callable[[sqlite3.Connection], None]] = {
    1: (
        """
        CREATE TABLE my_games (
          game_id            INTEGER PRIMARY KEY,
          start_dtm          TEXT NOT NULL,
          matching_mode      INTEGER NOT NULL,
          matching_team_mode INTEGER,
          season_id          INTEGER,
          my_nickname        TEXT NOT NULL,
          my_team_number     INTEGER NOT NULL,
          my_game_rank       INTEGER,
          my_character_num   INTEGER,
          detail_status      TEXT NOT NULL DEFAULT 'none'
                             CHECK (detail_status IN ('none','pending','complete','failed')),
          detail_attempts    INTEGER NOT NULL DEFAULT 0,
          fetched_at         TEXT NOT NULL
        )
        """,
        "CREATE INDEX idx_my_games_start ON my_games(unixepoch(start_dtm))",
    ),
    # 方式A: 同じ試合にいた参加者(PLAN.md 4.1節)
    2: (
        """
        CREATE TABLE encounters (
          game_id        INTEGER NOT NULL REFERENCES my_games(game_id) ON DELETE CASCADE,
          nickname       TEXT NOT NULL,
          nickname_norm  TEXT NOT NULL,
          relation       TEXT NOT NULL CHECK (relation IN ('ally','enemy')),
          team_number    INTEGER,
          character_num  INTEGER,
          game_rank      INTEGER,
          pre_made       INTEGER,
          give_up        INTEGER,
          ml_bot         INTEGER,
          is_ml_bot      INTEGER,
          bot_level      INTEGER,
          PRIMARY KEY (game_id, nickname)
        )
        """,
        "CREATE INDEX idx_encounters_norm ON encounters(nickname_norm)",
    ),
    # キャラクター番号と名前(言語データから取り出したもの。PLAN.md 13章の A6)
    3: (
        """
        CREATE TABLE character_names (
          character_num  INTEGER PRIMARY KEY,
          name           TEXT NOT NULL
        )
        """,
    ),
    # 自分の行の成績(PLAN_STATS.md 4.2節)。許可リストのキーだけを入れた JSON で持つ
    4: (
        """
        CREATE TABLE my_game_stats (
          game_id       INTEGER PRIMARY KEY REFERENCES my_games(game_id) ON DELETE CASCADE,
          stats_json    TEXT NOT NULL,
          keys_version  INTEGER NOT NULL,
          fetched_at    TEXT NOT NULL
        )
        """,
    ),
    # 名前の辞書(PLAN_STATS.md 4.4節)。キャラクター名の表を、アイテムや特性などの名前にも広げる
    5: (
        """
        CREATE TABLE game_names (
          kind  TEXT NOT NULL,
          code  INTEGER NOT NULL,
          name  TEXT NOT NULL,
          PRIMARY KEY (kind, code)
        )
        """,
        """
        INSERT INTO game_names(kind, code, name)
        SELECT 'character', character_num, name FROM character_names
        """,
        "DROP TABLE character_names",
    ),
    # 複数のアカウントを持てる形(PLAN_REFACTORING.md の R5)
    6: migrateToAccounts,
    # シーズンの期間と、順位の記録(PLAN_STATS.md 5章)
    7: (
        """
        CREATE TABLE seasons (
          season_id  INTEGER PRIMARY KEY,
          name       TEXT NOT NULL,
          start_dtm  TEXT NOT NULL,
          end_dtm    TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE rank_records (
          account_id   INTEGER NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
          taken_at     TEXT NOT NULL,
          season_id    INTEGER NOT NULL,
          rp           INTEGER NOT NULL,
          rank         INTEGER NOT NULL,
          server_rank  INTEGER,
          PRIMARY KEY (account_id, taken_at)
        )
        """,
    ),
    # 終わったシーズンの最後の順位の印(PLAN_STATS.md 5.2節)
    8: ("ALTER TABLE rank_records ADD COLUMN is_final INTEGER NOT NULL DEFAULT 0",),
}


class SchemaVersionError(Exception):
    """DB のスキーマが、このアプリより新しい。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


class DbUpgradeError(Exception):
    """DB の形を新しくできない。DB は前のまま。メッセージはそのまま画面や端末に出す。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """1つのトランザクションで実行する。例外(Ctrl+C を含む)が起きたらロールバックする。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def openDb(path: Path | str, *, lock_held: bool = False) -> sqlite3.Connection:
    """DB を開き、必要ならスキーマを作成・更新する。

    lock_held は、呼び出し側が同期のロックを取っているとき True(同じロックは二重に取れない)。
    前の版の DB の形を新しくできなければ、DbUpgradeError か SyncLockedError(DB は前のまま)。
    """
    is_memory = str(path) == ":memory:"
    if not is_memory:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # autocommit=True にして、トランザクションは transaction() で明示的に張る
    conn = sqlite3.connect(str(path), autocommit=True)
    try:
        conn.row_factory = sqlite3.Row
        # DB ではないファイルなら、ここで失敗する。閉じておかないと、ファイルを消せなくなる
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        _migrate(conn, None if is_memory else Path(path), lock_held=lock_held)
    except BaseException:
        conn.close()
        raise
    return conn


def toJson(value: Mapping[str, Any]) -> str:
    """JSON で持つ列の値にする(同じ内容なら、いつも同じ文字列)。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def readDataVersion(conn: sqlite3.Connection) -> int:
    """ほかの接続が DB を書き換えるたびに変わる番号(この接続が書き換えたときは変わらない)。"""
    return conn.execute("PRAGMA data_version").fetchone()[0]


def compactDb(conn: sqlite3.Connection) -> None:
    """DB を詰め直し、WAL を空にする。消した行の中身を、ファイルから取り除くため。

    ほかの接続が読み取りの途中だと WAL を空にしきれないことがあるが、その分も、
    次に書き込んだときに上書きされる。
    """
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()


def copyDb(source_path: Path, target_path: Path) -> None:
    """DB を別のファイルに写す(WAL にある分も含む)。形の更新はしない。"""
    with (
        closing(sqlite3.connect(str(source_path))) as source,
        closing(sqlite3.connect(str(target_path))) as target,
    ):
        source.backup(target)


def quickCheck(path: Path) -> str:
    """DB のファイルが壊れていないかを確かめる。壊れていなければ「ok」、壊れていればその内容。"""
    with closing(sqlite3.connect(str(path))) as conn:
        return conn.execute("PRAGMA quick_check").fetchone()[0]


def _readSchemaVersion(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row["value"]) if row is not None else 0


def getBackupPath(db_path: Path) -> Path:
    """形を新しくする前の DB の控えの場所。"""
    return db_path.with_name(db_path.name + BACKUP_SUFFIX)


def findBackup(conn: sqlite3.Connection) -> Path | None:
    """開いている DB の控えの場所。控えがないか、メモリの DB なら None。"""
    file_name = conn.execute("PRAGMA database_list").fetchone()["file"]
    if not file_name:
        return None
    backup_path = getBackupPath(Path(file_name))
    return backup_path if backup_path.exists() else None


def _makeBackup(db_path: Path) -> None:
    """DB の控えを作り、壊れていないかを確かめる。作れなければ DbUpgradeError。"""
    backup_path = getBackupPath(db_path)
    # 途中で失敗したものを控えと間違えないように、別の名前で作ってから、本来の名前にする
    making_path = backup_path.with_name(backup_path.name + ".making")
    try:
        making_path.unlink(missing_ok=True)
        copyDb(db_path, making_path)
        result = quickCheck(making_path)
        if result != "ok":
            raise DbUpgradeError(
                "データの形を新しくする前に控えを作りましたが、控えが壊れていました。"
                "データは前のまま変えていません"
            )
        os.replace(making_path, backup_path)
    except (OSError, sqlite3.Error) as error:
        raise DbUpgradeError(
            "データの形を新しくする前の控えを作れませんでした。データは前のまま変えていません。"
            f"「保存先」のドライブの空きを確かめてください({type(error).__name__}: "
            f"{error.strerror if isinstance(error, OSError) else error})"
        ) from error
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                making_path.with_name(making_path.name + suffix).unlink(missing_ok=True)
            except OSError:
                pass


def _waitForLock(db_path: Path) -> SyncLock:
    """同期のロックを取る。別の画面が形を新しくしている間は、少し待つ。"""
    deadline = time.monotonic() + UPGRADE_LOCK_WAIT_SEC
    while True:
        try:
            return acquireSyncLock(db_path)
        except SyncLockedError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(UPGRADE_LOCK_RETRY_SEC)


def _migrate(conn: sqlite3.Connection, path: Path | None, *, lock_held: bool) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    current = _readSchemaVersion(conn)
    if current > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"DB のスキーマ(バージョン {current})が、このアプリ(バージョン {SCHEMA_VERSION})"
            "より新しいため開けません。アプリを新しい版にしてください"
        )
    if current == SCHEMA_VERSION:
        return
    if current == 0 or path is None:
        # 新しい DB。なくなって困るデータはないので、控えは要らない
        _applyMigrations(conn)
        logger.info("DB の形を版 %d から %d にしました", current, SCHEMA_VERSION)
        return

    lock: AbstractContextManager[object] = nullcontext() if lock_held else _waitForLock(path)
    with lock:
        # 待っている間に、別の画面が新しくしたかもしれない
        current = _readSchemaVersion(conn)
        if current >= SCHEMA_VERSION:
            return
        _makeBackup(path)
        try:
            _applyMigrations(conn)
        except Exception as error:
            raise DbUpgradeError(
                "データの形を新しくできませんでした。データは消えていません。"
                f"前の版のアプリなら、そのまま使えます({type(error).__name__}: {error})"
            ) from error
        logger.info("DB の形を版 %d から %d にしました", current, SCHEMA_VERSION)
        try:
            # 前の表の分の空きを詰める。詰められなくても、使うのに困らない
            compactDb(conn)
        except sqlite3.Error as error:
            logger.warning("DB を詰め直せませんでした: %s", error)


def _applyMigrations(conn: sqlite3.Connection) -> None:
    """今の版の次から SCHEMA_VERSION まで進める。途中で失敗したら、全部を元に戻す。"""
    with transaction(conn):
        # 別の画面が同時に進めていることがあるので、書き込みを止めてから版を読む
        for version in range(_readSchemaVersion(conn) + 1, SCHEMA_VERSION + 1):
            migration = _MIGRATIONS[version]
            if callable(migration):
                migration(conn)
            else:
                for statement in migration:
                    conn.execute(statement)
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )
