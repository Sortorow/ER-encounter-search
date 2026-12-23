"""戦術スキルの名前。docs/PLAN_STATS.md 4.4節、9章。

試合の行の tacticalSkillGroup(グループの番号)から、戦術スキルの名前を求める。
公式リファレンスには対応の表がないので、ゲームデータの2つの表と、言語データのスキルの名前を
組み合わせる(2026-12-17 に scripts/spike_tactical.py で確かめた引き方):

  グループ → TacticalSkillSetGroup の startCode → TacticalSkillSet の行 → skillCode
  → 下3桁を 000 にした番号(スキルのグループ)→ 言語データの Skill/Group/Name/{番号}

- レベル2の行(nextUpgradeCode の先)も、スキルのグループは同じ。そのため、名前はグループの番号
  だけで決まる。
- 表の作りはリファレンスに書かれていない。変わっても、ほかの名前の更新を止めないように、
  読めないときは TacticalNamesError にし、呼び出し側(core/game_names.py)で切り離す。
- 読み取りは寛容にする。skillCode が文字列("4524001, 4524011")なら最初の番号を使い、
  名前を引けないグループは飛ばす。1件も引けなければ失敗とする。
"""

import re
from collections.abc import Mapping
from typing import Any

from er_encounter_search.api.client import ErApiClient

GROUP_TABLE = "TacticalSkillSetGroup"
SET_TABLE = "TacticalSkillSet"
# skillCode の下3桁はレベルなど。これを 000 にした番号が、言語データのスキルのグループ
SKILL_GROUP_UNIT = 1000
LEADING_NUMBER_PATTERN = re.compile(r"\s*([0-9]+)")


class TacticalNamesError(Exception):
    """戦術スキルの名前を求められなかった(表の形が想定と違う、など)。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


def toCode(value: Any) -> int | None:
    """番号として使える整数(正の数。真偽値は除く)なら返す。"""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def parseSkillCode(value: Any) -> int | None:
    """skillCode を読む。数値ならそのまま、文字列なら先頭の番号を使う。"""
    if isinstance(value, str):
        match = LEADING_NUMBER_PATTERN.match(value)
        return toCode(int(match.group(1))) if match is not None else None
    return toCode(value)


def skillGroupOf(skill_code: int) -> int:
    return skill_code - skill_code % SKILL_GROUP_UNIT


def buildTacticalNames(
    group_rows: list[dict[str, Any]],
    set_rows: list[dict[str, Any]],
    skill_names: Mapping[int, str],
) -> dict[int, str]:
    """グループの番号から名前への辞書を作る。

    skill_names は、スキルのグループの番号から名前への辞書(言語データの Skill/Group/Name)。
    """
    if not group_rows or not set_rows:
        raise TacticalNamesError("戦術スキルの表が空です")
    skill_codes: dict[int, int] = {}
    for row in set_rows:
        code = toCode(row.get("code"))
        skill_code = parseSkillCode(row.get("skillCode"))
        if code is not None and skill_code is not None:
            skill_codes[code] = skill_code
    names: dict[int, str] = {}
    for row in group_rows:
        group = toCode(row.get("group"))
        skill_code = skill_codes.get(toCode(row.get("startCode")) or 0)
        if group is None or skill_code is None:
            continue
        name = skill_names.get(skillGroupOf(skill_code))
        if name:
            names[group] = name
    if not names:
        raise TacticalNamesError("戦術スキルの名前を1件も求められませんでした")
    return names


def fetchTacticalNames(client: ErApiClient, skill_names: Mapping[int, str]) -> dict[int, str]:
    """ゲームデータの表を2つ取得し(API 2回)、グループの番号から名前への辞書を返す。

    API のエラー(ApiError)は、そのまま送出する。
    """
    group_rows = client.getGameData(GROUP_TABLE)
    set_rows = client.getGameData(SET_TABLE)
    return buildTacticalNames(group_rows, set_rows, skill_names)
