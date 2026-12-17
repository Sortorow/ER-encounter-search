"""scripts/spike_tactical.py のテスト。実際の API もダウンロードも使わず、偽のデータだけを使う。"""

import importlib.util
import json
import sqlite3
from pathlib import Path

from er_encounter_search.store.db import openDb
from fakes import (
    TEST_API_KEY,
    FakeDownloadServer,
    QueuedTransport,
    jsonResponse,
    makeClient,
)

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "spike_tactical.py"
DOWNLOAD_URL = "https://cdn.example.invalid/l10n/Japanese.txt?sig=secret-token"


def loadScript():
    spec = importlib.util.spec_from_file_location("spike_tactical", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


spike_tactical = loadScript()

# 表の名前と列の名前は、ありそうな形にした偽のもの。値もすべて偽
HASH_BODY = {
    "code": 200,
    "data": {
        "Season": "h1",
        "Skill": "h2",
        "TacticalSkillSet": "h3",
        "TacticalSkillSetGroup": "h4",
        "Bad Name/../x": "h5",
    },
}
GROUP_ROWS = [
    {"group": 80, "level": 1, "tacticalSkillSet": 900001},
    {"group": 80, "level": 2, "tacticalSkillSet": 900002},
]
SET_ROWS = [{"code": 900001, "skillCode": 800001}, {"code": 900002, "skillCode": 800002}]
SKILL_ROWS = [
    {"code": 800001, "group": 700001, "name": "Fake1"},
    {"code": 800002, "group": 700001, "name": "Fake2"},
    {"code": 123456, "group": 654321, "name": "Unrelated"},
]
L10N_TEXT = "\n".join(
    [
        "TacticalSkillSet/Code/Name/900001┃戦術A",
        "TacticalSkillSet/Code/Name/900002┃戦術A",
        "Skill/Group/Name/700001┃スキルA",
        "Skill/Group/Name/654321┃関係しないスキル",
        "Character/Name/1┃キャラA",
    ]
)


def makeRecordedClient(tmp_path, responses):
    recorder = spike_tactical.RecordingTransport(QueuedTransport(responses), tmp_path)
    return makeClient(recorder), recorder


def tableResponse(rows):
    return jsonResponse({"code": 200, "message": "Success", "data": rows})


def makeOwnDb(path: Path) -> None:
    """自分の DB(偽の試合と成績)。"""
    conn = openDb(path)
    games = [(1, 2, 80, 2), (2, 2, 80, 2), (3, 3, 80, 1), (4, 2, 30, 2)]
    for game_id, mode, group, level in games:
        conn.execute(
            "INSERT INTO my_games(game_id, start_dtm, matching_mode, my_nickname, my_team_number,"
            " fetched_at) VALUES (?, '2026-12-01T00:00:00+09:00', ?, 'MyPlayer', 1, '2026-12-01')",
            (game_id, mode),
        )
        stats = {"tacticalSkillGroup": group, "tacticalSkillLevel": level, "playerKill": 3}
        conn.execute(
            "INSERT INTO my_game_stats(game_id, stats_json, keys_version, fetched_at)"
            " VALUES (?, ?, 1, '2026-12-01T00:00:00+09:00')",
            (game_id, json.dumps(stats)),
        )
    conn.commit()
    conn.close()


def testExtractTableNamesFromDictOrList():
    assert spike_tactical.extractTableNames(HASH_BODY["data"]) == [
        "Season",
        "Skill",
        "TacticalSkillSet",
        "TacticalSkillSetGroup",
    ]
    listed = ["Skill", {"name": "TacticalSkill"}, {"metaType": "Season"}, {"other": 1}, 5]
    assert spike_tactical.extractTableNames(listed) == ["Season", "Skill", "TacticalSkill"]
    assert spike_tactical.extractTableNames(None) == []


def testPickTacticalTablesCapsTheCount():
    names = [f"Tactical{index}" for index in range(8)] + ["Skill", "tacticalLower"]
    picked, skipped = spike_tactical.pickTacticalTables(names)
    assert len(picked) == spike_tactical.MAX_TACTICAL_TABLES
    assert len(picked) + len(skipped) == 9
    assert "Skill" not in picked + skipped


def testCollectIntsLooksIntoListsAndDictsButNotBools():
    value = [{"a": 1, "b": [2, {"c": 3}], "d": True, "e": "4", "f": 5.0}]
    assert spike_tactical.collectInts(value) == {1, 2, 3}


def testSummarizeOwnGamesCountsCombinationsReadOnly(tmp_path):
    db_path = tmp_path / "encounters.db"
    makeOwnDb(db_path)
    before = db_path.read_bytes()
    own = spike_tactical.summarizeOwnGames(db_path)
    assert own == {
        "games_with_stats": 4,
        "combinations": [
            {"mode": 2, "group": 30, "level": 2, "games": 1},
            {"mode": 2, "group": 80, "level": 2, "games": 2},
            {"mode": 3, "group": 80, "level": 1, "games": 1},
        ],
    }
    assert db_path.read_bytes() == before
    # ほかの成績(キル数)は出さない
    assert "playerKill" not in json.dumps(own)


def testSummarizeOwnGamesDoesNotCreateMissingDb(tmp_path):
    db_path = tmp_path / "none.db"
    assert spike_tactical.summarizeOwnGames(db_path) == "DB がありません"
    assert not db_path.exists()


def testSummarizeOwnGamesWithoutStatsTable(tmp_path):
    db_path = tmp_path / "old.db"
    sqlite3.connect(db_path).close()
    assert spike_tactical.summarizeOwnGames(db_path).startswith("成績を読めません")


def testRunSpikeReadsTacticalAndSkillTablesWithSavedL10n(tmp_path):
    (tmp_path / spike_tactical.L10N_FILE_NAME).write_text(L10N_TEXT, encoding="utf-8")
    db_path = tmp_path / "encounters.db"
    makeOwnDb(db_path)
    responses = [
        jsonResponse(HASH_BODY),
        tableResponse(SET_ROWS),  # TacticalSkillSet(名前の順)
        tableResponse(GROUP_ROWS),  # TacticalSkillSetGroup
        tableResponse(SKILL_ROWS),
    ]
    client, recorder = makeRecordedClient(tmp_path, responses)

    report = spike_tactical.runSpike(client, recorder, tmp_path, db_path)

    urls = [call[0] for call in recorder.inner.calls]
    assert [url.rsplit("/", 1)[1] for url in urls] == [
        "hash",
        "TacticalSkillSet",
        "TacticalSkillSetGroup",
        "Skill",
    ]
    assert report["hash"]["tactical_tables"] == ["TacticalSkillSet", "TacticalSkillSetGroup"]
    group_table = report["tactical_tables"]["TacticalSkillSetGroup"]
    assert group_table["rows"] == GROUP_ROWS
    assert group_table["columns"] == {
        "group": ["int"],
        "level": ["int"],
        "tacticalSkillSet": ["int"],
    }
    # スキルの表は、Tactical の表に出てくる番号の行だけ
    assert report["skill_table"]["row_count"] == 3
    assert report["skill_table"]["linked_rows"] == SKILL_ROWS[:2]
    assert report["l10n"]["source"] == "保存済みの l10n_Japanese.txt"
    assert report["l10n"]["TacticalSkillSet/Code/Name/"] == {"900001": "戦術A", "900002": "戦術A"}
    assert report["l10n"]["Skill/Group/Name/(表に出てくる番号だけ)"] == {"700001": "スキルA"}
    assert report["own_games"]["games_with_stats"] == 4
    # APIキーは、要約にも保存したファイルにも出さない
    assert TEST_API_KEY not in json.dumps(report, ensure_ascii=False)
    for name in recorder.saved_files:
        assert TEST_API_KEY not in (tmp_path / name).read_text(encoding="utf-8")


def testRunSpikeDownloadsL10nWhenNotSaved(tmp_path):
    responses = [
        jsonResponse({"code": 200, "data": {"TacticalSkillSet": "h3"}}),
        tableResponse(SET_ROWS),
        jsonResponse({"code": 200, "data": {"l10Path": DOWNLOAD_URL}}),
    ]
    client, recorder = makeRecordedClient(tmp_path, responses)
    downloads = FakeDownloadServer({DOWNLOAD_URL: L10N_TEXT.encode("utf-8")})

    report = spike_tactical.runSpike(
        client, recorder, tmp_path, tmp_path / "none.db", lambda: downloads
    )

    assert report["skill_table"] == "表の一覧に Skill がありません"
    assert report["l10n"]["source"] == "ダウンロードした"
    assert (tmp_path / spike_tactical.L10N_FILE_NAME).read_text(encoding="utf-8") == L10N_TEXT
    # ダウンロードには APIキーを付けない
    assert downloads.calls[0][0] == DOWNLOAD_URL
    assert "headers" not in downloads.calls[0][1]
    assert report["own_games"] == "DB がありません"


def testRunSpikeStopsWhenHashFailsAndContinuesWhenATableFails(tmp_path):
    client, recorder = makeRecordedClient(tmp_path, [jsonResponse({"code": 500}, status_code=500)])
    report = spike_tactical.runSpike(client, recorder, tmp_path, tmp_path / "none.db")
    assert report["hash"]["error"].startswith("ApiError")
    assert len(recorder.inner.calls) == 1

    (tmp_path / spike_tactical.L10N_FILE_NAME).write_text(L10N_TEXT, encoding="utf-8")
    responses = [
        jsonResponse(HASH_BODY),
        jsonResponse({"code": 404, "message": "Not Found"}),
        tableResponse(GROUP_ROWS),
        tableResponse(SKILL_ROWS),
    ]
    client, recorder = makeRecordedClient(tmp_path, responses)
    report = spike_tactical.runSpike(client, recorder, tmp_path, tmp_path / "none.db")
    assert "error" in report["tactical_tables"]["TacticalSkillSet"]
    assert report["tactical_tables"]["TacticalSkillSetGroup"]["row_count"] == 2
    assert report["skill_table"]["row_count"] == 3
