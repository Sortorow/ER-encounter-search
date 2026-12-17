"""試合の履歴(自分の試合の一覧と、その試合の参加者)。docs/PLAN_STATS.md 3.1節。

- 一覧は my_games から作る。モードと期間(この日時より後)で絞り込み、新しい順に並べる。
- 参加者は、自分の行(my_games から作る)と encounters の行を合わせ、順位の順に並べる。
  同じチームは同じ順位なので、チームがまとまって並ぶ。チームの番号は並べ替えにだけ使う。
- bot は除かない(試合の全体を見る画面のため)。行に bot の印を付ける。
- 日時の比較は、文字列ではなく unixepoch() で行う(オフセットの違う値が混ざっても正しく並べるため)。
"""

import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from er_encounter_search.core.encounter_sync import DETAIL_MAX_ATTEMPTS
from er_encounter_search.display import formatMode
from er_encounter_search.store import repo

RELATION_SELF = "self"

# 参加者の状態(一覧の「参加者」の列に出す区分)
STATUS_COMPLETE = "complete"  # 取得済み
STATUS_NONE = "none"  # 未取得(次の同期で取得する)
STATUS_NOT_TARGET = "not_target"  # 対象外(対象モードではないので取得しない)
STATUS_PENDING = "pending"  # 進行中だったので保留
STATUS_FAILED = "failed"  # 取得に失敗

# 同じ順位(同じチーム)の中の並び: 自分、味方、敵の順
_RELATION_ORDER = {RELATION_SELF: 0, "ally": 1, "enemy": 2}


@dataclass(frozen=True)
class GameListItem:
    """自分の試合の1件(一覧の1行)。"""

    game_id: int
    start_dtm: str
    matching_mode: int
    my_character_num: int | None
    my_character_name: str | None  # 名前を取得していない番号なら None
    my_game_rank: int | None
    detail_status: str  # repo.DETAIL_NONE など(DB の値のまま)
    detail_attempts: int


@dataclass(frozen=True)
class Participant:
    """試合の参加者の1人(自分を含む)。"""

    relation: str  # 'self'、'ally'、'enemy' のどれか
    nickname: str
    character_num: int | None
    character_name: str | None
    game_rank: int | None
    pre_made: int | None  # パーティの人数。自分の行は、保存した成績の preMade(なければ None)
    is_bot: bool
    team_number: int | None  # 並べ替えにだけ使う(画面には出さない)


