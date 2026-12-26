"""試合の参加者(participants と participant_names)の読み書き。docs/PLAN.md 4.1節、4.3節。

participants には自分も入っている。自分の行は account_games の seat で分かるので、同じ試合にいた人を
探すときは除く。味方か敵かは、自分のチームの番号と比べて決める。
"""

import sqlite3
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from er_encounter_search.domain import RELATION_ALLY, RELATION_ENEMY, RELATION_SELF
from er_encounter_search.store.game_filter import GameFilter, whereClause
from er_encounter_search.store.name_repo import joinCharacterName

# bot の行か(値がない行は bot ではないとみなす)
_IS_BOT = "(COALESCE(p.ml_bot, 0) != 0 OR COALESCE(p.is_ml_bot, 0) != 0)"
# bot の行を除く条件。:exclude_bots が 1 のときだけ効く
_BOT_FILTER = f"(:exclude_bots = 0 OR NOT {_IS_BOT})"

# 自分から見た関係
_IS_ALLY = "p.team_number IS a.team_number"
_RELATION = f"IIF({_IS_ALLY}, '{RELATION_ALLY}', '{RELATION_ENEMY}')"
# 同じ試合にいた人(自分を除く)。CROSS JOIN は、この順に読ませるため(SQLite は左の表から読む)。
# 名前の表から読むと、1行ごとに試合を探すので、検索が数倍遅くなる
_MET_PLAYERS = """
    account_games a
      CROSS JOIN games g ON g.game_id = a.game_id
      CROSS JOIN participants p ON p.game_id = a.game_id AND p.seat IS NOT a.seat
"""
# アカウントで絞り込む条件。:account_id が NULL なら、すべてのアカウント
_ACCOUNT_FILTER = "(:account_id IS NULL OR a.account_id = :account_id)"
_NAMES = "CROSS JOIN participant_names n ON n.game_id = p.game_id AND n.seat = p.seat"

# 検索結果の並べ替えの列(画面の表の列の名前と同じ)と、クエリで比べる値
SORT_NICKNAME = "nickname"
SORT_ALLY = "ally"
SORT_ENEMY = "enemy"
SORT_LAST_MET = "last_met"
_SORT_EXPRESSIONS = {
    # 名前は、正規化した名前(全角と半角、大文字と小文字の違いをなくしたもの)で比べる
    SORT_NICKNAME: ("n.nickname_norm", "n.nickname"),
    SORT_ALLY: ("ally_count",),
    SORT_ENEMY: ("enemy_count",),
    SORT_LAST_MET: ("last_met_epoch",),
}


@dataclass(frozen=True)
class ParticipantRow:
    """参加者の1人(自分を含む)の、保存する値。"""

    nickname: str
    nickname_norm: str
    team_number: int | None
    character_num: int | None
    game_rank: int | None
    pre_made: int | None
    give_up: int | None
    ml_bot: bool | None
    is_ml_bot: bool | None
    bot_level: int | None


@dataclass(frozen=True)
class PlayerSummary:
    """ニックネーム単位の要約(検索結果の1行)。"""

    nickname: str
    ally_count: int
    enemy_count: int
    last_met: str  # 最後に同じ試合にいた試合の開始日時(オフセット付きの ISO 8601)


@dataclass(frozen=True)
class EncounterDetail:
    """その人と同じだった試合の1件(自分のアカウントが2つ同じ試合にいれば、アカウントごとに1件)。"""

    account_id: int  # その試合に出ていた、自分のアカウント
    game_id: int
    start_dtm: str
    matching_mode: int
    relation: str  # RELATION_ALLY か RELATION_ENEMY
    character_num: int | None  # その人のキャラクター
    game_rank: int | None  # その人の順位
    pre_made: int | None  # その人のパーティの人数(1 ならソロ)
    my_character_num: int | None
    my_game_rank: int | None
    # その人のキャラクター名。名前を取得していない番号なら None
    character_name: str | None = None


@dataclass(frozen=True)
class Participant:
    """試合の参加者の1人(自分を含む)。"""

    relation: str  # RELATION_SELF、RELATION_ALLY、RELATION_ENEMY のどれか
    nickname: str
    character_num: int | None
    character_name: str | None
    game_rank: int | None
    pre_made: int | None  # パーティの人数。自分の行は、保存した成績の preMade(なければ None)
    is_bot: bool
    team_number: int | None  # 並べ替えにだけ使う(画面には出さない)


# ---- 保存 ----


def _boolToInt(value: bool | None) -> int | None:
    return None if value is None else int(value)


