"""DB の接続、スキーマ作成、マイグレーション。

接続はスレッドをまたいで共有しない。スレッドごとに openDb() で開く(WAL モード)。
"""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 5

logger = logging.getLogger(__name__)

# バージョンごとのマイグレーション。キーは「そのバージョンにするための SQL」
_MIGRATIONS: dict[int, tuple[str, ...]] = {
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
}


class SchemaVersionError(Exception):
    """DB のスキーマが、このアプリより新しい。"""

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


def openDb(path: Path | str) -> sqlite3.Connection:
    """DB を開き、必要ならスキーマを作成・更新する。"""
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
        _migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _readSchemaVersion(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row["value"]) if row is not None else 0


def _migrate(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    current = _readSchemaVersion(conn)
    if current > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"DB のスキーマ(バージョン {current})が、このアプリ(バージョン {SCHEMA_VERSION})"
            "より新しいため開けません。アプリを新しい版にしてください"
        )
    for version in range(current + 1, SCHEMA_VERSION + 1):
        with transaction(conn):
            for statement in _MIGRATIONS[version]:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(version),),
            )
    if current < SCHEMA_VERSION:
        logger.info("DB の形を版 %d から %d にしました", current, SCHEMA_VERSION)
