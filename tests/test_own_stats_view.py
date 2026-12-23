"""自分の成績の表示(core/own_stats_view.py)のテスト。名前も成績も、すべて偽の値。"""

from er_encounter_search.core import own_stats_view as view
from er_encounter_search.store import db, name_repo
from fakes import FAKE_OWN_STATS

NAMES = view.NameBook(
    items={101101: "道具A", 202202: "道具B"},
    traits={7000000: "特性A", 7000001: "特性B", 7000002: "特性C"},
    masteries={6: "武器A"},
    tacticals={10: "戦術A"},
)
STATS = {
    **FAKE_OWN_STATS,
    "monsterKill": 25,
    "playTime": 1112,
    "bestWeapon": 6,
    "bestWeaponLevel": 20,
    "tacticalSkillGroup": 10,
    "tacticalSkillLevel": 2,
    "traitSecondSub": [7000003],
    # キーの数の順に並べる(1、2、3、4、5、6、10)。百の位の 1 は T(パッシブ)、2〜5 は Q〜R
    "skillOrderInfo": {
        "1": 1099100,
        "2": 1099200,
        "10": 1099400,
        "3": 1099300,
        "4": 3006000,
        "5": 1099500,
        "6": 12345,
    },
    "damageFromPlayer": 23456,
    "damageOffsetedByShield_Player": 1234,
    "protectAbsorb": 1567,
    "damageOffsetedByShield_Monster": 333,
    "healAmount": 4321,
    "teamRecover": 0,
    "ccTimeToPlayer": 12.34,
}
NORMAL = 2
RANK = 3


def blocksOf(described: view.OwnStatsView) -> list[view.StatBlock]:
    return [block for column in described.columns for block in column]


def rowsOf(described: view.OwnStatsView) -> dict[str, list[tuple[str, str]]]:
    return {block.title: list(block.rows) for block in blocksOf(described)}


def testDescribeNormalGame():
    described = view.describeOwnStats(STATS, matching_mode=NORMAL, names=NAMES)
    assert rowsOf(described) == {
        "戦闘": [
            ("キル", "3"),
            ("アシスト", "5"),
            ("デス", "1"),
            ("与ダメージ", "12,345"),
            # 単位(秒)は呼び名の側に書く
            ("与えたCC時間(秒)", "12.3"),
        ],
        "その他": [("生存時間", "18:32"), ("動物", "25")],
        "防御と回復": [
            ("プレイヤーから受けたダメージ", "23,456"),
            ("シールドのダメージ吸収量", "1,567"),
            ("うちプレイヤーから", "1,234"),
            ("うち動物から", "333"),
            ("回復量(自然回復を除く)", "4,321"),
            ("味方への回復量", "0"),
        ],
    }
    # 左の列に「戦闘」と「その他」を積み、右の列は「防御と回復」
    assert [[block.title for block in column] for column in described.columns] == [
        ["戦闘", "その他"],
        ["防御と回復"],
    ]
    assert described.build.weapon == "武器A Lv20"
    assert described.build.tactical == "戦術A Lv2"
    # 名前がない番号は、番号のまま出す
    assert described.build.equipment == (
        ("武器", "道具A"),
        ("胴", "道具B"),
        ("頭", "203303"),
        ("腕", "204404"),
        ("脚", "205505"),
    )
    assert described.build.traits == "特性A(コア) / 特性B、特性C / 7000003"
    assert described.build.skills == "T Q W D R ? E"


def testRankGameAddsRpToOtherGroup():
    described = view.describeOwnStats(STATS, matching_mode=RANK, names=NAMES)
    assert rowsOf(described)["その他"] == [
        ("生存時間", "18:32"),
        ("動物", "25"),
        ("RP", "+15"),
        ("試合の後の RP", "1,015"),
    ]


def testMissingValuesAreDashes():
    described = view.describeOwnStats({}, matching_mode=RANK, names=NAMES)
    for block in blocksOf(described):
        assert {value for _label, value in block.rows} == {"—"}, block.title
    assert (described.build.weapon, described.build.tactical) == ("—", "—")
    assert described.build.equipment == tuple(
        (label, "—") for label in ("武器", "胴", "頭", "腕", "脚")
    )
    assert described.build.traits == "— / — / —"
    assert described.build.skills == "—"


