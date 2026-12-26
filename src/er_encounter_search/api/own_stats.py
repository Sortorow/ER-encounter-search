"""試合一覧の自分の行から、保存する成績を取り出す。docs/PLAN_STATS.md 4.2節。

許可リスト(OWN_STATS_KEYS)にあるキーだけを残す。許可リストは、S2-0 で見えたキーのうち、
次に当たらないものすべて(後から取り直せないので、広めに残す):
- 文字列の値(他人の名前が入りうる)。
  ただし killDetails と deathDetails は、JSON を読んで数値の辞書にする
- killer か UserNum を含むキー
- 試合の表(games、account_games)にすでにあるキー(gameId、startDtm、matchingMode、characterNum、
  gameRank など)
- キーが数字でない辞書(creditSource。キーに何が入るか決まっていない)
- bot の印(mlbot)
- 公式リファレンスで使われていないとされたキー(battleZone で始まるキー、
  cobaltRandomPickRemoveCharacter、gainedNormalMmrKFactor)

許可したキーでも、値の形が想定と違えば捨てる(試合の取得は失敗にしない)。想定する形は次のどれか:
- 数値(整数、小数、真偽値)
- 数値の配列
- キーが数字の辞書で、値が数値か数値の配列

許可リストにも、上の「残さないもの」にもないキーは、API に後から増えたものとみなす。名前と型だけを
記録し、値は残さない(findUnknownFields。docs/PLAN_REFACTORING.md の R1-5)。
"""

import json
import math
import re
from typing import Any

# 許可リストの版。キーを足したときと、値の読み方(isAllowedValue など)を変えたときに上げる。
# 上げると、次の同期で試合一覧を最後まで読み直し、古い版で保存した試合の成績を埋め直す
# (core/my_games_sync.py)。埋め直せるのは、API が返す直近90日分だけ
OWN_STATS_KEYS_VERSION = 1

# JSON の文字列で返る、キャラの番号から回数への辞書(倒したキャラ、倒されたキャラ)
DETAIL_COUNT_KEYS = frozenset({"killDetails", "deathDetails"})

# 残さないと決めたキー(モジュールの説明を参照)。知らないキーとして記録しないために使う。
# 末尾に数字が付いたもの(causeOfDeath2 など)も、同じ扱いにする
EXCLUDED_KEYS = frozenset(
    {
        # 試合の表にあるもの
        "nickname",
        "gameId",
        "matchingMode",
        "matchingTeamMode",
        "seasonId",
        "characterNum",
        "gameRank",
        "teamNumber",
        "startDtm",
        # bot の印(isMLBot と botLevel は、試合詳細の行にだけある)
        "mlbot",
        "isMLBot",
        "botLevel",
        # 文字列
        "language",
        "serverName",
        "placeOfStart",
        "placeOfDeath",
        "causeOfDeath",
        "killDetail",
        "experimentResultType",
        "gimmickEvidenceLockerCount",
        # キーが数字でない辞書
        "creditSource",
        # 使われていないとされたもの
        "cobaltRandomPickRemoveCharacter",
        "gainedNormalMmrKFactor",
        "teamDownInAutoResurrection",
        "teamDownDeactiveAutoResurrection",
        "teamRepeatDownInAutoResurrection",
        "teamRepeatDownDeactiveAutoResurrection",
    }
)
EXCLUDED_KEY_PREFIX = "battleZone"
EXCLUDED_KEY_PARTS = ("killer", "UserNum")
# 記録してよいキーの名前。想定外の応答で、キーに名前などの値が入っていても残さないため
_FIELD_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")

