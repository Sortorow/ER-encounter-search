"""ゲームと API の決まった値。docs/PLAN.md 2.2節。

モードの番号、味方と敵の区分、API が返す範囲などは、ここにだけ書き、ほかではここの名前を使う。
新しいモードが増えたときに直すのは GAME_MODES だけ(集計、設定の画面、絞り込みの選択肢が見る)。
"""

from dataclasses import dataclass

MODE_NORMAL = 2
MODE_RANK = 3
MODE_COBALT = 6


@dataclass(frozen=True)
class GameMode:
    """試合のモード(API の matchingMode)。"""

    number: int
    name: str
    # 順位を成績で数えるか。Cobalt は順位の意味が違うので数えない(PLAN_STATS.md 3.2節)
    counts_rank: bool
    # 設定の「対象モード」(参加者を取得するモード)で選べるか。Cobalt は、味方と敵の判定と、試合が
    # 終わったかどうかの判定を実データで確かめていないので、選べない(2026-12-14 ユーザー決定)
    is_selectable: bool


GAME_MODES = (
    GameMode(MODE_NORMAL, "Normal", counts_rank=True, is_selectable=True),
    GameMode(MODE_RANK, "Rank", counts_rank=True, is_selectable=True),
    GameMode(MODE_COBALT, "Cobalt", counts_rank=False, is_selectable=False),
)
MODE_NAMES = {mode.number: mode.name for mode in GAME_MODES}
SELECTABLE_MODES = tuple(mode.number for mode in GAME_MODES if mode.is_selectable)
# 成績で順位を数えないモード。表にない番号のモードは数える
UNRANKED_MODES = frozenset(mode.number for mode in GAME_MODES if not mode.counts_rank)
# 設定の「対象モード」と、画面のモードの絞り込みの既定値
DEFAULT_MODES = (MODE_NORMAL, MODE_RANK)

# 自分から見た関係。DB には入れず、チームの番号を比べて決める(store/participant_repo.py)
RELATION_SELF = "self"
RELATION_ALLY = "ally"
RELATION_ENEMY = "enemy"

# API が返す試合一覧の範囲(直近の日数)
API_HISTORY_DAYS = 90
# 「3位以内」の順位
TOP_RANKS = 3
