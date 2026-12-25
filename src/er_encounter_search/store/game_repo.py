"""自分の試合(my_games)と、自分の成績(my_game_stats)の読み書き。"""

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from er_encounter_search.api import own_stats
from er_encounter_search.api.models import UserGameRow
from er_encounter_search.store.db import toJson
from er_encounter_search.store.game_filter import GameFilter, whereClause
from er_encounter_search.store.name_repo import joinCharacterName

# 試合詳細(参加者)の取得の状態
DETAIL_NONE = "none"
DETAIL_PENDING = "pending"
DETAIL_COMPLETE = "complete"
DETAIL_FAILED = "failed"
# detail_attempts は失敗した回数。complete の試合でこの値なら、参加者の一部の行を読めなかった印
DETAIL_ATTEMPTS_PARTIAL = -1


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
class GameRangeSummary:
    """条件に合う試合と、その参加者の件数。"""

    game_count: int
    encounter_count: int  # 参加者の延べ人数(bot を含む)
    player_count: int  # 異なるニックネームの数
    older_than_count: int  # game_count のうち、older_than より前の試合の数


@dataclass(frozen=True)
class GameListItem:
    """自分の試合の1件(一覧の1行)。"""

    game_id: int
    start_dtm: str
    matching_mode: int
    my_character_num: int | None
    my_character_name: str | None  # 名前を取得していない番号なら None
    my_game_rank: int | None
    detail_status: str  # DETAIL_NONE など(DB の値のまま)
    detail_attempts: int


@dataclass(frozen=True)
class CharacterCount:
    """自分が使ったキャラと、そのキャラを使った試合の数。"""

    character_num: int
    name: str | None  # 名前を取得していない番号なら None
    games: int


@dataclass(frozen=True)
class RankedGame:
    """自分の順位がある試合の1件(成績の集計に使う)。"""

    game_id: int
    start_dtm: str
    my_character_num: int | None
    my_rank: int
    has_stats: bool = False
    # 頼まれた成績のキーの値(成績がない、または数値でなければ None)
    numbers: tuple[float | None, ...] = ()
    pre_made: int | None = None  # パーティの人数。1以上の整数でなければ None


@dataclass(frozen=True)
class GameStatValue:
    """自分の成績がある試合の1件と、頼まれた1つのキーの値。"""

    game_id: int
    has_participants: bool  # 参加者を取得済みか
    value: Any  # そのキーがなければ None


@dataclass(frozen=True)
class RpGame:
    """Rank の試合の1件と、RP の値(成績がない、または数値でなければ None)。"""

    game_id: int
    start_dtm: str
    my_character_num: int | None
    my_character_name: str | None  # 名前を取得していない番号なら None
    my_game_rank: int | None
    rp_before: int | None
    rp_after: int | None
    gain: int | None  # 増減(gain_in_game + entry_cost)
    gain_in_game: int | None  # 試合の成績で増えた分
    entry_cost: int | None  # 参加費(負の値)


# RpGame の項目と、成績のキー
_RP_KEYS = {
    "rp_before": "mmrBefore",
    "rp_after": "mmrAfter",
    "gain": "mmrGain",
    "gain_in_game": "mmrGainInGame",
    "entry_cost": "mmrLossEntryCost",
}


# ---- 一覧と集計のもと ----


def listMyGames(conn: sqlite3.Connection, game_filter: GameFilter) -> list[GameListItem]:
    """条件に合う自分の試合を、新しい順に返す。"""
    return [game for game, _stats in _selectGames(conn, game_filter, with_stats=False)]


def iterMyGamesWithStats(
    conn: sqlite3.Connection, game_filter: GameFilter
) -> Iterator[tuple[GameListItem, dict[str, Any] | None]]:
    """条件に合う自分の試合と、自分の成績(保存していなければ None)を、新しい順に1件ずつ返す。

    成績は1試合で数十の値があるので、全部の試合の分を一度に展開しない(1万試合で2割遅くなる)。
    """
    return _selectGames(conn, game_filter, with_stats=True)