def replaceParticipants(
    conn: sqlite3.Connection, game_id: int, participants: Sequence[ParticipantRow]
) -> None:
    """その試合の参加者(自分を含む全員)を入れ替える(DELETE してから INSERT)。

    同じ試合を取り直しても主キーが衝突しないようにするため。トランザクションは呼び出し側で張る。
    """
    conn.execute("DELETE FROM participants WHERE game_id = ?", (game_id,))
    conn.executemany(
        """
        INSERT INTO participants(
          game_id, seat, team_number, character_num,
          game_rank, pre_made, give_up, ml_bot, is_ml_bot, bot_level
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                game_id,
                seat,
                row.team_number,
                row.character_num,
                row.game_rank,
                row.pre_made,
                row.give_up,
                _boolToInt(row.ml_bot),
                _boolToInt(row.is_ml_bot),
                row.bot_level,
            )
            for seat, row in enumerate(participants)
        ],
    )
    conn.executemany(
        "INSERT INTO participant_names(game_id, seat, nickname, nickname_norm) VALUES (?, ?, ?, ?)",
        [(game_id, seat, row.nickname, row.nickname_norm) for seat, row in enumerate(participants)],
    )
    # 自分の行の番号を覚える
    conn.execute(
        """
        UPDATE account_games SET seat = (
          SELECT MIN(n.seat) FROM participant_names n
          WHERE n.game_id = account_games.game_id AND n.nickname = account_games.nickname
        )
        WHERE game_id = ?
        """,
        (game_id,),
    )


# ---- 読み取り ----


def countEncounters(conn: sqlite3.Connection) -> int:
    """同じ試合にいた人の延べ人数(自分を除く。bot を含む)。"""
    row = conn.execute(
        """
        SELECT (SELECT COUNT(*) FROM participants) - (SELECT COUNT(seat) FROM account_games) AS n
        """
    ).fetchone()
    return row["n"]


def escapeLike(text: str) -> str:
    """LIKE の特殊文字を、ESCAPE '\\' 用にエスケープする。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def findPlayers(
    conn: sqlite3.Connection,
    normalized: str,
    *,
    account_id: int | None,
    exclude_bots: bool,
    limit: int,
    character_nums: Collection[int] | None,
    sort: tuple[str, bool],
) -> list[PlayerSummary]:
    """正規化した名前の一部で探し、ニックネーム単位の要約を返す。

    normalized: 正規化したニックネームの一部。空なら、名前では絞り込まない。
    account_id: 自分のこのアカウントの試合だけを数える(None なら、すべてのアカウント)。
    character_nums: その人がこのキャラのどれかを使っていた試合だけを数える(None なら全部)。
    sort: (SORT_..., 大きい順か)。完全に一致する名前は、並べ替えても先頭に置く。
    """
    column, descending = sort
    direction = "DESC" if descending else "ASC"
    order = ", ".join(f"{expression} {direction}" for expression in _SORT_EXPRESSIONS[column])
    params: dict[str, object] = {
        "normalized": normalized,
        "exclude_bots": int(exclude_bots),
        "limit": limit,
        "account_id": account_id,
    }
    conditions = [_ACCOUNT_FILTER, _BOT_FILTER]
    if normalized:
        conditions.append("n.nickname_norm LIKE '%' || :pattern || '%' ESCAPE '\\'")
        params["pattern"] = escapeLike(normalized)
    if character_nums is not None:
        numbers = {
            f"character{index}": number for index, number in enumerate(sorted(set(character_nums)))
        }
        conditions.append(f"p.character_num IN ({', '.join(':' + name for name in numbers)})")
        params.update(numbers)
    rows = conn.execute(
        f"""
        SELECT n.nickname,
               SUM({_IS_ALLY})                             AS ally_count,
               SUM(NOT ({_IS_ALLY}))                       AS enemy_count,
               SUM(n.nickname_norm = :normalized) > 0      AS is_exact,
               MAX(unixepoch(g.start_dtm))                 AS last_met_epoch,
               g.start_dtm                                 AS last_met
        FROM {_MET_PLAYERS} {_NAMES}
        {whereClause(conditions)}
        GROUP BY n.nickname
        ORDER BY is_exact DESC, {order}, last_met_epoch DESC, n.nickname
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


def listEncounters(
    conn: sqlite3.Connection, nickname: str, *, account_id: int | None, exclude_bots: bool
) -> list[EncounterDetail]:
    """そのニックネーム(完全一致)と同じだった試合を、新しい順に返す。"""
    rows = conn.execute(
        f"""
        SELECT a.account_id, g.game_id, g.start_dtm, g.matching_mode,
               {_RELATION} AS relation, p.character_num,
               p.game_rank, p.pre_made, a.character_num AS my_character_num,
               a.game_rank AS my_game_rank, cn.name AS character_name
        FROM {_MET_PLAYERS} {_NAMES}
          {joinCharacterName("p.character_num")}
        WHERE n.nickname = :nickname
          AND {_ACCOUNT_FILTER}
          AND {_BOT_FILTER}
        ORDER BY unixepoch(g.start_dtm) DESC, g.game_id DESC, a.account_id
        """,
        {"nickname": nickname, "account_id": account_id, "exclude_bots": int(exclude_bots)},
    ).fetchall()
    return [
        EncounterDetail(
            account_id=row["account_id"],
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


def loadUsedCharacters(
    conn: sqlite3.Connection, *, account_id: int | None, exclude_bots: bool
) -> dict[int, str | None]:
    """参加者が使っていたキャラの番号と名前(名前を取得していなければ None)。"""
    rows = conn.execute(
        f"""
        SELECT DISTINCT p.character_num, cn.name
        FROM {_MET_PLAYERS}
          {joinCharacterName("p.character_num")}
        WHERE p.character_num IS NOT NULL
          AND {_ACCOUNT_FILTER}
          AND {_BOT_FILTER}
        """,
        {"account_id": account_id, "exclude_bots": int(exclude_bots)},
    ).fetchall()
    return {row["character_num"]: row["name"] for row in rows}


def loadCharactersByGame(
    conn: sqlite3.Connection, relation: str, game_filter: GameFilter, *, exclude_bots: bool
) -> dict[int, set[int]]:
    """条件に合う試合ごとに、relation の側にいたキャラの番号の集合を返す。

    キャラが分からない行は除く。該当する行がない試合は、結果に入らない。
    CROSS JOIN は、試合を先に絞り込ませるため。JOIN だと参加者の表を全部読むことがあり、
    「直近90日」の集計でも、DB が大きくなるほど遅くなる。
    """
    conditions, params = game_filter.toSql()
    conditions += [f"{_RELATION} = :relation", "p.character_num IS NOT NULL", _BOT_FILTER]
    rows = conn.execute(
        f"""
        SELECT p.game_id, p.character_num
        FROM {_MET_PLAYERS}
        {whereClause(conditions)}
        """,
        params | {"relation": relation, "exclude_bots": int(exclude_bots)},
    ).fetchall()
    characters: dict[int, set[int]] = defaultdict(set)
    for row in rows:
        characters[row["game_id"]].add(row["character_num"])
    return dict(characters)


def loadParticipants(
    conn: sqlite3.Connection, game_id: int, *, account_id: int
) -> list[Participant]:
    """その試合の参加者全員(先頭は自分)を返す。

    参加者を取得していない試合では、自分だけになる。試合がなければ空のリスト。
    """
    me = conn.execute(
        f"""
        SELECT a.nickname, a.team_number, a.character_num, a.game_rank,
               cn.name AS character_name, json_extract(s.stats_json, '$.preMade') AS pre_made
        FROM account_games a
          {joinCharacterName("a.character_num")}
          LEFT JOIN account_game_stats s
            ON s.account_id = a.account_id AND s.game_id = a.game_id
        WHERE a.account_id = ? AND a.game_id = ?
        """,
        (account_id, game_id),
    ).fetchone()
    if me is None:
        return []
    participants = [
        Participant(
            relation=RELATION_SELF,
            nickname=me["nickname"],
            character_num=me["character_num"],
            character_name=me["character_name"],
            game_rank=me["game_rank"],
            # 成績は許可リストで数値に絞って保存しているが、念のため整数のときだけ使う
            pre_made=me["pre_made"] if type(me["pre_made"]) is int else None,
            is_bot=False,
            team_number=me["team_number"],
        )
    ]
    rows = conn.execute(
        f"""
        SELECT {_RELATION} AS relation, n.nickname, p.character_num, cn.name AS character_name,
               p.game_rank, p.pre_made, p.team_number, {_IS_BOT} AS is_bot
        FROM {_MET_PLAYERS} {_NAMES}
          {joinCharacterName("p.character_num")}
        WHERE a.account_id = ? AND a.game_id = ?
        """,
        (account_id, game_id),
    ).fetchall()
    participants.extend(
        Participant(
            relation=row["relation"],
            nickname=row["nickname"],
            character_num=row["character_num"],
            character_name=row["character_name"],
            game_rank=row["game_rank"],
            pre_made=row["pre_made"],
            is_bot=bool(row["is_bot"]),
            team_number=row["team_number"],
        )
        for row in rows
    )
    return participants
