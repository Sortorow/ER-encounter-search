"""方式A: ローカル検索。docs/PLAN.md 4.3節。

- 入力を normalizeNickname で正規化し、LIKE の特殊文字(\\、%、_)をエスケープして部分一致で探す。
- exclude_bots が True なら、bot の行(mlbot か isMLBot が true)を除く。
- 日時の比較は、文字列ではなく unixepoch() で行う(オフセットの違う値が混ざっても正しく並べるため)。
"""

import sqlite3
from dataclasses import dataclass

from er_encounter_search.core.normalize import normalizeNickname

DEFAULT_LIMIT = 200

# bot の行を除く条件。:exclude_bots が 1 のときだけ効く(値がない行は bot ではないとみなす)
BOT_FILTER = "(:exclude_bots = 0 OR (COALESCE(e.ml_bot, 0) = 0 AND COALESCE(e.is_ml_bot, 0) = 0))"


@dataclass(frozen=True)
class PlayerSummary:
    """ニックネーム単位の要約(検索結果の1行)。"""

    nickname: str
    ally_count: int
    enemy_count: int
    last_met: str  # 最後に同じ試合にいた試合の開始日時(オフセット付きの ISO 8601)


@dataclass(frozen=True)
class EncounterDetail:
    """その人と同じだった試合の1件。"""

    game_id: int
    start_dtm: str
    matching_mode: int
    relation: str  # 'ally' か 'enemy'
    character_num: int | None  # その人のキャラクター
    game_rank: int | None  # その人の順位
    pre_made: int | None  # その人のパーティの人数(1 ならソロ)
    my_character_num: int | None
    my_game_rank: int | None
    # その人のキャラクター名。名前を取得していない番号なら None
    character_name: str | None = None


def escapeLike(text: str) -> str:
    """LIKE の特殊文字を、ESCAPE '\\' 用にエスケープする。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def searchPlayers(
    conn: sqlite3.Connection, query: str, *, exclude_bots: bool, limit: int = DEFAULT_LIMIT
) -> list[PlayerSummary]:
    """ニックネームの一部で検索し、ニックネーム単位の要約を返す。

    並び順は、入力と完全に一致する名前(正規化後)を先頭にし、残りは最後に会った日時の新しい順。
    入力が空(正規化後)なら、何も返さない。
    """
    normalized = normalizeNickname(query)
    if not normalized:
        return []
    rows = conn.execute(
        f"""
        SELECT e.nickname,
               SUM(e.relation = 'ally')                    AS ally_count,
               SUM(e.relation = 'enemy')                   AS enemy_count,
               SUM(e.nickname_norm = :normalized) > 0      AS is_exact,
               MAX(unixepoch(g.start_dtm))                 AS last_met_epoch,
               g.start_dtm                                 AS last_met
        FROM encounters e JOIN my_games g USING (game_id)
        WHERE e.nickname_norm LIKE '%' || :pattern || '%' ESCAPE '\\'
          AND {BOT_FILTER}
        GROUP BY e.nickname
        ORDER BY is_exact DESC, last_met_epoch DESC, e.nickname
        LIMIT :limit
        """,
        # last_met は、MIN() と MAX() がクエリに1つだけなので、MAX(unixepoch(...)) が最大の行の
        # 値になる(SQLite の仕様)。is_exact に MAX() を使うと2つになり、どの行の値になるか
        # 決まらなくなるので、SUM() で数える。
        {
            "normalized": normalized,
            "pattern": escapeLike(normalized),
            "exclude_bots": int(exclude_bots),
            "limit": limit,
        },
    ).fetchall()
    return [
        PlayerSummary(row["nickname"], row["ally_count"], row["enemy_count"], row["last_met"])
        for row in rows
    ]


def listEncounters(
    conn: sqlite3.Connection, nickname: str, *, exclude_bots: bool
) -> list[EncounterDetail]:
    """そのニックネーム(完全一致)と同じだった試合を、新しい順に返す。"""
    rows = conn.execute(
        f"""
        SELECT g.game_id, g.start_dtm, g.matching_mode, e.relation, e.character_num,
               e.game_rank, e.pre_made, g.my_character_num, g.my_game_rank,
               cn.name AS character_name
        FROM encounters e JOIN my_games g USING (game_id)
             LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = e.character_num
        WHERE e.nickname = :nickname
          AND {BOT_FILTER}
        ORDER BY unixepoch(g.start_dtm) DESC, g.game_id DESC
        """,
        {"nickname": nickname, "exclude_bots": int(exclude_bots)},
    ).fetchall()
    return [
        EncounterDetail(
            game_id=row["game_id"],
            start_dtm=row["start_dtm"],
            matching_mode=row["matching_mode"],
            relation=row["relation"],
            character_num=row["character_num"],
            game_rank=row["game_rank"],
            pre_made=row["pre_made"],
            my_character_num=row["my_character_num"],
            my_game_rank=row["my_game_rank"],
            character_name=row["character_name"],
        )
        for row in rows
    ]