_GAME_COLUMNS = """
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


def listMyGames(
    conn: sqlite3.Connection, *, modes: Collection[int] | None, since: str | None
) -> list[GameListItem]:
    """自分の試合を新しい順に返す。

    modes: このモードの試合だけ(None なら全部)。
    since: 開始日時がこの日時(オフセット付きの ISO 8601)以降の試合だけ(None なら全部)。
    """
    conditions: list[str] = []
    params: list[object] = []
    if modes is not None:
        mode_list = sorted(set(modes))
        if not mode_list:
            return []
        conditions.append(f"g.matching_mode IN ({','.join('?' for _ in mode_list)})")
        params.extend(mode_list)
    if since is not None:
        conditions.append("unixepoch(g.start_dtm) >= unixepoch(?)")
        params.append(since)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = conn.execute(
        f"""
        SELECT {_GAME_COLUMNS}
        FROM my_games g
          LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = g.my_character_num
        {where}
        ORDER BY unixepoch(g.start_dtm) DESC, g.game_id DESC
        """,
        params,
    ).fetchall()
    return [_toGameListItem(row) for row in rows]


def findMyGame(conn: sqlite3.Connection, game_id: int) -> GameListItem | None:
    """その試合が my_games にあれば返す(検索のタブから移るときに使う)。"""
    row = conn.execute(
        f"""
        SELECT {_GAME_COLUMNS}
        FROM my_games g
          LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = g.my_character_num
        WHERE g.game_id = ?
        """,
        (game_id,),
    ).fetchone()
    return None if row is None else _toGameListItem(row)


def participantStatus(game: GameListItem, target_modes: Collection[int]) -> str:
    """参加者の状態の区分(STATUS_...)を返す。

    未取得の試合は、対象モードなら次の同期で取得する(STATUS_NONE)。対象モードでなければ
    取得しない(STATUS_NOT_TARGET)。取得済みの試合は、対象モードから外しても取得済みのまま。
    """
    status = game.detail_status
    if status == repo.DETAIL_COMPLETE:
        return STATUS_COMPLETE
    if status == repo.DETAIL_PENDING:
        return STATUS_PENDING
    if status == repo.DETAIL_FAILED:
        return STATUS_FAILED
    return STATUS_NONE if game.matching_mode in target_modes else STATUS_NOT_TARGET


def describeMissingParticipants(game: GameListItem, target_modes: Collection[int]) -> str | None:
    """参加者を出せない理由。参加者を取得済みなら None。"""
    status = participantStatus(game, target_modes)
    if status == STATUS_COMPLETE:
        return None
    if status == STATUS_NOT_TARGET:
        return (
            f"{formatMode(game.matching_mode)} は対象モード([設定])ではないので、"
            "参加者を取得していません"
        )
    if status == STATUS_PENDING:
        return (
            "取得したときに試合が終わっていなかったので、保留にしています。次の同期で取り直します"
        )
    if status == STATUS_FAILED:
        if game.detail_attempts >= DETAIL_MAX_ATTEMPTS:
            return f"参加者の取得に {game.detail_attempts} 回失敗したので、取り直すのをやめました"
        return f"参加者の取得に失敗しました({game.detail_attempts} 回)。次の同期で取り直します"
    return "参加者をまだ取得していません。[最新の情報を取得] を押すと取得します"


def _sortKey(participant: Participant) -> tuple[bool, int, int, int, str]:
    # 順位がない行は最後。同じ順位の中は、自分、味方、敵の順。順位がない敵は、チームごとにまとめる
    return (
        participant.game_rank is None,
        participant.game_rank or 0,
        _RELATION_ORDER[participant.relation],
        participant.team_number or 0,
        participant.nickname,
    )


def listParticipants(conn: sqlite3.Connection, game_id: int) -> list[Participant]:
    """その試合の参加者全員(自分を含む)を、順位の順に返す。

    参加者を取得していない試合(encounters に行がない試合)では、自分の行だけになる。
    試合がなければ空のリスト。
    """
    me = conn.execute(
        """
        SELECT g.my_nickname, g.my_team_number, g.my_character_num, g.my_game_rank,
               cn.name AS character_name, json_extract(s.stats_json, '$.preMade') AS pre_made
        FROM my_games g
          LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = g.my_character_num
          LEFT JOIN my_game_stats s ON s.game_id = g.game_id
        WHERE g.game_id = ?
        """,
        (game_id,),
    ).fetchone()
    if me is None:
        return []
    participants = [
        Participant(
            relation=RELATION_SELF,
            nickname=me["my_nickname"],
            character_num=me["my_character_num"],
            character_name=me["character_name"],
            game_rank=me["my_game_rank"],
            # 成績は許可リストで数値に絞って保存しているが、念のため整数のときだけ使う
            pre_made=me["pre_made"] if type(me["pre_made"]) is int else None,
            is_bot=False,
            team_number=me["my_team_number"],
        )
    ]
    rows = conn.execute(
        """
        SELECT e.relation, e.nickname, e.character_num, cn.name AS character_name, e.game_rank,
               e.pre_made, e.team_number,
               COALESCE(e.ml_bot, 0) != 0 OR COALESCE(e.is_ml_bot, 0) != 0 AS is_bot
        FROM encounters e
          LEFT JOIN game_names cn ON cn.kind = 'character' AND cn.code = e.character_num
        WHERE e.game_id = ?
        """,
        (game_id,),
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
    return sorted(participants, key=_sortKey)
