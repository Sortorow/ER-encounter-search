"""DB の読み書き。"""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from er_encounter_search.api.models import UserGameRow
from er_encounter_search.api.own_stats import OWN_STATS_KEYS_VERSION

META_MY_GAMES_BACKFILL_DONE = "my_games_backfill_done"
# 成績を後から埋めるために、試合一覧を最後まで読み切ったか(PLAN_STATS.md 4.3節)
META_OWN_STATS_BACKFILL_DONE = "own_stats_backfill_done"
META_LAST_SYNC_AT = "last_sync_at"
# 名前を取り出した言語データの URL。URL に版(日時)が入っているので、変わったら取り直す
META_L10N_PATH = "l10n_path"
# 言語データから取り出す名前の種類の版(core/game_names.py の NAMES_VERSION)。
# 種類を足したときは、URL が同じでも取り直す
META_L10N_NAMES_VERSION = "l10n_names_version"
# 戦術スキルの名前だけを更新できなかった印。次の同期で、ゲームデータの表だけを取り直す
# (core/game_names.py、PLAN_STATS.md 4.4節)
META_TACTICAL_NAMES_PENDING = "tactical_names_pending"
# データを削除した範囲(この日時より前の試合は削除済み)。「最新の情報を取得」は、この範囲の試合を
# 取り直さない。「同期」(全体)が最後まで読めたら消す(core/my_games_sync.py、core/data_deletion.py)
META_DELETED_BEFORE = "deleted_before"

DETAIL_NONE = "none"
DETAIL_PENDING = "pending"
DETAIL_COMPLETE = "complete"
DETAIL_FAILED = "failed"

# 名前の辞書(game_names)の種類
KIND_CHARACTER = "character"
KIND_ITEM = "item"
KIND_TRAIT = "trait"
KIND_SKILL = "skill"
KIND_MASTERY = "mastery"  # 熟練度(武器など)
KIND_TACTICAL = "tactical"  # 戦術スキル(番号は tacticalSkillGroup)


@dataclass(frozen=True)
class DetailTarget:
    """試合詳細を取得する対象の試合(my_games の1行のうち、必要な列)。"""

    game_id: int
    start_dtm: str
    my_nickname: str
    my_team_number: int


@dataclass(frozen=True)
class EncounterRow:
    """encounters テーブルの1行。"""

    game_id: int
    nickname: str
    nickname_norm: str
    relation: str  # 'ally' か 'enemy'
    team_number: int | None
    character_num: int | None
    game_rank: int | None
    pre_made: int | None
    give_up: int | None
    ml_bot: bool | None
    is_ml_bot: bool | None
    bot_level: int | None


@dataclass(frozen=True)
class GameRangeSummary:
    """ある日時より前(または全部)の試合と、その参加者の件数。"""

    game_count: int
    encounter_count: int  # 参加者の延べ人数(bot を含む)
    player_count: int  # 異なるニックネームの数
    older_than_count: int  # game_count のうち、older_than より前の試合の数


def getMeta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else None


def setMeta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def deleteMeta(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM meta WHERE key = ?", (key,))


def summarizeGamesBefore(
    conn: sqlite3.Connection, before: str | None, older_than: str
) -> GameRangeSummary:
    """開始日時が before より前の試合(None なら全部)と、その参加者を数える。

    日時はオフセット付きの ISO 8601。文字列ではなく unixepoch() で比べる。
    """
    condition = "TRUE" if before is None else "unixepoch(g.start_dtm) < unixepoch(:before)"
    params = {"before": before, "older_than": older_than}
    games = conn.execute(
        f"""
        SELECT COUNT(*) AS games,
               COALESCE(SUM(unixepoch(g.start_dtm) < unixepoch(:older_than)), 0) AS older
        FROM my_games AS g
        WHERE {condition}
        """,
        params,
    ).fetchone()
    encounters = conn.execute(
        f"""
        SELECT COUNT(*) AS rows, COUNT(DISTINCT e.nickname) AS players
        FROM encounters AS e JOIN my_games AS g ON g.game_id = e.game_id
        WHERE {condition}
        """,
        params,
    ).fetchone()
    return GameRangeSummary(
        game_count=games["games"],
        encounter_count=encounters["rows"],
        player_count=encounters["players"],
        older_than_count=games["older"],
    )


def deleteMyGamesBefore(conn: sqlite3.Connection, before: str | None) -> int:
    """開始日時が before より前の試合(None なら全部)を消し、消した数を返す。

    参加者(encounters)は、外部キーの ON DELETE CASCADE で一緒に消える。
    トランザクションは呼び出し側で張る。
    """
    if before is None:
        cursor = conn.execute("DELETE FROM my_games")
    else:
        cursor = conn.execute(
            "DELETE FROM my_games WHERE unixepoch(start_dtm) < unixepoch(?)", (before,)
        )
    return cursor.rowcount


def findExistingGameIds(conn: sqlite3.Connection, game_ids: Iterable[int]) -> set[int]:
    """指定した game_id のうち、すでに my_games にあるものを返す。"""
    ids = list(set(game_ids))
    if not ids:
        return set()
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT game_id FROM my_games WHERE game_id IN ({placeholders})", ids
    ).fetchall()
    return {row["game_id"] for row in rows}


