"""scripts/spike_stats.py のテスト。実際の API もダウンロードも使わず、合成したデータだけを使う。"""

import importlib.util
import json
from pathlib import Path

from er_encounter_search.api.client import TransportResponse
from fakes import (
    TEST_API_KEY,
    FakeDownloadServer,
    QueuedTransport,
    jsonResponse,
    makeClient,
    makeGameRow,
)

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "spike_stats.py"
DOWNLOAD_URL = "https://cdn.example.invalid/l10n/Japanese.txt?sig=secret-token"
OTHER_NAME = "SomeoneElse"
GAME_ID_NORMAL = 98765431
GAME_ID_RANK = 98765432


def loadScript():
    spec = importlib.util.spec_from_file_location("spike_stats", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


spike_stats = loadScript()

L10N_TEXT = "\n".join(
    [
        "Character/Name/1┃ジャッキー",
        "Item/Name/101101┃包丁",
        "Item/Desc/101101┃説明",
        "Item/Name/202202┃帽子",
        "Skill/Name/1001100┃スキルの名前",
        "Trait/Name/7000201┃特性の名前",
        "Area/Name/Hotel┃ホテル",
        "区切りのない行",
    ]
)


def makeOwnRow(game_id: int, mode: int, **overrides):
    """成績のフィールドを含む、自分の試合一覧の行。overrides で値を変えられる。"""
    fields = {
        "nickname": "MyPlayer",
        "matchingMode": mode,
        "seasonId": 37 if mode == 3 else 0,
        "characterNum": 1,
        "playerKill": 4,
        "damageToPlayer": 12345,
        "equipment": {"0": 101101, "2": 202202},
        "skillOrderInfo": {"1": 1001100, "2": 1001200},
        "traitFirstCore": 7000201,
        "traitFirstSub": [7010101, 7010201],
        "masteryLevel": {"1": 12, "101": 9},
        # 他人の名前や識別子が入りうる、古いフィールド
        "killer": OTHER_NAME,
        "killerUserNum": 555001,
        "killDetails": {OTHER_NAME: 1},
        "deathDetails": {"5": 1},
        "language": "Japanese",
    }
    fields.update(overrides)
    return makeGameRow(game_id, **fields)


# ---- 値の出し方 ----


def testDescribeValueHidesStringsAndOtherPlayers():
    assert spike_stats.describeValue("killer", OTHER_NAME) == "<値は出さない: str>"
    assert spike_stats.describeValue("killerUserNum", 555001) == "<値は出さない: int>"
    assert spike_stats.describeValue("gameId", GAME_ID_RANK) == "<値は出さない: int>"
    assert spike_stats.describeValue("language", "Japanese") == "<文字列: 8 文字>"
    # キーが数字でない辞書は、キーに名前が入りうるので形だけ
    assert spike_stats.describeValue("killDetails", {OTHER_NAME: 1}) == {
        "type": "dict",
        "size": 1,
        "key_kinds": ["other"],
        "value_types": ["int"],
    }


def testDescribeValueShowsNumbersAndNumericStructures():
    assert spike_stats.describeValue("playerKill", 4) == 4
    assert spike_stats.describeValue("gambit", False) is False
    assert spike_stats.describeValue("mmrAfter", None) is None
    assert spike_stats.describeValue("equipment", {"0": 101101}) == {"0": 101101}
    assert spike_stats.describeValue("totalVFCredit", [0, 10, 25]) == [0, 10, 25]
    assert spike_stats.describeValue("equipFirstItemForLog", {"0": [101101, 101102]}) == {
        "0": [101101, 101102]
    }
    # 配列の中に文字列があれば、形だけ
    assert spike_stats.describeValue("mixed", [1, "x"]) == {
        "type": "list",
        "length": 2,
        "element_types": ["int", "str"],
    }


# ---- 自分の試合一覧 ----


def testSummarizeOwnRowsGivesExamplesPerModeAndRankValues():
    rows = [
        makeOwnRow(GAME_ID_NORMAL, 2),
        makeOwnRow(GAME_ID_RANK, 3, mmrGain=24, mmrAfter=None, gambit=True),
    ]
    summary = spike_stats.summarizeOwnRows(rows)
    assert summary["rows"] == 2
    assert summary["modes"] == {"2": 1, "3": 1}
    assert summary["season_ids_by_mode"] == {"2": ["0"], "3": ["37"]}
    assert "mmrGain" in summary["keys"]["some_rows"]
    assert "killer" in summary["string_keys"]
    assert summary["types"]["traitFirstSub"] == ["list"]
    rank_example = summary["example_rows"]["rank"]
    assert rank_example["playerKill"] == 4
    assert rank_example["equipment"] == {"0": 101101, "2": 202202}
    assert rank_example["killer"] == "<値は出さない: str>"
    assert rank_example["gameId"] == "<値は出さない: int>"
    assert summary["rank_rows"] == [
        {
            "characterNum": 1,
            "gambit": True,
            "gameRank": rows[1]["gameRank"],
            "mmrAfter": None,
            "mmrGain": 24,
        }
    ]
    text = json.dumps(summary, ensure_ascii=False)
    assert OTHER_NAME not in text
    assert str(GAME_ID_RANK) not in text


def testSummarizeOwnRowsSaysWhenModeIsMissing():
    summary = spike_stats.summarizeOwnRows([makeOwnRow(GAME_ID_NORMAL, 2)])
    assert summary["example_rows"]["rank"] == "この範囲に、このモードの行がありません"
    assert summary["rank_rows"] == []


def testCollectCodesGathersItemSkillTraitAndMasteryCodes():
    codes = spike_stats.collectCodes(makeOwnRow(GAME_ID_RANK, 3))
    assert codes["equipment"] == [101101, 202202]
    assert codes["skillOrderInfo"] == [1001100, 1001200]
    assert codes["traitFirstCore"] == [7000201]
    assert codes["traitFirstSub"] == [7010101, 7010201]
    assert codes["masteryLevel(キー)"] == [1, 101]
    assert codes["characterNum"] == [1]


# ---- シーズンとランク ----


def testPickCurrentSeasonIdPrefersSeasonData():
    seasons = [{"seasonID": 36, "isCurrent": 0}, {"seasonID": 37, "isCurrent": 1}]
    assert spike_stats.pickCurrentSeasonId(seasons, []) == (37, "Season の isCurrent(seasonID)")


def testPickCurrentSeasonIdFallsBackToRankRows():
    rows = [makeOwnRow(1, 3, seasonId=35), makeOwnRow(2, 3, seasonId=36), makeOwnRow(3, 2)]
    assert spike_stats.pickCurrentSeasonId([], rows) == (36, "試合一覧の Rank の行の seasonId")
    assert spike_stats.pickCurrentSeasonId([], [makeOwnRow(3, 2)]) == (
        None,
        "シーズンを決められませんでした",
    )


# ---- 言語データ ----


def testSummarizeL10nCountsPrefixesAndLooksUpCodes():
    codes = {"equipment": [101101, 999999], "traitFirstCore": [7000201]}
    summary = spike_stats.summarizeL10n(L10N_TEXT, codes)
    assert summary["lines_with_separator"] == 7
    assert summary["top_prefixes"]["Item/Name"] == 2
    assert summary["top_prefixes"]["Area/Name"] == 1
    # 例を出すのは、装備・特性・スキルなどのキーだけ
    assert summary["examples"]["Item/Name"] == ["Item/Name/101101┃包丁", "Item/Name/202202┃帽子"]
    assert "Area/Name" not in summary["examples"]
    assert summary["code_lookup"] == {
        "equipment": {"101101": ["Item/Name/101101", "Item/Desc/101101"], "999999": []},
        "traitFirstCore": {"7000201": ["Trait/Name/7000201"]},
    }


# ---- 本体 ----


def makeRecordedClient(tmp_path, responses):
    recorder = spike_stats.RecordingTransport(QueuedTransport(responses), tmp_path)
    return makeClient(recorder), recorder


def userResponse() -> TransportResponse:
    return jsonResponse({"code": 200, "user": {"userId": "uid-temp", "nickname": "MyPlayer"}})


def testRunSpikeReadsUntilBothModesAndHidesOtherPlayers(tmp_path):
    responses = [
        userResponse(),
        # 1ページ目は Normal だけなので、2ページ目も読む
        jsonResponse({"code": 200, "userGames": [makeOwnRow(GAME_ID_NORMAL, 2)], "next": 7}),
        jsonResponse({"code": 200, "userGames": [makeOwnRow(GAME_ID_RANK, 3, mmrGain=24)]}),
        jsonResponse({"code": 200, "data": [{"seasonID": 37, "isCurrent": 1, "name": "S7"}]}),
        jsonResponse({"code": 200, "userRank": {"nickname": "MyPlayer", "mmr": 4321, "rank": 99}}),
        jsonResponse({"code": 200, "data": {"l10Path": DOWNLOAD_URL}}),
    ]
    client, recorder = makeRecordedClient(tmp_path, responses)
    downloads = FakeDownloadServer({DOWNLOAD_URL: L10N_TEXT.encode("utf-8")})

    report = spike_stats.runSpike(client, recorder, "MyPlayer", tmp_path, lambda: downloads)

    assert report["list"]["pages_read"] == 2
    assert report["list"]["modes"] == {"2": 1, "3": 1}
    assert report["season"]["rows"] == [{"seasonID": 37, "isCurrent": 1, "name": "S7"}]
    assert report["rank"]["season_id_used"] == 37
    assert report["rank"]["user_rank"] == {"mmr": 4321, "nickname": "<文字列: 8 文字>", "rank": 99}
    assert report["l10n"]["url"] == {
        "host": "cdn.example.invalid",
        "path": "/l10n/Japanese.txt",
        "has_query": True,
    }
    assert report["l10n"]["code_lookup"]["equipment"]["101101"][0] == "Item/Name/101101"
    # 呼んだ API: ユーザー、一覧2ページ、シーズン、ランク、言語データ
    urls = [call[0] for call in recorder.inner.calls]
    assert len(urls) == 6
    assert urls[3].endswith("/v2/data/Season")
    assert "/v1/rank/uid/uid-temp/37/3" in urls[4]
    assert len(recorder.saved_files) == 6
    assert (tmp_path / "l10n_Japanese.txt").read_text(encoding="utf-8") == L10N_TEXT

    # 他人の名前、gameId、ダウンロードの署名は、要約に出さない
    text = json.dumps(report, ensure_ascii=False)
    assert OTHER_NAME not in text
    assert str(GAME_ID_RANK) not in text
    assert "secret-token" not in text
    # APIキーは、要約にも保存したファイルにも出さない
    assert TEST_API_KEY not in text
    for path in tmp_path.iterdir():
        assert TEST_API_KEY not in path.read_text(encoding="utf-8")


def testRunSpikeContinuesWhenSeasonAndRankFail(tmp_path):
    responses = [
        userResponse(),
        # next がないので1ページで終わる(Normal の行がないまま)
        jsonResponse({"code": 200, "userGames": [makeOwnRow(GAME_ID_RANK, 3, seasonId=36)]}),
        jsonResponse({"code": 500}, status_code=500),
        jsonResponse({"code": 404, "message": "Not Found"}),
        jsonResponse({"code": 200, "data": {"l10Path": DOWNLOAD_URL}}),
    ]
    client, recorder = makeRecordedClient(tmp_path, responses)
    downloads = FakeDownloadServer({DOWNLOAD_URL: L10N_TEXT.encode("utf-8")})

    report = spike_stats.runSpike(client, recorder, "MyPlayer", tmp_path, lambda: downloads)

    assert report["list"]["pages_read"] == 1
    assert report["list"]["example_rows"]["normal"] == "この範囲に、このモードの行がありません"
    assert report["season"]["error"].startswith("ApiError")
    # シーズンが取れなければ、一覧の Rank の行のシーズンでランクを取る
    assert report["rank"]["season_id_used"] == 36
    assert report["rank"]["not_found"] is True
    assert "code_lookup" in report["l10n"]