def _selectGames(
    conn: sqlite3.Connection, game_filter: GameFilter, *, with_stats: bool
) -> Iterator[tuple[GameListItem, dict[str, Any] | None]]:
    conditions, params = game_filter.toSql()
    rows = conn.execute(
        f"""
        SELECT {_LIST_COLUMNS}, {"s.stats_json" if with_stats else "NULL"} AS stats_json
        FROM my_games g
          {joinCharacterName("g.my_character_num")}
          {"LEFT JOIN my_game_stats s ON s.game_id = g.game_id" if with_stats else ""}
        {whereClause(conditions)}
        ORDER BY unixepoch(g.start_dtm) DESC, g.game_id DESC
        """,
        params,
    ).fetchall()
    return (
        (
            _toGameListItem(row),
            None if row["stats_json"] is None else _loadStatsJson(row["stats_json"]),
        )
        for row in rows
    )


def findMyGame(conn: sqlite3.Connection, game_id: int) -> GameListItem | None:
    """その試合が my_games にあれば返す(検索のタブから移るときに使う)。"""
    row = conn.execute(
        f"""
        SELECT {_LIST_COLUMNS}
        FROM my_games g
          {joinCharacterName("g.my_character_num")}
        WHERE g.game_id = ?
        """,
        (game_id,),
    ).fetchone()
    return None if row is None else _toGameListItem(row)


def listMyCharacters(conn: sqlite3.Connection, game_filter: GameFilter) -> list[CharacterCount]:
    """条件に合う試合で使ったキャラを、試合の多い順に返す(同じ数なら番号の順)。"""
    conditions, params = game_filter.toSql()
    rows = conn.execute(
        f"""
        SELECT g.my_character_num AS character_num, cn.name AS name, COUNT(*) AS games
        FROM my_games g
          {joinCharacterName("g.my_character_num")}
        {whereClause([*conditions, "g.my_character_num IS NOT NULL"])}
        GROUP BY g.my_character_num
        ORDER BY games DESC, g.my_character_num
        """,
        params,
    ).fetchall()
    return [CharacterCount(row["character_num"], row["name"], row["games"]) for row in rows]


def listRankedGames(
    conn: sqlite3.Connection,
    game_filter: GameFilter,
    *,
    number_keys: Sequence[str],
    require_participants: bool,
) -> list[RankedGame]:
    """条件に合う試合のうち、自分の順位があるものを返す(順番は決めない)。

    number_keys: 値を取り出す成績のキー(RankedGame.numbers は、この順)。
    require_participants: 参加者を取得済みの試合だけにするか。
    """
    conditions, params = game_filter.toSql()
    conditions.append("g.my_game_rank IS NOT NULL")
    if require_participants:
        conditions.append(f"g.detail_status = '{DETAIL_COMPLETE}'")
    extracted = "".join(
        f", {_statValue(key, ('integer', 'real'))} AS value{index}"
        for index, key in enumerate(number_keys)
    )
    rows = conn.execute(
        f"""
        SELECT g.game_id, g.start_dtm, g.my_character_num, g.my_game_rank,
               s.game_id IS NOT NULL AS has_stats,
               {_statValue("preMade", ("integer",))} AS pre_made
               {extracted}
        FROM my_games g
          LEFT JOIN my_game_stats s ON s.game_id = g.game_id
        {whereClause(conditions)}
        """,
        params,
    ).fetchall()
    return [
        RankedGame(
            game_id=row["game_id"],
            start_dtm=row["start_dtm"],
            my_character_num=row["my_character_num"],
            my_rank=row["my_game_rank"],
            has_stats=bool(row["has_stats"]),
            numbers=tuple(_toFloat(row[f"value{index}"]) for index in range(len(number_keys))),
            # 人数は1以上の整数だけ(0 は bot の値)
            pre_made=row["pre_made"] if (row["pre_made"] or 0) >= 1 else None,
        )
        for row in rows
    ]


def listRpGames(conn: sqlite3.Connection, game_filter: GameFilter) -> list[RpGame]:
    """条件に合う試合と、その RP の値を、古い順に返す(Rank だけにするのは呼び出し側)。"""
    conditions, params = game_filter.toSql()
    values = "".join(f", {_statValue(key, ('integer',))} AS {n}" for n, key in _RP_KEYS.items())
    rows = conn.execute(
        f"""
        SELECT g.game_id, g.start_dtm, g.my_character_num, cn.name AS my_character_name,
               g.my_game_rank{values}
        FROM my_games g
          LEFT JOIN my_game_stats s ON s.game_id = g.game_id
          {joinCharacterName("g.my_character_num")}
        {whereClause(conditions)}
        ORDER BY unixepoch(g.start_dtm), g.game_id
        """,
        params,
    ).fetchall()
    return [RpGame(**dict(row)) for row in rows]