def insertMyGames(
    conn: sqlite3.Connection, rows: Iterable[UserGameRow], fetched_at: str
) -> list[int]:
    """自分の試合の行を保存し、新しく追加した game_id を返す。

    既存の行は更新しない(detail_status などを上書きしないため)。
    """
    inserted: list[int] = []
    for row in rows:
        cursor = conn.execute(
            """
            INSERT INTO my_games(
              game_id, start_dtm, matching_mode, matching_team_mode, season_id,
              my_nickname, my_team_number, my_game_rank, my_character_num, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(game_id) DO NOTHING
            """,
            (
                row.game_id,
                row.start_dtm,
                row.matching_mode,
                row.matching_team_mode,
                row.season_id,
                row.nickname,
                row.team_number,
                row.game_rank,
                row.character_num,
                fetched_at,
            ),
        )
        if cursor.rowcount == 1:
            inserted.append(row.game_id)
    return inserted


def countMyGames(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM my_games").fetchone()["n"]


def findGameIdsWithStats(conn: sqlite3.Connection, game_ids: Iterable[int]) -> set[int]:
    """指定した game_id のうち、成績を保存済みのものを返す。"""
    ids = list(set(game_ids))
    if not ids:
        return set()
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT game_id FROM my_game_stats WHERE game_id IN ({placeholders})", ids
    ).fetchall()
    return {row["game_id"] for row in rows}


def insertMyGameStats(
    conn: sqlite3.Connection, rows: Iterable[UserGameRow], fetched_at: str
) -> int:
    """試合の行の成績(own_stats)を保存し、保存した数を返す。

    成績を取り出していない行(own_stats が None)と、保存済みの試合は飛ばす(上書きしない)。
    試合が my_games にないと、外部キーの制約で失敗する。
    """
    saved = 0
    for row in rows:
        if row.own_stats is None:
            continue
        cursor = conn.execute(
            """
            INSERT INTO my_game_stats(game_id, stats_json, keys_version, fetched_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(game_id) DO NOTHING
            """,
            (
                row.game_id,
                json.dumps(
                    row.own_stats, ensure_ascii=False, separators=(",", ":"), sort_keys=True
                ),
                OWN_STATS_KEYS_VERSION,
                fetched_at,
            ),
        )
        saved += cursor.rowcount
    return saved


def loadMyGameStats(conn: sqlite3.Connection, game_id: int) -> dict[str, Any] | None:
    """保存した成績を返す。保存していなければ None。"""
    row = conn.execute(
        "SELECT stats_json FROM my_game_stats WHERE game_id = ?", (game_id,)
    ).fetchone()
    return json.loads(row["stats_json"]) if row is not None else None


