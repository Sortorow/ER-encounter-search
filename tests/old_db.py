"""前の版の DB を作る関数。形を新しくするテストで使う。値はすべて偽。

今のソースで作った DB を削るのではなく、その版までの SQL で作る(実際の前の版と同じ形になる)。
"""

import json
import sqlite3
from pathlib import Path

from er_encounter_search.normalize import normalizeNickname
from er_encounter_search.store import db

GAME_IDS = (1, 2, 3, 4)
STATS = {"playerKill": 3, "preMade": 2, "mmrBefore": 100, "mmrAfter": 120}


def makeOldDb(path: Path, version: int, *, last_nickname: str = "MyPlayer") -> None:
    """その版の DB を作る。試合は4件(取得済みが2件、未取得と失敗が1件ずつ)。

    2試合目には、読み方の違う行(チームが分からない人、bot)を入れる。
    """
    conn = sqlite3.connect(str(path), autocommit=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    for number in range(1, version + 1):
        for statement in db._MIGRATIONS[number]:
            conn.execute(statement)
    meta = {
        "schema_version": str(version),
        "last_sync_at": "2026-12-15T11:00:00+09:00",
        "deleted_before": "2026-10-01T00:00:00+09:00",
        "detail_read_version": "1",
        "my_games_backfill_done": "1",
    }
    if version >= 4:
        meta["list_read_version"] = "1.1"
    conn.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
    statuses = ("complete", "complete", "none", "failed") if version >= 2 else ("none",) * 4
    conn.executemany(
        "INSERT INTO my_games VALUES (?, ?, ?, 3, 31, ?, 1, ?, 10, ?, ?, 'T')",
        [
            (
                game_id,
                f"2026-12-{game_id:02}T21:00:00+09:00",
                2 if game_id % 2 else 3,
                last_nickname if game_id == 4 else "MyPlayer",
                game_id + 1,
                status,
                2 if status == "failed" else 0,
            )
            for game_id, status in zip(GAME_IDS, statuses, strict=True)
        ],
    )
    if version >= 2:
        others = [
            (1, "Ａｌｌｙ１", "ally", 1, 20, 2, 0),
            (1, "Enemy1", "enemy", 2, 21, 3, 0),
            (1, "Shared", "enemy", 2, 22, 3, 0),
            (2, "Shared", "ally", 1, 22, 3, 0),
            (2, "NoTeam", "enemy", None, None, None, 0),
            (2, "Bot1", "enemy", 3, 23, 4, 1),
        ]
        conn.executemany(
            "INSERT INTO encounters VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, ?, NULL, 0)",
            [(g, n, normalizeNickname(n), *rest) for g, n, *rest in others],
        )
    if version in (3, 4):
        conn.execute("INSERT INTO character_names VALUES (10, 'キャラA')")
    if version >= 4:
        conn.executemany(
            "INSERT INTO my_game_stats VALUES (?, ?, 1, 'T')",
            [(game_id, json.dumps(STATS)) for game_id in (1, 2, 3)],
        )
    if version >= 5:
        conn.execute("INSERT INTO game_names VALUES ('character', 10, 'キャラA')")
    conn.close()


def dumpDb(path: Path) -> list[str]:
    """DB の中身の全部(前と同じかを比べる)。"""
    conn = sqlite3.connect(str(path))
    try:
        return list(conn.iterdump())
    finally:
        conn.close()
