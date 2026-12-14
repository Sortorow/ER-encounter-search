import sqlite3

import pytest

from er_encounter_search.api.models import UserGameRow
from er_encounter_search.store import db, repo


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
        assert repo.getMeta(conn, "schema_version") == str(db.SCHEMA_VERSION)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert repo.countMyGames(conn) == 0
    finally:
        conn.close()


def testReopenKeepsData(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        repo.insertMyGames(
            conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "2026-12-13T00:00:00+09:00"
        )
    conn.close()
    conn = db.openDb(path)
    try:
        assert repo.countMyGames(conn) == 1
    finally:
        conn.close()


def testNewerSchemaIsRejected(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    repo.setMeta(conn, "schema_version", str(db.SCHEMA_VERSION + 1))
    conn.close()
    with pytest.raises(db.SchemaVersionError):
        db.openDb(path)


def testTransactionRollsBackOnError():
    conn = db.openDb(":memory:")
    with pytest.raises(RuntimeError):
        with db.transaction(conn):
            repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
            raise RuntimeError("中断")
    assert repo.countMyGames(conn) == 0


def testInsertMyGamesDoesNotOverwriteExistingRow():
    conn = db.openDb(":memory:")
    row = makeRow(1, "2026-12-10T21:00:00+09:00")
    with db.transaction(conn):
        assert repo.insertMyGames(conn, [row], "first") == [1]
    conn.execute("UPDATE my_games SET detail_status = 'complete' WHERE game_id = 1")
    with db.transaction(conn):
        assert repo.insertMyGames(conn, [row], "second") == []
    stored = conn.execute("SELECT detail_status, fetched_at FROM my_games").fetchone()
    assert (stored["detail_status"], stored["fetched_at"]) == ("complete", "first")


def testDetailStatusCheckConstraint():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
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
        repo.insertMyGames(conn, rows, "x")
    ordered = [
        r["game_id"]
        for r in conn.execute("SELECT game_id FROM my_games ORDER BY unixepoch(start_dtm)")
    ]
    assert ordered == [2, 1, 3]


def makeEncounter(game_id: int, nickname: str, relation: str = "enemy") -> repo.EncounterRow:
    return repo.EncounterRow(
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


def testMigrationFromVersion1AddsEncounters(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    # バージョン1の DB を模す(encounters と character_names がない状態)
    conn.execute("DROP TABLE encounters")
    conn.execute("DROP TABLE character_names")
    repo.setMeta(conn, "schema_version", "1")
    conn.close()

    conn = db.openDb(path)
    try:
        assert repo.getMeta(conn, "schema_version") == str(db.SCHEMA_VERSION)
        assert repo.countMyGames(conn) == 1  # 既存のデータは残る
        assert repo.countEncounters(conn) == 0
        assert repo.countCharacterNames(conn) == 0
    finally:
        conn.close()


def testMigrationFromVersion2AddsCharacterNames(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
        repo.replaceEncounters(conn, 1, [makeEncounter(1, "Other")])
    # バージョン2の DB を模す(character_names がない状態)
    conn.execute("DROP TABLE character_names")
    repo.setMeta(conn, "schema_version", "2")
    conn.close()

    conn = db.openDb(path)
    try:
        assert repo.getMeta(conn, "schema_version") == "3"
        assert repo.countEncounters(conn) == 1  # 既存のデータは残る
        assert repo.countCharacterNames(conn) == 0
    finally:
        conn.close()


def testReplaceCharacterNamesReplacesAllAndRecordsUrl():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        repo.replaceCharacterNames(conn, {1: "ジャッキー", 2: "アヤ"}, "https://a.invalid/1.txt")
    with db.transaction(conn):
        repo.replaceCharacterNames(conn, {2: "アヤ", 3: "フィオラ"}, "https://a.invalid/2.txt")
    assert repo.loadCharacterNames(conn) == {2: "アヤ", 3: "フィオラ"}
    assert repo.countCharacterNames(conn) == 2
    assert repo.getMeta(conn, repo.META_L10N_PATH) == "https://a.invalid/2.txt"


def testDeletingMyGameCascadesToEncounters():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
        repo.replaceEncounters(conn, 1, [makeEncounter(1, "A"), makeEncounter(1, "B")])
    assert repo.countEncounters(conn) == 2
    conn.execute("DELETE FROM my_games WHERE game_id = 1")
    assert repo.countEncounters(conn) == 0


def testEncounterRequiresExistingGameAndValidRelation():
    conn = db.openDb(":memory:")
    with pytest.raises(sqlite3.IntegrityError):
        repo.replaceEncounters(conn, 99, [makeEncounter(99, "A")])
    with db.transaction(conn):
        repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    with pytest.raises(sqlite3.IntegrityError):
        repo.replaceEncounters(conn, 1, [makeEncounter(1, "A", relation="friend")])


def testReplaceEncountersReplacesRowsOfThatGameOnly():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        repo.insertMyGames(
            conn,
            [makeRow(1, "2026-12-10T21:00:00+09:00"), makeRow(2, "2026-12-10T22:00:00+09:00")],
            "x",
        )
        repo.replaceEncounters(conn, 1, [makeEncounter(1, "A"), makeEncounter(1, "B")])
        repo.replaceEncounters(conn, 2, [makeEncounter(2, "A")])
        repo.replaceEncounters(conn, 1, [makeEncounter(1, "C")])
    rows = conn.execute("SELECT game_id, nickname, ml_bot FROM encounters ORDER BY game_id")
    assert [(row["game_id"], row["nickname"], row["ml_bot"]) for row in rows] == [
        (1, "C", 0),
        (2, "A", 0),
    ]


def testMarkDetailFailedCountsAttempts():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    repo.markDetailFailed(conn, 1)
    repo.markDetailFailed(conn, 1)
    row = conn.execute("SELECT detail_status, detail_attempts FROM my_games").fetchone()
    assert (row["detail_status"], row["detail_attempts"]) == ("failed", 2)


def testFindExistingGameIds():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        repo.insertMyGames(conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x")
    assert repo.findExistingGameIds(conn, [1, 2, 2]) == {1}
    assert repo.findExistingGameIds(conn, []) == set()
