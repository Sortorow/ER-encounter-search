"""方式A: ローカル検索。docs/PLAN.md 4.3節。

- 入力を normalizeNickname で正規化し、LIKE の特殊文字(\\、%、_)をエスケープして部分一致で探す。
- exclude_bots が True なら、bot の行(mlbot か isMLBot が true)を除く。
- 日時の比較は、文字列ではなく unixepoch() で行う(オフセットの違う値が混ざっても正しく並べるため)。
- キャラで絞り込むときは、その人がそのキャラを使っていた試合だけで数える(PLAN.md 4.4節)。
- 並べ替えは、クエリの中で行う(上限の人数で切る前に並べるため。PLAN.md 4.3節)。
"""

import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from er_encounter_search.core.character_match import CharacterChoice, sortChoices
from er_encounter_search.core.normalize import normalizeNickname

DEFAULT_LIMIT = 200

# 並べ替えの列(画面の表の列の名前と同じ)と、クエリで比べる値
SORT_NICKNAME = "nickname"
SORT_ALLY = "ally"
SORT_ENEMY = "enemy"
SORT_LAST_MET = "last_met"
_SORT_EXPRESSIONS = {
    # 名前は、正規化した名前(全角と半角、大文字と小文字の違いをなくしたもの)で比べる
    SORT_NICKNAME: ("e.nickname_norm", "e.nickname"),
    SORT_ALLY: ("ally_count",),
    SORT_ENEMY: ("enemy_count",),
    SORT_LAST_MET: ("last_met_epoch",),
}
# 既定の並べ方: 最後に会った日時の新しい順
DEFAULT_SORT = (SORT_LAST_MET, True)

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
    conn: sqlite3.Connection,
    query: str,
    *,
    exclude_bots: bool,
    limit: int = DEFAULT_LIMIT,
    character_nums: Collection[int] | None = None,
    sort: tuple[str, bool] = DEFAULT_SORT,
) -> list[PlayerSummary]:
    """ニックネームの一部とキャラで検索し、ニックネーム単位の要約を返す。

    character_nums を渡すと、その人がそのキャラのどれかを使っていた試合だけを数える
    (味方と敵の回数、最後に会った日時も、その試合だけのもの)。空なら何も返さない。
    並び順は、入力と完全に一致する名前(正規化後)を先頭にし、残りは sort(列, 大きい順か)の順。
    値が同じ人は、最後に会った日時の新しい順、名前の順。並べてから limit 人で切る。
    ニックネームの入力が空(正規化後)なら、キャラだけで探す。キャラも渡さなければ、何も返さない。
    """
    column, descending = sort
    direction = "DESC" if descending else "ASC"
    order = ", ".join(f"{expression} {direction}" for expression in _SORT_EXPRESSIONS[column])
    normalized = normalizeNickname(query)
    params: dict[str, object] = {
        "normalized": normalized,
        "exclude_bots": int(exclude_bots),
        "limit": limit,
    }
    conditions = [BOT_FILTER]
    if normalized:
        conditions.append("e.nickname_norm LIKE '%' || :pattern || '%' ESCAPE '\\'")
        params["pattern"] = escapeLike(normalized)
    if character_nums is not None:
        numbers = sorted(set(character_nums))
        if not numbers:
            return []
        names = [f"character{index}" for index in range(len(numbers))]
        conditions.append(f"e.character_num IN ({', '.join(':' + name for name in names)})")
        params.update(zip(names, numbers, strict=True))
    elif not normalized:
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
        WHERE {" AND ".join(conditions)}
        GROUP BY e.nickname
        ORDER BY is_exact DESC, {order}, last_met_epoch DESC, e.nickname
        LIMIT :limit
        """,
        # last_met は、MIN() と MAX() がクエリに1つだけなので、MAX(unixepoch(...)) が最大の行の
        # 値になる(SQLite の仕様)。is_exact に MAX() を使うと2つになり、どの行の値になるか
        # 決まらなくなるので、SUM() で数える。並べ替えの nickname_norm も、集計せずにそのまま
        # 使う(同じ名前の行は、正規化した名前も同じ)。
        params,
    ).fetchall()
    return [
        PlayerSummary(row["nickname"], row["ally_count"], row["enemy_count"], row["last_met"])
        for row in rows
    ]


def listEncounterCharacters(
    conn: sqlite3.Connection, *, exclude_bots: bool
) -> list[CharacterChoice]:
    """参加者が使っていたキャラ(キャラの欄の候補)を、名前の順に返す。

    名前を取得していないキャラは、番号を名前の代わりにして、最後に並べる。
    """
    rows = conn.execute(
        f"""
        SELECT DISTINCT e.character_num, cn.name
        FROM encounters e
          LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = e.character_num
        WHERE e.character_num IS NOT NULL
          AND {BOT_FILTER}
        """,
        {"exclude_bots": int(exclude_bots)},
    ).fetchall()
    choices = [
        CharacterChoice(row["character_num"], row["name"] or str(row["character_num"]))
        for row in rows
    ]
    named = {row["character_num"] for row in rows if row["name"]}
    return sortChoices(choices, named=named)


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
