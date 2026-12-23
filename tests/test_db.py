import sqlite3
from dataclasses import replace

import pytest

from er_encounter_search.api import own_stats
from er_encounter_search.api.models import UserGameRow
from er_encounter_search.api.own_stats import OWN_STATS_KEYS_VERSION
from er_encounter_search.store import db, game_repo, meta_repo, name_repo, participant_repo


def makeRow(game_id: int, start_dtm: str) -> UserGameRow:
    return UserGameRow(
        game_id=game_id,
        nickname="Me",
        matching_mode=3,
        matching_team_mode=3,
        season_id=31,
        start_dtm=start_dtm,
        character_num=1,
        game_rank=2,
        team_number=4,
        pre_made=1,
        victory=0,
        give_up=0,
    )


def testOpenDbCreatesSchemaWithWalAndForeignKeys(tmp_path):
    conn = db.openDb(tmp_path / "a" / "test.db")
    try:
        assert meta_repo.getMeta(conn, "schema_version") == str(db.SCHEMA_VERSION)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert game_repo.countMyGames(conn) == 0
    finally:
        conn.close()


def testReopenKeepsData(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        game_repo.insertMyGames(
            conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "2026-12-13T00:00:00+09:00"
        )
    conn.close()
    conn = db.openDb(path)
    try:
        assert game_repo.countMyGames(conn) == 1
    finally:
        conn.close()


def testNewerSchemaIsRejected(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    meta_repo.setMeta(conn, "schema_version", str(db.SCHEMA_VERSION + 1))
    conn.close()
    with pytest.raises(db.SchemaVersionError):
        db.openDb(path)


def testTransactionRollsBackOnError():
    conn = db.openDb(":memory:")
    with pytest.raises(RuntimeError):
        with db.transaction(conn):
            game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
            raise RuntimeError("中断")
    assert game_repo.countMyGames(conn) == 0


def testInsertMyGamesDoesNotOverwriteExistingRow():
    conn = db.openDb(":memory:")
    row = makeRow(1, "2026-12-10T21:00:00+09:00")
    with db.transaction(conn):
        assert game_repo.insertMyGames(conn, [row], "first") == [1]
    conn.execute("UPDATE my_games SET detail_status = 'complete' WHERE game_id = 1")
    with db.transaction(conn):
        assert game_repo.insertMyGames(conn, [row], "second") == []
    stored = conn.execute("SELECT detail_status, fetched_at FROM my_games").fetchone()
    assert (stored["detail_status"], stored["fetched_at"]) == ("complete", "first")


def testDetailStatusCheckConstraint():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE my_games SET detail_status = 'bogus'")


def testOrderingByUnixepochHandlesDifferentOffsets():
    conn = db.openDb(":memory:")
    rows = [
        makeRow(1, "2026-12-10T21:00:00+09:00"),  # 12:00 UTC
        makeRow(2, "2026-12-10T11:30:00+00:00"),  # 11:30 UTC(文字列としては後ろに来るが、時刻は先)
        makeRow(3, "2026-12-10T07:45:00-05:00"),  # 12:45 UTC
    ]
    with db.transaction(conn):
        game_repo.insertMyGames(conn, rows, "x")
    ordered = [
        r["game_id"]
        for r in conn.execute("SELECT game_id FROM my_games ORDER BY unixepoch(start_dtm)")
    ]
    assert ordered == [2, 1, 3]


def makeEncounter(
    game_id: int, nickname: str, relation: str = "enemy"
) -> participant_repo.EncounterRow:
    return participant_repo.EncounterRow(
        game_id=game_id,
        nickname=nickname,
        nickname_norm=nickname.casefold(),
        relation=relation,
        team_number=1,
        character_num=1,
        game_rank=1,
        pre_made=1,
        give_up=0,
        ml_bot=False,
        is_ml_bot=None,
        bot_level=None,
    )


def downgradeTo(conn, version: int) -> None:
    """古いバージョンの DB を模す。後のバージョンで足した表を消し、消した表を戻す。

    character_names はバージョン3で足し、バージョン5で game_names に移して消した。
    """
    conn.execute("DROP TABLE game_names")
    if version >= 3:
        conn.execute(
            "CREATE TABLE character_names (character_num INTEGER PRIMARY KEY, name TEXT NOT NULL)"
        )
    if version < 4:
        conn.execute("DROP TABLE my_game_stats")
    if version < 2:
        conn.execute("DROP TABLE encounters")
    meta_repo.setMeta(conn, "schema_version", str(version))


def tableNames(conn) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row["name"] for row in rows}


def testMigrationFromVersion1AddsEncounters(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    downgradeTo(conn, 1)
    conn.close()

    conn = db.openDb(path)
    try:
        assert meta_repo.getMeta(conn, "schema_version") == str(db.SCHEMA_VERSION)
        assert game_repo.countMyGames(conn) == 1  # 既存のデータは残る
        assert participant_repo.countEncounters(conn) == 0
        assert name_repo.countCharacterNames(conn) == 0
        assert "character_names" not in tableNames(conn)
    finally:
        conn.close()


def testMigrationFromVersion2AddsCharacterNames(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
        participant_repo.replaceEncounters(conn, 1, [makeEncounter(1, "Other")])
    downgradeTo(conn, 2)
    conn.close()

    conn = db.openDb(path)
    try:
        assert meta_repo.getMeta(conn, "schema_version") == str(db.SCHEMA_VERSION)
        assert participant_repo.countEncounters(conn) == 1  # 既存のデータは残る
        assert name_repo.countCharacterNames(conn) == 0
    finally:
        conn.close()


def testMigrationFromVersion3AddsMyGameStats(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
        participant_repo.replaceEncounters(conn, 1, [makeEncounter(1, "Other")])
        meta_repo.setMeta(conn, "my_games_backfill_done", "1")
    downgradeTo(conn, 3)
    conn.close()

    conn = db.openDb(path)
    try:
        assert meta_repo.getMeta(conn, "schema_version") == str(db.SCHEMA_VERSION)
        assert game_repo.countMyGames(conn) == 1  # 既存のデータは残る
        assert participant_repo.countEncounters(conn) == 1
        assert game_repo.countMyGameStats(conn) == 0
        # 成績を埋めるための読み直しは、まだ終わっていない
        assert meta_repo.getMeta(conn, meta_repo.META_LIST_READ_VERSION) is None
    finally:
        conn.close()


def testMigrationFromVersion4MovesCharacterNamesToGameNames(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    game = replace(makeRow(1, "2026-12-10T21:00:00+09:00"), own_stats={"playerKill": 3})
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [game], "x")
        game_repo.saveMyGameStats(conn, [game], "x")
        meta_repo.setMeta(conn, meta_repo.META_L10N_PATH, "https://a.invalid/1.txt")
    downgradeTo(conn, 4)
    conn.executemany(
        "INSERT INTO character_names(character_num, name) VALUES (?, ?)",
        [(1, "キャラA"), (2, "キャラB")],
    )
    conn.close()

    conn = db.openDb(path)
    try:
        assert meta_repo.getMeta(conn, "schema_version") == "5"
        assert name_repo.loadCharacterNames(conn) == {1: "キャラA", 2: "キャラB"}
        assert name_repo.countGameNames(conn, name_repo.KIND_ITEM) == 0
        assert "character_names" not in tableNames(conn)
        assert game_repo.loadMyGameStats(conn, 1) == {"playerKill": 3}  # 既存のデータは残る
        # 取り出す名前の種類の版は、まだ記録されていない(次の同期で、名前を取り直す)
        assert meta_repo.getMeta(conn, meta_repo.META_L10N_NAMES_VERSION) is None
    finally:
        conn.close()


def testReplaceGameNamesReplacesAllKindsAndRecordsUrl():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {
                name_repo.KIND_CHARACTER: {1: "キャラA", 2: "キャラB"},
                name_repo.KIND_ITEM: {101: "道具A"},
            },
            "https://a.invalid/1.txt",
        )
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {
                name_repo.KIND_CHARACTER: {2: "キャラB", 3: "キャラC"},
                name_repo.KIND_TRAIT: {7: "特性A"},
            },
            "https://a.invalid/2.txt",
        )
    assert name_repo.loadCharacterNames(conn) == {2: "キャラB", 3: "キャラC"}
    assert name_repo.countCharacterNames(conn) == 2
    # 渡さなかった種類の名前は消える
    assert name_repo.loadGameNames(conn, name_repo.KIND_ITEM) == {}
    assert name_repo.loadGameNames(conn, name_repo.KIND_TRAIT) == {7: "特性A"}
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == "https://a.invalid/2.txt"


def testSameCodeCanHaveNamesOfDifferentKinds():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn, {name_repo.KIND_CHARACTER: {6: "キャラA"}, name_repo.KIND_ITEM: {6: "道具A"}}, "u"
        )
    assert name_repo.loadCharacterNames(conn) == {6: "キャラA"}
    assert name_repo.loadGameNames(conn, name_repo.KIND_ITEM) == {6: "道具A"}


def testDeletingMyGameCascadesToEncounters():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
        participant_repo.replaceEncounters(conn, 1, [makeEncounter(1, "A"), makeEncounter(1, "B")])
    assert participant_repo.countEncounters(conn) == 2
    conn.execute("DELETE FROM my_games WHERE game_id = 1")
    assert participant_repo.countEncounters(conn) == 0


def testEncounterRequiresExistingGameAndValidRelation():
    conn = db.openDb(":memory:")
    with pytest.raises(sqlite3.IntegrityError):
        participant_repo.replaceEncounters(conn, 99, [makeEncounter(99, "A")])
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    with pytest.raises(sqlite3.IntegrityError):
        participant_repo.replaceEncounters(conn, 1, [makeEncounter(1, "A", relation="friend")])


def testReplaceEncountersReplacesRowsOfThatGameOnly():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(
            conn,
            [makeRow(1, "2026-12-10T21:00:00+09:00"), makeRow(2, "2026-12-10T22:00:00+09:00")],
            "x",
        )
        participant_repo.replaceEncounters(conn, 1, [makeEncounter(1, "A"), makeEncounter(1, "B")])
        participant_repo.replaceEncounters(conn, 2, [makeEncounter(2, "A")])
        participant_repo.replaceEncounters(conn, 1, [makeEncounter(1, "C")])
    rows = conn.execute("SELECT game_id, nickname, ml_bot FROM encounters ORDER BY game_id")
    assert [(row["game_id"], row["nickname"], row["ml_bot"]) for row in rows] == [
        (1, "C", 0),
        (2, "A", 0),
    ]


def testMarkDetailFailedCountsAttempts():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    game_repo.markDetailFailed(conn, 1)
    game_repo.markDetailFailed(conn, 1)
    row = conn.execute("SELECT detail_status, detail_attempts FROM my_games").fetchone()
    assert (row["detail_status"], row["detail_attempts"]) == ("failed", 2)


def testFindExistingGameIds():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    assert game_repo.findExistingGameIds(conn, [1, 2, 2]) == {1}
    assert game_repo.findExistingGameIds(conn, []) == set()


def testSaveMyGameStatsSkipsMissingAndKeepsSaved():
    conn = db.openDb(":memory:")
    with_stats = replace(makeRow(1, "2026-12-10T21:00:00+09:00"), own_stats={"playerKill": 3})
    without = makeRow(2, "2026-12-10T22:00:00+09:00")
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [with_stats, without], "x")
        assert game_repo.saveMyGameStats(conn, [with_stats, without], "T1") == 1
    assert game_repo.loadMyGameStats(conn, 1) == {"playerKill": 3}
    assert game_repo.loadMyGameStats(conn, 2) is None
    assert game_repo.findGameIdsWithCurrentStats(conn, [1, 2, 3]) == {1}

    # 今の版で保存済みの成績は上書きしない
    changed = replace(with_stats, own_stats={"playerKill": 9})
    with db.transaction(conn):
        assert game_repo.saveMyGameStats(conn, [changed], "T2") == 0
    assert game_repo.loadMyGameStats(conn, 1) == {"playerKill": 3}
    row = conn.execute("SELECT keys_version, fetched_at FROM my_game_stats").fetchone()
    assert (row["keys_version"], row["fetched_at"]) == (OWN_STATS_KEYS_VERSION, "T1")


