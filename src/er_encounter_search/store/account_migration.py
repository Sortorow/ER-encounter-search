"""DB の形を版5から版6にする(複数のアカウントを持てる形)。docs/PLAN.md 13章。

90日より前の試合は取り直せないので、写した中身が前と同じことを確かめてから、前の表を消す。
どこで失敗しても、呼び出し側(store/db.py)のトランザクションで元に戻る。

新しい表には前と違う名前を付ける。前の表を作り直すと、外部キーで成績と参加者が消えるため。
前の表は、参加者と成績を先に消し、最後に my_games を消す。
"""

import sqlite3

from er_encounter_search.normalize import normalizeNickname


class MigrationCheckError(Exception):
    """新しい形に写した中身が、前と違う。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


_CREATE_TABLES = (
    # 自分のアカウント。nickname は今の名前(まだ同期していなければ NULL)
    """
    CREATE TABLE accounts (
      account_id         INTEGER PRIMARY KEY,
      nickname           TEXT UNIQUE,
      last_sync_at       TEXT,
      list_read_version  TEXT,
      deleted_before     TEXT
    )
    """,
    # 試合そのもの。どのアカウントから見ても同じもの
    """
    CREATE TABLE games (
      game_id             INTEGER PRIMARY KEY,
      start_dtm           TEXT NOT NULL,
      matching_mode       INTEGER NOT NULL,
      matching_team_mode  INTEGER,
      season_id           INTEGER,
      detail_status       TEXT NOT NULL DEFAULT 'none'
                          CHECK (detail_status IN ('none','pending','complete','failed')),
      detail_attempts     INTEGER NOT NULL DEFAULT 0,
      fetched_at          TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_games_start ON games(unixepoch(start_dtm))",
    # そのアカウントから見た試合。nickname は当時の名前。seat は participants の自分の行
    # (参加者を取得していなければ NULL)
    """
    CREATE TABLE account_games (
      account_id     INTEGER NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
      game_id        INTEGER NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
      nickname       TEXT NOT NULL,
      team_number    INTEGER NOT NULL,
      game_rank      INTEGER,
      character_num  INTEGER,
      seat           INTEGER,
      PRIMARY KEY (account_id, game_id)
    ) WITHOUT ROWID
    """,
    "CREATE INDEX idx_account_games_game ON account_games(game_id)",
    # 自分の成績。ON UPDATE CASCADE は、試合を別のアカウントに移すとき、成績も一緒に移すため
    """
    CREATE TABLE account_game_stats (
      account_id    INTEGER NOT NULL,
      game_id       INTEGER NOT NULL,
      stats_json    TEXT NOT NULL,
      keys_version  INTEGER NOT NULL,
      fetched_at    TEXT NOT NULL,
      PRIMARY KEY (account_id, game_id),
      FOREIGN KEY (account_id, game_id) REFERENCES account_games(account_id, game_id)
        ON DELETE CASCADE ON UPDATE CASCADE
    )
    """,
    # 試合の参加者の全員(自分を含む)。seat は、試合の中の番号(0から)。
    # 味方と敵は、自分のチームの番号と比べて決める
    """
    CREATE TABLE participants (
      game_id        INTEGER NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
      seat           INTEGER NOT NULL,
      team_number    INTEGER,
      character_num  INTEGER,
      game_rank      INTEGER,
      pre_made       INTEGER,
      give_up        INTEGER,
      ml_bot         INTEGER,
      is_ml_bot      INTEGER,
      bot_level      INTEGER,
      PRIMARY KEY (game_id, seat)
    ) WITHOUT ROWID
    """,
    # 参加者の名前。他人の名前は、この表だけに置く(PLAN_REFACTORING.md の R5)
    """
    CREATE TABLE participant_names (
      game_id        INTEGER NOT NULL,
      seat           INTEGER NOT NULL,
      nickname       TEXT NOT NULL,
      nickname_norm  TEXT NOT NULL,
      PRIMARY KEY (game_id, seat),
      FOREIGN KEY (game_id, seat) REFERENCES participants(game_id, seat) ON DELETE CASCADE
    ) WITHOUT ROWID
    """,
)

# 参加者がいる試合か(取得済みの試合と、念のため、参加者の行がある試合)
_HAS_PARTICIPANTS = """
    (g.detail_status = 'complete'
     OR EXISTS (SELECT 1 FROM encounters e WHERE e.game_id = g.game_id))
"""
# 自分以外の参加者の seat。自分を 0 にするので 1 から
_OTHER_SEAT = "ROW_NUMBER() OVER (PARTITION BY game_id ORDER BY rowid)"

