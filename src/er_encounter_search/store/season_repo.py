"""シーズンの表(seasons)の読み書き。docs/PLAN_STATS.md 5.1節。"""

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Season:
    """シーズン(プレシーズンも、別の1つのシーズン)。

    name は API の内部の名前(画面に出す名前は display.formatSeason)。日時はオフセット付きの
    ISO 8601 で、始まりは含み、終わりは含まない。
    """

    season_id: int
    name: str
    start_dtm: str
    end_dtm: str


_COLUMNS = "s.season_id, s.name, s.start_dtm, s.end_dtm"


def saveSeasons(conn: sqlite3.Connection, seasons: Iterable[Season]) -> None:
    """シーズンを足す。すでにあるものは、新しい値にする(期間は後から変わることがある)。"""
    conn.executemany(
        """
        INSERT INTO seasons(season_id, name, start_dtm, end_dtm) VALUES (?, ?, ?, ?)
        ON CONFLICT(season_id) DO UPDATE SET
          name = excluded.name, start_dtm = excluded.start_dtm, end_dtm = excluded.end_dtm
        """,
        [(s.season_id, s.name, s.start_dtm, s.end_dtm) for s in seasons],
    )


def findSeasonAt(conn: sqlite3.Connection, moment: str) -> Season | None:
    """その日時のシーズン。どのシーズンでもなければ(切り替わりのメンテナンス中など)None。"""
    row = conn.execute(
        f"""
        SELECT {_COLUMNS} FROM seasons s
        WHERE unixepoch(s.start_dtm) <= unixepoch(:moment)
          AND unixepoch(:moment) < unixepoch(s.end_dtm)
        ORDER BY s.season_id DESC LIMIT 1
        """,
        {"moment": moment},
    ).fetchone()
    return Season(**dict(row)) if row is not None else None


def listPlayedSeasons(conn: sqlite3.Connection, *, account_id: int) -> list[Season]:
    """そのアカウントの試合があるシーズンを、新しい順に返す。

    試合の seasonId は使わない(Normal の試合では 0 のため)。
    """
    rows = conn.execute(
        f"""
        SELECT {_COLUMNS} FROM seasons s
        WHERE EXISTS (
          SELECT 1 FROM games g JOIN account_games a ON a.game_id = g.game_id
          WHERE a.account_id = ?
            AND unixepoch(g.start_dtm) >= unixepoch(s.start_dtm)
            AND unixepoch(g.start_dtm) < unixepoch(s.end_dtm)
        )
        ORDER BY unixepoch(s.start_dtm) DESC
        """,
        (account_id,),
    )
    return [Season(**dict(row)) for row in rows]


def listSeasonsWithoutFinalRank(
    conn: sqlite3.Connection, *, account_id: int, matching_mode: int, ended_by: str
) -> list[Season]:
    """そのアカウントの、最後の順位をまだ記録していないシーズンを、古い順に返す。

    ended_by までに終わっていて、そのモードの試合があるシーズンだけを返す。
    """
    rows = conn.execute(
        f"""
        SELECT {_COLUMNS} FROM seasons s
        WHERE unixepoch(s.end_dtm) <= unixepoch(:ended_by)
          AND NOT EXISTS (
            SELECT 1 FROM rank_records r
            WHERE r.account_id = :account_id AND r.season_id = s.season_id AND r.is_final
          )
          AND EXISTS (
            SELECT 1 FROM games g JOIN account_games a ON a.game_id = g.game_id
            WHERE a.account_id = :account_id AND g.matching_mode = :matching_mode
              AND unixepoch(g.start_dtm) >= unixepoch(s.start_dtm)
              AND unixepoch(g.start_dtm) < unixepoch(s.end_dtm)
          )
        ORDER BY unixepoch(s.start_dtm)
        """,
        {"account_id": account_id, "matching_mode": matching_mode, "ended_by": ended_by},
    )
    return [Season(**dict(row)) for row in rows]