OWN_STATS_KEYS = frozenset(
    {
        "accountLevel",
        "activeInstallation",
        "activelyGainedCredits",
        "adaptiveForce",
        "adaptiveForceAmplify",
        "adaptiveForceAttack",
        "addSurveillanceCamera",
        "addTelephotoCamera",
        "amplifierToMonster",
        "areaCodeFSZ",
        "areaCodeTSZ1",
        "areaCodeTSZ2",
        "attackPower",
        "attackRange",
        "attackSpeed",
        "baseExp",
        "bestWeapon",
        "bestWeaponLevel",
        "bonusCoin",
        "bonusExp",
        "botAdded",
        "botRemain",
        "breakCount",
        "campFireCraftEpic",
        "campFireCraftLegendary",
        "campFireCraftRare",
        "campFireCraftUncommon",
        "ccTimeToPlayer",
        "characterLevel",
        "clutchCount",
        "collectItemForLog",
        "combatPaddleOccupationCount",
        "coolDownReduction",
        "craftEpic",
        "craftLegend",
        "craftMythic",
        "craftRare",
        "craftUncommon",
        "creditPaddleOccupationCount",
        "creditRevivalCount",
        "creditRevivedOthersCount",
        "crExperimentalCredit",
        "crExperimentReward",
        "crGetAnimal",
        "crGetAssist",
        "crGetByGuideRobot",
        "crGetCreditBonus",
        "crGetKill",
        "crGetMutant",
        "crGetPhaseStart",
        "crGetTimeElapsed",
        "criticalStrikeChance",
        "criticalStrikeDamage",
        "crUseActivationModule",
        "crUseForceCore",
        "crUseMeteorite",
        "crUseMythril",
        "crUseRemoteDrone",
        "crUseRootkit",
        "crUseTreeOfLife",
        "crUseUpgradeTacticalSkill",
        "crUseVFBloodSample",
        "damageFromMonster",
        "damageFromPlayer",
        "damageFromPlayer_basic",
        "damageFromPlayer_direct",
        "damageFromPlayer_itemSkill",
        "damageFromPlayer_skill",
        "damageFromPlayer_trap",
        "damageFromPlayer_uniqueSkill",
        "damageOffsetedByShield_Monster",
        "damageOffsetedByShield_Player",
        "damageToGuideRobot",
        "damageToMonster",
        "damageToMonster_basic",
        "damageToMonster_direct",
        "damageToMonster_itemSkill",
        "damageToMonster_skill",
        "damageToMonster_trap",
        "damageToMonster_uniqueSkill",
        "damageToPlayer",
        "damageToPlayer_basic",
        "damageToPlayer_direct",
        "damageToPlayer_itemSkill",
        "damageToPlayer_Shield",
        "damageToPlayer_skill",
        "damageToPlayer_trap",
        "damageToPlayer_uniqueSkill",
        "deathDetails",
        "deathsPhaseOne",
        "deathsPhaseThree",
        "deathsPhaseTwo",
        "defense",
        "duration",
        "enterDimensionEmpoweredRift",
        "enterDimensionRift",
        "enterTurbulentRift",
        "equipFirstItemForLog",
        "equipment",
        "equipmentGrade",
        "escapeState",
        "eventMissionResult",
        "exceptPreMadeTeam",
        "finalInfusion",
        "fishingCount",
        "foodCraftCount",
        "gainExp",
        "gambit",
        "getBoriReward",
        "getBuffCubeGold",
        "getBuffCubeGreen",
        "getBuffCubePurple",
        "getBuffCubeRed",
        "getBuffCubeSkyBlue",
        "gimmickAppleDropped",
        "gimmickDrumAttackCount",
        "gimmickDrumDroppedHitCount",
        "gimmickDrumUseCount",
        "gimmickGrandfatherClockUseCount",
        "gimmickHospitalDiscountRate",
        "giveUp",
        "growthPaddleOccupationCount",
        "guideRobotFlagShip",
        "guideRobotRadial",
        "guideRobotSignature",
        "guideRobotWeatherDropPickUpCount",
        "guideRobotWeatherObjectCount",
        "healAmount",
        "hpRegen",
        "infusionRelicUseVFCredit",
        "infusionReRollUseVFCredit",
        "infusionStoreUseVFCredit",
        "infusionTraitUseVFCredit",
        "innocentGiveUp",
        "intentionalDeathNoAttack",
        "intentionalDeathNoSkill",
        "isInnocentGiveUp",
        "isLeavingBeforeCreditRevivalTerminate",
        "IsLeavingBeforeCreditRevivalTerminate",
        "itemShredderGainVFCredit",
        "itemTransferredConsole",
        "itemTransferredDrone",
        "killAlphaGainVFCredit",
        "killBatGainVFCredit",
        "killBearGainVFCredit",
        "killBoarGainVFCredit",
        "killChickenGainVFCredit",
        "killDetails",
        "killDroneGainVFCredit",
        "killGamma",
        "killGammaGainVFCredit",
        "killItemBountyGainVFCredit",
        "killMonsters",
        "killOmegaGainVFCredit",
        "killPlayerGainVFCredit",
        "killRavenGainVFCredit",
        "killsPhaseOne",
        "killsPhaseThree",
        "killsPhaseTwo",
        "killTurretGainVFCredit",
        "killWicklineGainVFCredit",
        "killWildDogGainVFCredit",
        "killWolfGainVFCredit",
        "kingsGambit",
        "kioskExchangeCredit",
        "kioskFromEscapeKeyUseVFCredit",
        "kioskFromMaterialUseVFCredit",
        "kioskFromRevivalUseVFCredit",
        "lifeSteal",
        "mainWeather",
        "masteryLevel",
        "matchSize",
        "maxHp",
        "maxSp",
        "milliTournamentKillScore",
        "mmrAfter",
        "mmrAvg",
        "mmrBefore",
        "mmrGain",
        "mmrGainGambit",
        "mmrGainInGame",
        "mmrLossEntryCost",
        "monsterKill",
        "moveSpeed",
        "normalLifeSteal",
        "outOfCombatMoveSpeed",
        "playerAssistant",
        "playerDeaths",
        "playerKill",
        "playTime",
        "preMade",
        "premadeMatchingType",
        "protectAbsorb",
        "questCompletedMaxRank",
        "questResultType",
        "questStepClear",
        "rankPoint",
        "remoteDroneUseVFCreditAlly",
        "remoteDroneUseVFCreditMySelf",
        "removeOrb",
        "removeSurveillanceCamera",
        "removeTelephotoCamera",
        "restrictedAreaAccelerated",
        "restrictedAreaDeathWithoutBattle",
        "restrictedOverrideCount",
        "restrictedOverrideList",
        "resurrectionKitToCredit",
        "resurrectionKitUsageCount",
        "reunitedCount",
        "routeIdOfStart",
        "routeSlotId",
        "safeAreas",
        "scoredPoint",
        "sightRange",
        "skillAmp",
        "skillLevelInfo",
        "skillLifeSteal",
        "skillOrderInfo",
        "skinCode",
        "spRegen",
        "squadRumbleRank",
        "startingItems",
        "subWeather",
        "sumGetBuffCube",
        "sumUsedVFCredits",
        "survivableTime",
        "survivalTimerPaddleOccupationCount",
        "tacticalSkillGroup",
        "tacticalSkillLevel",
        "tacticalSkillUpgradeUseVFCredit",
        "tacticalSkillUseCount",
        "teamBattleZoneDown",
        "teamDown",
        "teamDownCanEliminate",
        "teamDownCanNotEliminate",
        "teamElimination",
        "teamKill",
        "teamRecover",
        "teamRepeatDown",
        "teamRepeatDownCanEliminate",
        "teamRepeatDownCanNotEliminate",
        "teamSpectator",
        "terminateCount",
        "terminateCountCanNotEliminate",
        "timeSpentInBriefingRoom",
        "totalDoubleKill",
        "totalExtraKill",
        "totalFieldKill",
        "totalGainVFCredit",
        "totalQuadraKill",
        "totalTime",
        "totalTKPerMin",
        "totalTripleKill",
        "totalTurbineTakeOver",
        "totalUseVFCredit",
        "totalVFCredits",
        "tournamentRankScore",
        "traitFirstCore",
        "traitFirstSub",
        "traitSecondSub",
        "trapDamage",
        "treeOfLifeSpawn",
        "unknownKill",
        "usedNormalHealPack",
        "usedNormalShieldPack",
        "usedPairLoop",
        "usedReinforcedHealPack",
        "usedReinforceShieldPack",
        "usedVFCredits",
        "useEmoticonCount",
        "useEmpDrone",
        "useGadget",
        "useGuideRobot",
        "useHyperLoop",
        "useOrb",
        "useReconDrone",
        "useSecurityConsole",
        "usingDefaultGameOption",
        "versionMajor",
        "versionMinor",
        "victory",
        "viewContribution",
        "watchTime",
        "winFromDimensionEmpoweredRift",
        "winFromDimensionRift",
    }
)


