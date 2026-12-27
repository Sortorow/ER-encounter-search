"""1試合の、参加者全員の成績の比較。docs/PLAN_REFACTORING.md の S4。

- 試合詳細を1回取得し、全員の成績をメモリにだけ持つ。他人の成績は、DB にもログにも書かない。
- 持つのは、画面に出す項目(STAT_KEYS)だけ。他人の RP は出さないと決めたので、入れない
  (2026-12-28 ユーザー決定)。
- 運営への確認の返事で、他人の成績を出せないことになったら、SHOW_OTHERS_STATS を False にする。
  自分の行だけが残り、ほかのコードは変えなくてよい。使う人が出せてしまうので、設定の項目にはしない。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.models import UserGameRow
from er_encounter_search.core.encounter_sync import MyRowNotFoundError, isFinished
from er_encounter_search.core.match_history import participantOrder
from er_encounter_search.domain import (
    RELATION_ALLY,
    RELATION_ENEMY,
    RELATION_SELF,
    SELECTABLE_MODES,
)
from er_encounter_search.store.participant_repo import Participant

# 他人の成績を出すか(モジュールの説明を参照)
SHOW_OTHERS_STATS = True
# 比較できるモード。Cobalt は、味方と敵の判定を実データで確かめていないので入れない
COMPARABLE_MODES = SELECTABLE_MODES

# 表に出す数字の項目と、ビルドの項目。RP(mmr で始まる項目)は入れないこと
NUMBER_KEYS = (
    "playerKill",
    "playerAssistant",
    "playerDeaths",
    "damageToPlayer",
    "damageFromPlayer",
    "protectAbsorb",
    "healAmount",
    "teamRecover",
    "ccTimeToPlayer",
    "monsterKill",
    "playTime",
)
BUILD_KEYS = (
    "bestWeapon",
    "bestWeaponLevel",
    "tacticalSkillGroup",
    "tacticalSkillLevel",
    "equipment",
    "traitFirstCore",
    "traitFirstSub",
    "traitSecondSub",
    "skillOrderInfo",
)
STAT_KEYS = frozenset({*NUMBER_KEYS, *BUILD_KEYS})


@dataclass(frozen=True)
class ComparedPlayer:
    """比較する1人。participant のキャラ名は None(画面が、名前の辞書から引く)。"""

    participant: Participant
    stats: Mapping[str, Any]


@dataclass(frozen=True)
class GameComparison:
    """1試合の全員の成績。players は、順位の順(同じ順位の中は、自分、味方、敵の順)。

    is_finished: 試合が終わっているか(False なら、取り直すと変わることがある)。
    unreadable_count: 応答の形が想定外で、読めなかった人の数。
    """

    game_id: int
    players: tuple[ComparedPlayer, ...]
    is_finished: bool
    unreadable_count: int


def fetchComparison(client: ErApiClient, game_id: int, *, my_nickname: str) -> GameComparison:
    """試合詳細を1回取得して、比較する内容を作る。保存はしない。

    my_nickname は、その試合での自分の名前。その行がなければ MyRowNotFoundError。
    """
    game_rows = client.getGame(game_id, with_stats=True)
    rows = game_rows.rows
    me = next((row for row in rows if row.nickname == my_nickname), None)
    if me is None:
        raise MyRowNotFoundError(f"試合 {game_id} に自分の行がありません")
    shown = rows if SHOW_OTHERS_STATS else [me]
    players = [_toPlayer(row, me) for row in shown]
    return GameComparison(
        game_id=game_id,
        players=tuple(sorted(players, key=lambda player: participantOrder(player.participant))),
        is_finished=isFinished(rows),
        unreadable_count=game_rows.skipped,
    )


def _toPlayer(row: UserGameRow, me: UserGameRow) -> ComparedPlayer:
    if row is me:
        relation = RELATION_SELF
    else:
        relation = RELATION_ALLY if row.team_number == me.team_number else RELATION_ENEMY
    stats = row.own_stats or {}
    return ComparedPlayer(
        participant=Participant(
            relation=relation,
            nickname=row.nickname,
            character_num=row.character_num,
            character_name=None,
            game_rank=row.game_rank,
            pre_made=row.pre_made,
            is_bot=bool(row.ml_bot or row.is_ml_bot),
            team_number=row.team_number,
        ),
        stats={key: value for key, value in stats.items() if key in STAT_KEYS},
    )
