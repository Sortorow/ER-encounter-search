"""API レスポンスのうち、このツールで使うフィールドだけを持つデータ型。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from er_encounter_search.api.errors import ApiResponseError
from er_encounter_search.api.own_stats import extractOwnStats


@dataclass(frozen=True)
class UserGameRow:
    """`userGames[]` の1行(1人のプレイヤーの1試合分)。"""

    game_id: int
    nickname: str
    matching_mode: int
    matching_team_mode: int | None
    season_id: int | None
    start_dtm: str  # オフセット付きの ISO 8601(normalizeStartDtm の結果)
    character_num: int | None
    game_rank: int | None
    team_number: int
    pre_made: int | None
    victory: int | None
    give_up: int | None
    # bot の判定の候補(PLAN.md 2.1節)。補助的な値なので、型が想定外なら None にする
    ml_bot: bool | None = None
    is_ml_bot: bool | None = None
    bot_level: int | None = None
    # 自分の行の成績(許可リストのキーだけ。PLAN_STATS.md 4.2節)。試合一覧の行でだけ取り出し、
    # 試合詳細の行(他人の行を含む)では None
    own_stats: dict[str, Any] | None = None


def normalizeStartDtm(value: Any) -> str:
    """API の startDtm を、オフセット付きの ISO 8601(秒まで)に正規化する。

    UTC には変換せず、API が返したオフセットを残す。オフセットがない値はエラーにする。
    """
    if not isinstance(value, str):
        raise ApiResponseError(f"startDtm が文字列ではありません: {type(value).__name__}")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ApiResponseError(f"startDtm を解釈できません: {value!r}") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ApiResponseError(f"startDtm にオフセットがありません: {value!r}")
    return parsed.replace(microsecond=0).isoformat()


def _requireInt(raw: dict[str, Any], key: str) -> int:
    value = raw.get(key)
    # bool は int の派生クラスなので明示的に除外する
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiResponseError(f"{key} が整数ではありません: {value!r}")
    return value


def _optionalInt(raw: dict[str, Any], key: str) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiResponseError(f"{key} が整数ではありません: {value!r}")
    return value


def _lenientBool(raw: dict[str, Any], key: str) -> bool | None:
    """真偽値を読む。0 と 1 の整数も受け付ける。それ以外の値やないときは None。"""
    value = raw.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    return None


def _lenientInt(raw: dict[str, Any], key: str) -> int | None:
    """整数を読む。整数でない値やないときは None(エラーにしない)。"""
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def parseUserGameRow(raw: Any, *, with_own_stats: bool = False) -> UserGameRow:
    """`userGames[]` の1要素を UserGameRow に変換する。

    with_own_stats が True なら、成績も取り出す(自分の試合一覧の行のとき)。
    """
    if not isinstance(raw, dict):
        raise ApiResponseError("userGames の要素がオブジェクトではありません")
    nickname = raw.get("nickname")
    if not isinstance(nickname, str) or nickname == "":
        raise ApiResponseError("nickname がありません")
    return UserGameRow(
        game_id=_requireInt(raw, "gameId"),
        nickname=nickname,
        matching_mode=_requireInt(raw, "matchingMode"),
        matching_team_mode=_optionalInt(raw, "matchingTeamMode"),
        season_id=_optionalInt(raw, "seasonId"),
        start_dtm=normalizeStartDtm(raw.get("startDtm")),
        character_num=_optionalInt(raw, "characterNum"),
        game_rank=_optionalInt(raw, "gameRank"),
        team_number=_requireInt(raw, "teamNumber"),
        pre_made=_optionalInt(raw, "preMade"),
        victory=_optionalInt(raw, "victory"),
        give_up=_optionalInt(raw, "giveUp"),
        ml_bot=_lenientBool(raw, "mlbot"),
        is_ml_bot=_lenientBool(raw, "isMLBot"),
        bot_level=_lenientInt(raw, "botLevel"),
        own_stats=extractOwnStats(raw) if with_own_stats else None,
    )