def testMyGameStatsRequireGameAndAreDeletedWithIt():
    conn = db.openDb(":memory:")
    orphan = replace(makeRow(1, "2026-12-10T21:00:00+09:00"), own_stats={})
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction(conn):
            game_repo.saveMyGameStats(conn, [orphan], "x")
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [orphan], "x")
        game_repo.saveMyGameStats(conn, [orphan], "x")
    assert game_repo.countMyGameStats(conn) == 1
    conn.execute("DELETE FROM my_games WHERE game_id = 1")
    assert game_repo.countMyGameStats(conn) == 0


def testSaveMyGameStatsMergesIntoOlderVersion(monkeypatch):
    conn = db.openDb(":memory:")
    old = replace(
        makeRow(1, "2026-12-10T21:00:00+09:00"),
        own_stats={"playerKill": 3, "equipment": {"0": 101, "1": 202}},
    )
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [old], "x")
        game_repo.saveMyGameStats(conn, [old], "T1")

    monkeypatch.setattr(own_stats, "OWN_STATS_KEYS_VERSION", OWN_STATS_KEYS_VERSION + 1)
    assert game_repo.findGameIdsWithCurrentStats(conn, [1]) == set()
    new = replace(old, own_stats={"playerDeaths": 1, "equipment": {"0": 303}})
    with db.transaction(conn):
        assert game_repo.saveMyGameStats(conn, [new], "T2") == 1
    # 今の応答にないキーは残し、あるキーは新しい値にする(辞書の中身は混ぜない)
    assert game_repo.loadMyGameStats(conn, 1) == {
        "playerKill": 3,
        "playerDeaths": 1,
        "equipment": {"0": 303},
    }
    row = conn.execute("SELECT keys_version, fetched_at FROM my_game_stats").fetchone()
    assert (row["keys_version"], row["fetched_at"]) == (OWN_STATS_KEYS_VERSION + 1, "T2")
    assert game_repo.findGameIdsWithCurrentStats(conn, [1]) == {1}


def testUnknownFieldsAreMergedAndForgottenOnceKnown(monkeypatch):
    conn = db.openDb(":memory:")
    assert meta_repo.loadUnknownFields(conn) == {}
    meta_repo.recordUnknownFields(conn, {})
    assert meta_repo.getMeta(conn, meta_repo.META_UNKNOWN_FIELDS) is None  # 何もなければ書かない

    meta_repo.recordUnknownFields(conn, {"fooCount": "null", "barList": "list"})
    meta_repo.recordUnknownFields(conn, {"fooCount": "int", "barList": "dict"})
    # null だったものだけ、後から分かった型にする
    assert meta_repo.loadUnknownFields(conn) == {"fooCount": "int", "barList": "list"}

    # アプリの更新で許可リストに入ったキーは、もう出さない
    monkeypatch.setattr(own_stats, "OWN_STATS_KEYS", own_stats.OWN_STATS_KEYS | {"fooCount"})
    assert meta_repo.loadUnknownFields(conn) == {"barList": "list"}