def testValuesOfUnexpectedTypesAreDashes():
    stats = {
        "playerKill": True,
        "playTime": -1,
        "ccTimeToPlayer": "12",
        "bestWeapon": "6",
        "equipment": [101101],
        "traitFirstSub": 7000001,
        "skillOrderInfo": {"x": 1099100, "1": "1099100"},
    }
    described = view.describeOwnStats(stats, matching_mode=NORMAL, names=NAMES)
    rows = {label: value for block in blocksOf(described) for label, value in block.rows}
    assert rows["キル"] == "—"
    assert rows["生存時間"] == "—"
    assert rows["与えたCC時間(秒)"] == "—"
    assert described.build.weapon == "—"
    assert {name for _slot, name in described.build.equipment} == {"—"}
    assert described.build.traits == "— / — / —"
    assert described.build.skills == "?"


def testDescribeBuildGivesCoreTraitAlone():
    # 「ビルド」の表示の表は、コアの特性の名前だけを出す(サブは下の欄)
    described = view.describeBuild(STATS, names=NAMES)
    assert described.core_trait == "特性A"
    assert described == view.describeOwnStats(STATS, matching_mode=RANK, names=NAMES).build
    assert view.describeBuild({"traitFirstCore": 7999999}, names=NAMES).core_trait == "7999999"
    assert view.describeBuild({"traitFirstCore": "7000000"}, names=NAMES).core_trait == "—"


def testNoStatsGivesNone():
    assert view.describeOwnStats(None, matching_mode=NORMAL, names=NAMES) is None


def testColumnLabelsIncludeRankFields():
    labels = view.numberColumnLabels()
    # 左の列は「戦闘」5つと「その他」2つに、Rank の2つ。右の列は「防御と回復」6つ
    assert [len(column) for column in labels] == [9, 6]
    assert labels[0][-2:] == ["RP", "試合の後の RP"]
    # 呼び出すたびに作り直す(呼んだ側が変えても、定数は変わらない)
    labels[0].clear()
    assert len(view.numberColumnLabels()[0]) == 9


def testFormatters():
    assert view.formatCount(1234567) == "1,234,567"
    assert view.formatCount(12.6) == "13"
    assert view.formatSeconds(59.6) == "1:00"
    assert view.formatSeconds(3725) == "62:05"
    assert view.formatSigned(0) == "±0"
    assert view.formatSigned(-12) == "-12"
    assert view.formatSigned(None) == "—"
    assert view.formatTenths(0) == "0.0"
    assert view.formatTenths(1234.56) == "1,234.6"
    assert view.formatTenths(-1) == "—"


def testSkillLetters():
    # 百の位の 1〜5 が T(パッシブ)、Q、W、E、R。武器のスキル(30YY000)は D
    codes = (1001100, 1001200, 1001300, 1001400, 1088500, 3025000)
    assert [view.skillLetter(code) for code in codes] == ["T", "Q", "W", "E", "R", "D"]
    for code in (1001600, 1001150, 3025100, 2001100, None, "1001100", True):
        assert view.skillLetter(code) == "?"


def testLoadNameBookReadsEachKind():
    conn = db.openDb(":memory:")
    try:
        with db.transaction(conn):
            name_repo.replaceGameNames(
                conn,
                {
                    name_repo.KIND_CHARACTER: {1: "キャラA"},
                    name_repo.KIND_ITEM: {101101: "道具A"},
                    name_repo.KIND_TRAIT: {7000000: "特性A"},
                    name_repo.KIND_MASTERY: {6: "武器A"},
                    name_repo.KIND_TACTICAL: {10: "戦術A"},
                },
                "u",
            )
        assert view.loadNameBook(conn) == NAMES.__class__(
            items={101101: "道具A"},
            traits={7000000: "特性A"},
            masteries={6: "武器A"},
            tacticals={10: "戦術A"},
        )
    finally:
        conn.close()
