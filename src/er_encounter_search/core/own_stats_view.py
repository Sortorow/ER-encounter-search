"""試合ごとの自分の成績の表示。docs/PLAN_STATS.md 4.5節(S2-3、S2-4)。

保存した成績(account_game_stats の JSON)と名前の辞書(game_names)から、試合の履歴の「自分の成績」の
タブに出す内容を作る。数字は列に分けた表、ビルドは項目ごとの行にする。
ビルドの読み取り(describeBuild)は、試合の履歴の「ビルド」の表示(S2-4)でも使う。

実データで、ユーザーがゲーム内と比べて確かめたこと(S2-4。PLAN_STATS.md 9章):
- 装備の位置(equipment のキー 0〜4)は、武器、胴、頭、腕、脚の順。
- スキルの上げ順(skillOrderInfo の値)は、キャラのスキルが 10XX100〜10XX500 で、百の位の 1 が
  T(パッシブ)、2〜5 が Q、W、E、R。武器のスキルは 30YY000 で D。どちらでもない番号は「?」にする。
  (S2-3a では 1〜5 を Q、W、E、R、T と推測していたが、ゲーム内の上げ順と合わなかった)

推測のままのもの:
- 生存時間は playTime(秒)。
- 数字の項目の呼び名(NUMBER_COLUMNS)。ユーザーがゲーム内の戦績と比べて決めた(PLAN_STATS.md 9章)。
  - protectAbsorb はゲーム内の「シールドのダメージ吸収量」と同じ値。
    damageOffsetedByShield_Player と damageOffsetedByShield_Monster は、そのうちプレイヤーからと
    動物からのダメージの分(保存済みの成績で、大半の試合で合計が一致した)。
  - healAmount はゲーム内に同じ値がない。味方への回復(teamRecover)を含むかどうかは、保存済みの
    成績では決められなかったので、どちらでも正しい呼び名(リファレンスにある「自然回復を除く」)にした。
"""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from er_encounter_search.domain import API_HISTORY_DAYS, MODE_RANK
from er_encounter_search.store import name_repo

MISSING = "—"
# 装備の位置と、その呼び名(モジュールの説明を参照)
EQUIPMENT_SLOTS = ((0, "武器"), (1, "胴"), (2, "頭"), (3, "腕"), (4, "脚"))
# キャラのスキルの番号の百の位(1〜5)の順の文字(モジュールの説明を参照)
CHARACTER_SKILL_LETTERS = "TQWER"
WEAPON_SKILL_LETTER = "D"
UNKNOWN_SKILL_LETTER = "?"
NO_STATS_MESSAGE = (
    f"この試合の自分の成績はありません(API が返す直近{API_HISTORY_DAYS}日より前の試合など)"
)


@dataclass(frozen=True)
class NameBook:
    """成績の表示に使う名前の辞書(種類ごとに、番号から名前)。"""

    items: Mapping[int, str]
    traits: Mapping[int, str]
    masteries: Mapping[int, str]
    tacticals: Mapping[int, str]


def loadNameBook(conn: sqlite3.Connection) -> NameBook:
    return NameBook(
        items=name_repo.loadGameNames(conn, name_repo.KIND_ITEM),
        traits=name_repo.loadGameNames(conn, name_repo.KIND_TRAIT),
        masteries=name_repo.loadGameNames(conn, name_repo.KIND_MASTERY),
        tacticals=name_repo.loadGameNames(conn, name_repo.KIND_TACTICAL),
    )


# ---- 値の読み取りと書式 ----