def countMyGameStats(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM my_game_stats").fetchone()["n"]


def selectDetailTargets(
    conn: sqlite3.Connection, target_modes: Iterable[int], max_attempts: int
) -> list[DetailTarget]:
    """試合詳細を取得する対象を、古い順に返す(PLAN.md 4.2節の手順2)。

    対象: モードが target_modes に含まれ、詳細がまだないか保留中、
    または失敗したが失敗回数が max_attempts 未満の試合。
    """
    modes = sorted(set(target_modes))
    if not modes:
        return []
    placeholders = ",".join("?" for _ in modes)
    rows = conn.execute(
        f"""
        SELECT game_id, start_dtm, my_nickname, my_team_number
        FROM my_games
        WHERE matching_mode IN ({placeholders})
          AND (detail_status IN (?, ?) OR (detail_status = ? AND detail_attempts < ?))
        ORDER BY unixepoch(start_dtm), game_id
        """,
        (*modes, DETAIL_NONE, DETAIL_PENDING, DETAIL_FAILED, max_attempts),
    ).fetchall()
    return [
        DetailTarget(row["game_id"], row["start_dtm"], row["my_nickname"], row["my_team_number"])
        for row in rows
    ]


def _boolToInt(value: bool | None) -> int | None:
    return None if value is None else int(value)


def replaceEncounters(
    conn: sqlite3.Connection, game_id: int, encounters: Iterable[EncounterRow]
) -> None:
    """その試合の参加者を入れ替える(DELETE してから INSERT)。

    同じ試合を取り直しても主キーが衝突しないようにするため。トランザクションは呼び出し側で張る。
    """
    conn.execute("DELETE FROM encounters WHERE game_id = ?", (game_id,))
    conn.executemany(
        """
        INSERT INTO encounters(
          game_id, nickname, nickname_norm, relation, team_number, character_num,
          game_rank, pre_made, give_up, ml_bot, is_ml_bot, bot_level
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                game_id,
                row.nickname,
                row.nickname_norm,
                row.relation,
                row.team_number,
                row.character_num,
                row.game_rank,
                row.pre_made,
                row.give_up,
                _boolToInt(row.ml_bot),
                _boolToInt(row.is_ml_bot),
                row.bot_level,
            )
            for row in encounters
        ],
    )


def setDetailStatus(conn: sqlite3.Connection, game_id: int, status: str) -> None:
    conn.execute("UPDATE my_games SET detail_status = ? WHERE game_id = ?", (status, game_id))


def markDetailFailed(conn: sqlite3.Connection, game_id: int) -> None:
    """詳細の取得に失敗したことを記録し、失敗回数を1増やす。"""
    conn.execute(
        "UPDATE my_games SET detail_status = ?, detail_attempts = detail_attempts + 1 "
        "WHERE game_id = ?",
        (DETAIL_FAILED, game_id),
    )


def countEncounters(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM encounters").fetchone()["n"]


def replaceGameNames(
    conn: sqlite3.Connection, names_by_kind: Mapping[str, Mapping[int, str]], l10n_path: str
) -> None:
    """名前をすべての種類で入れ替え、取り出し元の URL を記録する。

    names_by_kind にない種類の名前は消える。
    トランザクションは呼び出し側で張る(名前と URL が食い違わないようにするため)。
    """
    conn.execute("DELETE FROM game_names")
    conn.executemany(
        "INSERT INTO game_names(kind, code, name) VALUES (?, ?, ?)",
        [
            (kind, code, name)
            for kind, names in sorted(names_by_kind.items())
            for code, name in sorted(names.items())
        ],
    )
    setMeta(conn, META_L10N_PATH, l10n_path)


def replaceGameNamesOfKind(conn: sqlite3.Connection, kind: str, names: Mapping[int, str]) -> None:
    """1つの種類の名前だけを入れ替える。ほかの種類と、取り出し元の URL は変えない。"""
    conn.execute("DELETE FROM game_names WHERE kind = ?", (kind,))
    conn.executemany(
        "INSERT INTO game_names(kind, code, name) VALUES (?, ?, ?)",
        [(kind, code, name) for code, name in sorted(names.items())],
    )


def loadGameNames(conn: sqlite3.Connection, kind: str) -> dict[int, str]:
    rows = conn.execute("SELECT code, name FROM game_names WHERE kind = ?", (kind,)).fetchall()
    return {row["code"]: row["name"] for row in rows}


def countGameNames(conn: sqlite3.Connection, kind: str) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM game_names WHERE kind = ?", (kind,)).fetchone()[
        "n"
    ]


def loadCharacterNames(conn: sqlite3.Connection) -> dict[int, str]:
    return loadGameNames(conn, KIND_CHARACTER)


def countCharacterNames(conn: sqlite3.Connection) -> int:
    return countGameNames(conn, KIND_CHARACTER)
