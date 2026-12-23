"""DB の読み書き。"""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from er_encounter_search.api import own_stats
from er_encounter_search.api.models import UserGameRow

# 試合一覧を最後まで読み切ったときの、読み方の版(core/my_games_sync.py)。今の版と違えば
# (まだ読み切っていないときを含む)、次の同期で最後まで読む
META_LIST_READ_VERSION = "list_read_version"
# 上の版にまとめる前の印。もう読まないので、一覧を読み切ったときに消す
LEGACY_LIST_READ_KEYS = ("my_games_backfill_done", "own_stats_backfill_done")
# 試合詳細の取り直しを終えたときの、読み方の版(core/encounter_sync.py)
META_DETAIL_READ_VERSION = "detail_read_version"
# API に後から増えたキーの名前と型(JSON の辞書。値は残さない。api/own_stats.py)
META_UNKNOWN_FIELDS = "unknown_fields"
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
# detail_attempts は失敗した回数。complete の試合でこの値なら、参加者の一部の行を読めなかった印
DETAIL_ATTEMPTS_PARTIAL = -1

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
    # 取得済みだが、参加者の一部を読めなかったので取り直す試合か
    is_partial: bool = False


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


def findGameIdsWithCurrentStats(conn: sqlite3.Connection, game_ids: Iterable[int]) -> set[int]:
    """指定した game_id のうち、成績を今の許可リストの版で保存済みのものを返す。"""
    ids = list(set(game_ids))
    if not ids:
        return set()
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT game_id FROM my_game_stats "
        f"WHERE game_id IN ({placeholders}) AND keys_version >= ?",
        (*ids, own_stats.OWN_STATS_KEYS_VERSION),
    ).fetchall()
    return {row["game_id"] for row in rows}


def saveMyGameStats(conn: sqlite3.Connection, rows: Iterable[UserGameRow], fetched_at: str) -> int:
    """試合の行の成績(own_stats)を保存し、保存した数を返す。

    成績を取り出していない行(own_stats が None)と、今の許可リストの版で保存済みの試合は飛ばす。
    古い版で保存した試合は、新しい値を合わせる(今の応答にないキーも、前の値を残す)。
    試合が my_games にないと、外部キーの制約で失敗する。
    """
    version = own_stats.OWN_STATS_KEYS_VERSION
    saved = 0
    for row in rows:
        if row.own_stats is None:
            continue
        existing = conn.execute(
            "SELECT stats_json, keys_version FROM my_game_stats WHERE game_id = ?", (row.game_id,)
        ).fetchone()
        stats = row.own_stats
        if existing is not None:
            if existing["keys_version"] >= version:
                continue
            stats = {**json.loads(existing["stats_json"]), **stats}
        conn.execute(
            """
            INSERT INTO my_game_stats(game_id, stats_json, keys_version, fetched_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
              stats_json = excluded.stats_json,
              keys_version = excluded.keys_version,
              fetched_at = excluded.fetched_at
            """,
            (row.game_id, _toJson(stats), version, fetched_at),
        )
        saved += 1
    return saved


def loadMyGameStats(conn: sqlite3.Connection, game_id: int) -> dict[str, Any] | None:
    """保存した成績を返す。保存していなければ None。"""
    row = conn.execute(
        "SELECT stats_json FROM my_game_stats WHERE game_id = ?", (game_id,)
    ).fetchone()
    return json.loads(row["stats_json"]) if row is not None else None


def countMyGameStats(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM my_game_stats").fetchone()["n"]


def loadUnknownFields(conn: sqlite3.Connection) -> dict[str, str]:
    """API に後から増えたキーの名前と型を返す。今の版が知っているキーは除く。"""
    text = getMeta(conn, META_UNKNOWN_FIELDS)
    if text is None:
        return {}
    return {
        key: type_name
        for key, type_name in json.loads(text).items()
        if not own_stats.isKnownKey(key)
    }


def recordUnknownFields(conn: sqlite3.Connection, fields: dict[str, str]) -> None:
    """知らないキーの名前と型を、これまでの記録に足す。増えていなければ書かない。"""
    recorded = loadUnknownFields(conn)
    merged = own_stats.mergeUnknownFields(recorded, fields)
    if merged != recorded:
        setMeta(conn, META_UNKNOWN_FIELDS, _toJson(merged))


def _toJson(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def selectDetailTargets(
    conn: sqlite3.Connection,
    target_modes: Iterable[int],
    max_attempts: int,
    *,
    include_partial: bool = False,
) -> list[DetailTarget]:
    """試合詳細を取得する対象を、古い順に返す(PLAN.md 4.2節の手順2)。

    対象: モードが target_modes に含まれ、詳細がまだないか保留中、
    または失敗したが失敗回数が max_attempts 未満の試合。
    include_partial が True なら、参加者の一部を読めなかった取得済みの試合も含める。
    """
    modes = sorted(set(target_modes))
    if not modes:
        return []
    placeholders = ",".join("?" for _ in modes)
    rows = conn.execute(
        f"""
        SELECT game_id, start_dtm, my_nickname, my_team_number,
               detail_status = ? AS is_partial
        FROM my_games
        WHERE matching_mode IN ({placeholders})
          AND (detail_status IN (?, ?)
               OR (detail_status = ? AND detail_attempts < ?)
               OR (? AND detail_status = ? AND detail_attempts = ?))
        ORDER BY unixepoch(start_dtm), game_id
        """,
        (
            DETAIL_COMPLETE,
            *modes,
            DETAIL_NONE,
            DETAIL_PENDING,
            DETAIL_FAILED,
            max_attempts,
            include_partial,
            DETAIL_COMPLETE,
            DETAIL_ATTEMPTS_PARTIAL,
        ),
    ).fetchall()
    return [
        DetailTarget(
            row["game_id"],
            row["start_dtm"],
            row["my_nickname"],
            row["my_team_number"],
            bool(row["is_partial"]),
        )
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


def setDetailComplete(conn: sqlite3.Connection, game_id: int, *, partial: bool) -> None:
    """詳細を取得済みにする。partial は、参加者の一部の行を読めなかったとき True。"""
    conn.execute(
        """
        UPDATE my_games
        SET detail_status = ?, detail_attempts = IIF(?, ?, MAX(detail_attempts, 0))
        WHERE game_id = ?
        """,
        (DETAIL_COMPLETE, partial, DETAIL_ATTEMPTS_PARTIAL, game_id),
    )


def resetDetailFailures(conn: sqlite3.Connection) -> None:
    """失敗した試合の失敗回数を0に戻す(あきらめた試合も、もう一度取得の対象にする)。"""
    conn.execute(
        "UPDATE my_games SET detail_attempts = 0 WHERE detail_status = ?", (DETAIL_FAILED,)
    )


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