def toNumber(value: Any) -> int | float | None:
    """数値(真偽値は除く)なら返す。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _code(value: Any) -> int | None:
    number = toNumber(value)
    return number if isinstance(number, int) else None


def formatCount(value: Any) -> str:
    """回数や量。3桁ごとにカンマを入れる。値がなければ「—」。"""
    number = toNumber(value)
    if number is None:
        return MISSING
    return f"{round(number):,}"


def formatSeconds(value: Any) -> str:
    """秒を「分:秒」にする(1時間を超えても分で数える)。"""
    number = toNumber(value)
    if number is None or number < 0:
        return MISSING
    minutes, seconds = divmod(round(number), 60)
    return f"{minutes}:{seconds:02d}"


def formatTenths(value: Any) -> str:
    """小数1桁にする(CC の時間の秒など。単位は呼び名の側に書く)。負の値は「—」。"""
    number = toNumber(value)
    if number is None or number < 0:
        return MISSING
    return f"{number:,.1f}"


def formatSigned(value: Any) -> str:
    """増減。正なら「+」を付ける。"""
    number = toNumber(value)
    if number is None:
        return MISSING
    rounded = round(number)
    return f"+{rounded}" if rounded > 0 else f"{rounded}" if rounded < 0 else "±0"


def nameOf(names: Mapping[int, str], value: Any) -> str:
    """番号の名前。名前がなければ番号、番号でもなければ「—」。"""
    code = _code(value)
    if code is None:
        return MISSING
    return names.get(code, str(code))


def withLevel(name: str, level: Any) -> str:
    code = _code(level)
    return name if code is None or name == MISSING else f"{name} Lv{code}"


def skillLetter(value: Any) -> str:
    """スキルの番号を、T、Q、W、E、R、D のどれかにする(モジュールの説明を参照)。"""
    code = _code(value)
    if code is None:
        return UNKNOWN_SKILL_LETTER
    if 1_000_000 <= code < 2_000_000 and code % 100 == 0:
        slot = code % 1000 // 100
        if 1 <= slot <= len(CHARACTER_SKILL_LETTERS):
            return CHARACTER_SKILL_LETTERS[slot - 1]
    if 3_000_000 <= code < 4_000_000 and code % 1000 == 0:
        return WEAPON_SKILL_LETTER
    return UNKNOWN_SKILL_LETTER


def _orderedValues(value: Any) -> list[Any]:
    """キーが数字の辞書を、キーの数の順に並べた値にする。"""
    if not isinstance(value, dict):
        return []
    keyed = [
        (int(key), item) for key, item in value.items() if str(key).isascii() and str(key).isdigit()
    ]
    return [item for _key, item in sorted(keyed, key=lambda pair: pair[0])]


def _codeList(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


# ---- 数字の表の項目 ----


@dataclass(frozen=True)
class StatField:
    """数字の表の1項目。label は画面に出す呼び名、key は成績の JSON のキー。"""

    label: str
    key: str
    format: Callable[[Any], str] = formatCount


@dataclass(frozen=True)
class StatGroup:
    """数字の表のまとまり(「戦闘」など)。rank_fields は Rank の試合だけ、後ろに足す項目。"""

    title: str
    fields: tuple[StatField, ...]
    rank_fields: tuple[StatField, ...] = ()


# 数字の表: 列ごとに、上から並べるまとまり。呼び名の根拠は、モジュールの説明を参照。
# 「防御と回復」は呼び名が長いので1列を使い、ほかの2つは左の列に積む(3列では幅に収まらない)
NUMBER_COLUMNS: tuple[tuple[StatGroup, ...], ...] = (
    (
        StatGroup(
            "戦闘",
            (
                StatField("キル", "playerKill"),
                StatField("アシスト", "playerAssistant"),
                StatField("デス", "playerDeaths"),
                StatField("与ダメージ", "damageToPlayer"),
                StatField("与えたCC時間(秒)", "ccTimeToPlayer", formatTenths),
            ),
        ),
        StatGroup(
            "その他",
            (
                StatField("生存時間", "playTime", formatSeconds),
                StatField("動物", "monsterKill"),
            ),
            rank_fields=(
                StatField("RP", "mmrGain", formatSigned),
                StatField("試合の後の RP", "mmrAfter"),
            ),
        ),
    ),
    (
        StatGroup(
            "防御と回復",
            (
                StatField("プレイヤーから受けたダメージ", "damageFromPlayer"),
                StatField("シールドのダメージ吸収量", "protectAbsorb"),
                StatField("うちプレイヤーから", "damageOffsetedByShield_Player"),
                StatField("うち動物から", "damageOffsetedByShield_Monster"),
                StatField("回復量(自然回復を除く)", "healAmount"),
                StatField("味方への回復量", "teamRecover"),
            ),
        ),
    ),
)


def numberColumnLabels() -> list[list[str]]:
    """列ごとに、出ることがある呼び名をすべて返す(画面で列の幅を決めるため)。"""
    return [
        [field.label for group in groups for field in (*group.fields, *group.rank_fields)]
        for groups in NUMBER_COLUMNS
    ]


# ---- 表示の内容 ----


@dataclass(frozen=True)
class StatBlock:
    """数字の表の1つのまとまりの表示。rows は (呼び名, 値)。"""

    title: str
    rows: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class BuildView:
    """ビルドの表示(試合の履歴の「自分の成績」と「ビルド」の表示で共通)。

    weapon と tactical は、名前にレベルを付けたもの。equipment は (位置の呼び名, 名前) を5か所。
    core_trait はコアの特性の名前だけ(「ビルド」の表示の表の列)。traits はコアとサブを
    すべてつないだもの。値がなければ、どれも「—」。
    """

    weapon: str
    tactical: str
    equipment: tuple[tuple[str, str], ...]
    core_trait: str
    traits: str
    skills: str


@dataclass(frozen=True)
class OwnStatsView:
    """「自分の成績」のタブに出す内容。columns は数字の表の列ごとの、上から並べるまとまり。"""

    columns: tuple[tuple[StatBlock, ...], ...]
    build: BuildView


def _block(group: StatGroup, stats: Mapping[str, Any], *, is_rank: bool) -> StatBlock:
    fields = group.fields + (group.rank_fields if is_rank else ())
    return StatBlock(
        group.title, tuple((field.label, field.format(stats.get(field.key))) for field in fields)
    )


def describeBuild(stats: Mapping[str, Any], *, names: NameBook) -> BuildView:
    """成績からビルドを読み取る。値がない、または形が想定と違う項目は「—」にする。"""
    equipment = stats.get("equipment")
    equipment = equipment if isinstance(equipment, dict) else {}
    core = stats.get("traitFirstCore")
    core_name = nameOf(names.traits, core)
    first_subs = [nameOf(names.traits, code) for code in _codeList(stats.get("traitFirstSub"))]
    second_subs = [nameOf(names.traits, code) for code in _codeList(stats.get("traitSecondSub"))]
    trait_parts = [MISSING if core_name == MISSING else f"{core_name}(コア)"]
    trait_parts.append("、".join(first_subs) or MISSING)
    trait_parts.append("、".join(second_subs) or MISSING)
    order = [skillLetter(code) for code in _orderedValues(stats.get("skillOrderInfo"))]

    return BuildView(
        weapon=withLevel(
            nameOf(names.masteries, stats.get("bestWeapon")), stats.get("bestWeaponLevel")
        ),
        tactical=withLevel(
            nameOf(names.tacticals, stats.get("tacticalSkillGroup")),
            stats.get("tacticalSkillLevel"),
        ),
        equipment=tuple(
            (label, nameOf(names.items, equipment.get(str(slot))))
            for slot, label in EQUIPMENT_SLOTS
        ),
        core_trait=core_name,
        traits=" / ".join(trait_parts),
        skills=" ".join(order) if order else MISSING,
    )


def describeOwnStats(
    stats: Mapping[str, Any] | None, *, matching_mode: int, names: NameBook
) -> OwnStatsView | None:
    """表示する内容を作る。成績がなければ None(画面は NO_STATS_MESSAGE を出す)。"""
    if stats is None:
        return None
    is_rank = matching_mode == MODE_RANK
    columns = tuple(
        tuple(_block(group, stats, is_rank=is_rank) for group in groups)
        for groups in NUMBER_COLUMNS
    )
    return OwnStatsView(columns=columns, build=describeBuild(stats, names=names))
