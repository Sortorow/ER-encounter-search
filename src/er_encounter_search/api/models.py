"""API レスポンスのうち、このツールで使うフィールドだけを持つデータ型。"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from er_encounter_search.api.errors import ApiResponseError
from er_encounter_search.api.own_stats import (
    extractOwnStats,
    findUnknownFields,
    mergeUnknownFields,
)

# `userGames[]` の行の読み方の版。前は読めなかった行を読めるようにしたら上げる。上げると、次の同期で
# - 試合一覧を最後まで読み直す(前に飛ばした試合を保存する。core/my_games_sync.py)
# - 取得をあきらめた試合と、参加者の一部を読めなかった試合の詳細を取り直す(core/encounter_sync.py)
PARSER_VERSION = 1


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
    victory: int | None  # 今は使っていないので、型が想定外でも行を捨てない
    give_up: int | None
    # bot の判定の候補(PLAN.md 2.1節)。補助的な値なので、型が想定外なら None にする
    ml_bot: bool | None = None
    is_ml_bot: bool | None = None
    bot_level: int | None = None
    # 成績(許可リストのキーだけ。PLAN_STATS.md 4.2節)。試合一覧の行(自分の行)と、1試合の比較
    # (core/game_comparison.py。他人の行を含むので、保存しない)でだけ取り出す。ほかでは None
    own_stats: dict[str, Any] | None = None


@dataclass(frozen=True)
class GameRows:
    """`userGames` を読んだ結果。形が想定と違って読めない行は飛ばし、数だけを残す。"""

    rows: list[UserGameRow]
    skipped: int = 0
    first_error: str | None = None  # 最初に飛ばした行の、読めなかった理由
    # 知らないキーの名前と型(自分の試合一覧の行のとき。api/own_stats.py)
    unknown_fields: dict[str, str] = field(default_factory=dict)


def _describeType(value: Any) -> str:
    """読めなかった値の説明。値そのものは入れない(エラーの文は、画面にもログにも出すため)。"""
    return "値なし" if value is None else type(value).__name__


def normalizeStartDtm(value: Any) -> str:
    """API の startDtm を、オフセット付きの ISO 8601(秒まで)に正規化する。

    UTC には変換せず、API が返したオフセットを残す。オフセットがない値はエラーにする。
    """
    if not isinstance(value, str):
        raise ApiResponseError(f"startDtm が文字列ではありません: {_describeType(value)}")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ApiResponseError(f"startDtm を日時として読めません({len(value)} 文字)") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ApiResponseError("startDtm にオフセットがありません")
    return parsed.replace(microsecond=0).isoformat()


def _requireInt(raw: dict[str, Any], key: str) -> int:
    value = raw.get(key)
    # bool は int の派生クラスなので明示的に除外する
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiResponseError(f"{key} が整数ではありません: {_describeType(value)}")
    return value


def _optionalInt(raw: dict[str, Any], key: str) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiResponseError(f"{key} が整数ではありません: {_describeType(value)}")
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

    with_own_stats が True なら、成績も取り出す(UserGameRow.own_stats を参照)。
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
        victory=_lenientInt(raw, "victory"),
        give_up=_optionalInt(raw, "giveUp"),
        ml_bot=_lenientBool(raw, "mlbot"),
        is_ml_bot=_lenientBool(raw, "isMLBot"),
        bot_level=_lenientInt(raw, "botLevel"),
        own_stats=extractOwnStats(raw) if with_own_stats else None,
    )


def parseUserGameRows(raw_rows: Iterable[Any], *, with_own_stats: bool = False) -> GameRows:
    """`userGames` の全部の行を読む。読めない行は飛ばす(1行のために、全体を失敗にしない)。

    何行飛ばしたら仕様の変更とみなすかは、呼び出し側で決める。
    """
    rows: list[UserGameRow] = []
    skipped = 0
    first_error: str | None = None
    unknown_fields: dict[str, str] = {}
    for raw in raw_rows:
        if with_own_stats and isinstance(raw, dict):
            # 読めない行(新しいモードなど)にも、新しいキーが入っていることがある
            unknown_fields = mergeUnknownFields(unknown_fields, findUnknownFields(raw))
        try:
            rows.append(parseUserGameRow(raw, with_own_stats=with_own_stats))
        except ApiResponseError as error:
            skipped += 1
            if first_error is None:
                first_error = str(error)
    return GameRows(rows, skipped, first_error, unknown_fields)