def listStatValues(
    conn: sqlite3.Connection, game_filter: GameFilter, key: str
) -> list[GameStatValue]:
    """条件に合う試合のうち、自分の成績があるものと、成績の key の値を返す(順番は決めない)。

    成績の JSON を全部読むと時間がかかるので、使う値だけを SQLite に取り出させる。
    """
    conditions, params = game_filter.toSql()
    rows = conn.execute(
        f"""
        SELECT g.game_id, g.detail_status, s.stats_json -> '$.{key}' AS value_json
        FROM my_games g JOIN my_game_stats s ON s.game_id = g.game_id
        {whereClause(conditions)}
        """,
        params,
    ).fetchall()
    return [
        GameStatValue(
            game_id=row["game_id"],
            has_participants=row["detail_status"] == DETAIL_COMPLETE,
            value=None if row["value_json"] is None else json.loads(row["value_json"]),
        )
        for row in rows
    ]


def _statValue(key: str, types: tuple[str, ...]) -> str:
    """成績の key の値を取り出す SQL の式。JSON の型が types のどれかでなければ NULL にする。

    json_extract は JSON の true と false を 1 と 0 にして返すので、そのままでは数値と区別できない。
    そのため json_type で型を見る。
    """
    path = f"'$.{key}'"
    kinds = ", ".join(f"'{kind}'" for kind in types)
    return (
        f"CASE WHEN json_type(s.stats_json, {path}) IN ({kinds}) "
        f"THEN json_extract(s.stats_json, {path}) END"
    )


def _toFloat(value: int | float | None) -> float | None:
    return None if value is None else float(value)


def _loadStatsJson(text: str) -> dict[str, Any]:
    stats = json.loads(text)
    return stats if isinstance(stats, dict) else {}


_LIST_COLUMNS = """
    g.game_id, g.start_dtm, g.matching_mode, g.my_character_num, cn.name AS my_character_name,
    g.my_game_rank, g.detail_status, g.detail_attempts
"""


def _toGameListItem(row: sqlite3.Row) -> GameListItem:
    return GameListItem(
        game_id=row["game_id"],
        start_dtm=row["start_dtm"],
        matching_mode=row["matching_mode"],
        my_character_num=row["my_character_num"],
        my_character_name=row["my_character_name"],
        my_game_rank=row["my_game_rank"],
        detail_status=row["detail_status"],
        detail_attempts=row["detail_attempts"],
    )


# ---- 件数と削除 ----


def countMyGames(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM my_games").fetchone()["n"]


def summarizeGames(
    conn: sqlite3.Connection, game_filter: GameFilter, *, older_than: str
) -> GameRangeSummary:
    """条件に合う試合と、その参加者を数える。"""
    conditions, params = game_filter.toSql()
    where = whereClause(conditions)
    games = conn.execute(
        f"""
        SELECT COUNT(*) AS games,
               COALESCE(SUM(unixepoch(g.start_dtm) < unixepoch(:older_than)), 0) AS older
        FROM my_games g
        {where}
        """,
        params | {"older_than": older_than},
    ).fetchone()
    encounters = conn.execute(
        f"""
        SELECT COUNT(*) AS rows, COUNT(DISTINCT e.nickname) AS players
        FROM encounters e JOIN my_games g ON g.game_id = e.game_id
        {where}
        """,
        params,
    ).fetchone()
    return GameRangeSummary(
        game_count=games["games"],
        encounter_count=encounters["rows"],
        player_count=encounters["players"],
        older_than_count=games["older"],
    )


def deleteMyGames(conn: sqlite3.Connection, game_filter: GameFilter) -> int:
    """条件に合う試合を消し、消した数を返す。

    参加者(encounters)と自分の成績(my_game_stats)は、外部キーの ON DELETE CASCADE で一緒に消える。
    トランザクションは呼び出し側で張る。
    """
    conditions, params = game_filter.toSql()
    return conn.execute(f"DELETE FROM my_games AS g {whereClause(conditions)}", params).rowcount


# ---- 試合の保存 ----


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


# ---- 自分の成績の保存 ----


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
            (row.game_id, toJson(stats), version, fetched_at),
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


# ---- 試合詳細の取得の状態 ----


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