_COPY = (
    # 名前は、最も新しい試合のもの。次の同期で、設定の名前になる
    """
    INSERT INTO accounts(account_id, nickname, last_sync_at, list_read_version, deleted_before)
    VALUES (
      1,
      (SELECT my_nickname FROM my_games ORDER BY unixepoch(start_dtm) DESC, game_id DESC LIMIT 1),
      (SELECT value FROM meta WHERE key = 'last_sync_at'),
      (SELECT value FROM meta WHERE key = 'list_read_version'),
      (SELECT value FROM meta WHERE key = 'deleted_before')
    )
    """,
    # my_games_backfill_done と own_stats_backfill_done は、list_read_version より前の印
    """
    DELETE FROM meta WHERE key IN ('last_sync_at', 'list_read_version', 'deleted_before',
                                   'my_games_backfill_done', 'own_stats_backfill_done')
    """,
    """
    INSERT INTO games(game_id, start_dtm, matching_mode, matching_team_mode, season_id,
                      detail_status, detail_attempts, fetched_at)
    SELECT game_id, start_dtm, matching_mode, matching_team_mode, season_id,
           detail_status, detail_attempts, fetched_at
    FROM my_games
    """,
    f"""
    INSERT INTO account_games(account_id, game_id, nickname, team_number, game_rank,
                              character_num, seat)
    SELECT 1, g.game_id, g.my_nickname, g.my_team_number, g.my_game_rank, g.my_character_num,
           IIF({_HAS_PARTICIPANTS}, 0, NULL)
    FROM my_games g
    """,
    """
    INSERT INTO account_game_stats(account_id, game_id, stats_json, keys_version, fetched_at)
    SELECT 1, game_id, stats_json, keys_version, fetched_at FROM my_game_stats
    """,
    f"""
    INSERT INTO participants(game_id, seat, team_number, character_num, game_rank)
    SELECT g.game_id, 0, g.my_team_number, g.my_character_num, g.my_game_rank
    FROM my_games g WHERE {_HAS_PARTICIPANTS}
    """,
    f"""
    INSERT INTO participants(game_id, seat, team_number, character_num, game_rank, pre_made,
                             give_up, ml_bot, is_ml_bot, bot_level)
    SELECT game_id, {_OTHER_SEAT}, team_number, character_num, game_rank, pre_made,
           give_up, ml_bot, is_ml_bot, bot_level
    FROM encounters
    """,
    f"""
    INSERT INTO participant_names(game_id, seat, nickname, nickname_norm)
    SELECT game_id, {_OTHER_SEAT}, nickname, nickname_norm FROM encounters
    """,
)

# 前の表と、新しい表から作り直した同じ形の行。どちらにも、片方だけにある行がなければ同じ
_CHECKS = {
    "自分の試合": (
        """
        SELECT game_id, start_dtm, matching_mode, matching_team_mode, season_id, my_nickname,
               my_team_number, my_game_rank, my_character_num, detail_status, detail_attempts,
               fetched_at
        FROM my_games
        """,
        """
        SELECT g.game_id, g.start_dtm, g.matching_mode, g.matching_team_mode, g.season_id,
               a.nickname, a.team_number, a.game_rank, a.character_num, g.detail_status,
               g.detail_attempts, g.fetched_at
        FROM games g JOIN account_games a ON a.game_id = g.game_id
        """,
    ),
    "自分の成績": (
        "SELECT game_id, stats_json, keys_version, fetched_at FROM my_game_stats",
        "SELECT game_id, stats_json, keys_version, fetched_at FROM account_game_stats",
    ),
    "参加者": (
        """
        SELECT game_id, nickname, nickname_norm, relation, team_number, character_num, game_rank,
               pre_made, give_up, ml_bot, is_ml_bot, bot_level
        FROM encounters
        """,
        """
        SELECT p.game_id, n.nickname, n.nickname_norm,
               IIF(p.team_number IS a.team_number, 'ally', 'enemy'), p.team_number,
               p.character_num, p.game_rank, p.pre_made, p.give_up, p.ml_bot, p.is_ml_bot,
               p.bot_level
        FROM participants p
          JOIN participant_names n ON n.game_id = p.game_id AND n.seat = p.seat
          JOIN account_games a ON a.game_id = p.game_id AND a.seat != p.seat
        """,
    ),
}


def migrateToAccounts(conn: sqlite3.Connection) -> None:
    """版5の表を、版6の表に作り替える。中身が前と違えば MigrationCheckError。

    トランザクションは呼び出し側で張る。
    """
    for statement in (*_CREATE_TABLES, *_COPY):
        conn.execute(statement)
    # 自分の名前も、参加者の名前に入れる。別のアカウントから見れば、参加者の1人になるため
    own_names = conn.execute(
        "SELECT game_id, seat, nickname FROM account_games WHERE seat IS NOT NULL"
    ).fetchall()
    conn.executemany(
        "INSERT INTO participant_names(game_id, seat, nickname, nickname_norm) VALUES (?, ?, ?, ?)",
        [(game_id, seat, name, normalizeNickname(name)) for game_id, seat, name in own_names],
    )
    for label, (old_query, new_query) in _CHECKS.items():
        _checkSameRows(conn, label, old_query, new_query)
    for table in ("encounters", "my_game_stats", "my_games"):
        conn.execute(f"DROP TABLE {table}")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise MigrationCheckError("新しい表のつながりが正しくありません")


def _checkSameRows(conn: sqlite3.Connection, label: str, old_query: str, new_query: str) -> None:
    """2つの問い合わせの行が同じかを確かめる。前の表には主キーがあり、同じ行は2つない。"""

    def count(query: str) -> int:
        return conn.execute(f"SELECT COUNT(*) FROM ({query})").fetchone()[0]

    old_count, new_count = count(old_query), count(new_query)
    missing = count(f"{old_query} EXCEPT {new_query}")
    if old_count != new_count or missing:
        raise MigrationCheckError(
            f"{label}の中身が前と違います"
            f"(前 {old_count} 行、後 {new_count} 行、違う行 {missing} 行)"
        )