def _isNumber(value: Any) -> bool:
    if isinstance(value, bool | int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _isNumberList(value: Any) -> bool:
    return isinstance(value, list) and all(_isNumber(item) for item in value)


def _isDigitKey(key: Any) -> bool:
    return isinstance(key, str) and key.isascii() and key.isdigit()


def isAllowedValue(value: Any) -> bool:
    """保存してよい形の値か(モジュールの説明を参照)。"""
    if _isNumber(value) or _isNumberList(value):
        return True
    if isinstance(value, dict):
        return all(
            _isDigitKey(key) and (_isNumber(item) or _isNumberList(item))
            for key, item in value.items()
        )
    return False


def parseDetailCounts(value: Any) -> dict[str, int] | None:
    """killDetails、deathDetails を、キャラの番号(文字列)から回数への辞書にする。

    API は JSON の文字列で返す(S2-0 で確かめた)。辞書で返るようになっても受け付ける。
    キーが数字でない、値が整数でない、JSON として読めない、のどれかなら None。
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict):
        return None
    for key, count in value.items():
        if not _isDigitKey(key) or isinstance(count, bool) or not isinstance(count, int):
            return None
    return value


def extractOwnStats(raw: dict[str, Any]) -> dict[str, Any]:
    """一覧の1行(自分の行)から、許可リストにあって形が正しい値だけを取り出す。"""
    stats: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in OWN_STATS_KEYS:
            continue
        if key in DETAIL_COUNT_KEYS:
            value = parseDetailCounts(value)
            if value is None:
                continue
        if isAllowedValue(value):
            stats[key] = value
    return stats


def isKnownKey(key: str) -> bool:
    """許可リストにあるか、残さないと決めたキーか。"""
    return (
        key in OWN_STATS_KEYS
        or key.rstrip("0123456789") in EXCLUDED_KEYS
        or key.startswith(EXCLUDED_KEY_PREFIX)
        or any(part in key for part in EXCLUDED_KEY_PARTS)
    )


def _typeName(value: Any) -> str:
    return "null" if value is None else type(value).__name__


def findUnknownFields(raw: dict[str, Any]) -> dict[str, str]:
    """一覧の1行にある、知らないキーの名前と、値の型の名前(int、str など)を返す。

    値は返さない(他人の名前が入りうるため)。
    """
    return {
        key: _typeName(value)
        for key, value in raw.items()
        if _FIELD_NAME_PATTERN.fullmatch(key) and not isKnownKey(key)
    }


def mergeUnknownFields(base: dict[str, str], added: dict[str, str]) -> dict[str, str]:
    """知らないキーの記録を合わせる。前の型を残す(null だったものだけ、分かった型にする)。"""
    merged = dict(base)
    for key, type_name in added.items():
        if merged.get(key, "null") == "null":
            merged[key] = type_name
    return merged
