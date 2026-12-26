import sqlite3
from dataclasses import replace

import pytest

from er_encounter_search.api import own_stats
from er_encounter_search.api.models import UserGameRow
from er_encounter_search.api.own_stats import OWN_STATS_KEYS_VERSION
from er_encounter_search.store import (
    account_repo,
    db,
    game_repo,
    meta_repo,
    name_repo,
    participant_repo,
)
from game_data import ACCOUNT_ID, loadOthers, saveOthers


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
        assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == 0
    finally:
        conn.close()


def testReopenKeepsData(tmp_path):
    path = tmp_path / "test.db"
    conn = db.openDb(path)
    with db.transaction(conn):
        game_repo.insertMyGames(
            conn,
            [makeRow(1, "2026-12-10T21:00:00+09:00")],
            "2026-12-13T00:00:00+09:00",
            account_id=ACCOUNT_ID,
        )
    conn.close()
    conn = db.openDb(path)
    try:
        assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == 1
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
            game_repo.insertMyGames(
                conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x", account_id=ACCOUNT_ID
            )
            raise RuntimeError("中断")
    assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == 0


def testInsertMyGamesDoesNotOverwriteExistingRow():
    conn = db.openDb(":memory:")
    row = makeRow(1, "2026-12-10T21:00:00+09:00")
    with db.transaction(conn):
        assert game_repo.insertMyGames(conn, [row], "first", account_id=ACCOUNT_ID) == [1]
    conn.execute("UPDATE games SET detail_status = 'complete' WHERE game_id = 1")
    with db.transaction(conn):
        assert game_repo.insertMyGames(conn, [row], "second", account_id=ACCOUNT_ID) == []
    stored = conn.execute("SELECT detail_status, fetched_at FROM games").fetchone()
    assert (stored["detail_status"], stored["fetched_at"]) == ("complete", "first")


def testDetailStatusCheckConstraint():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(
            conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x", account_id=ACCOUNT_ID
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE games SET detail_status = 'bogus'")


def testOrderingByUnixepochHandlesDifferentOffsets():
    conn = db.openDb(":memory:")
    rows = [
        makeRow(1, "2026-12-10T21:00:00+09:00"),  # 12:00 UTC
        makeRow(2, "2026-12-10T11:30:00+00:00"),  # 11:30 UTC(文字列としては後ろに来るが、時刻は先)
        makeRow(3, "2026-12-10T07:45:00-05:00"),  # 12:45 UTC
    ]
    with db.transaction(conn):
        game_repo.insertMyGames(conn, rows, "x", account_id=ACCOUNT_ID)
    ordered = [
        r["game_id"]
        for r in conn.execute("SELECT game_id FROM games ORDER BY unixepoch(start_dtm)")
    ]
    assert ordered == [2, 1, 3]


def makeParticipant(nickname: str) -> participant_repo.ParticipantRow:
    return participant_repo.ParticipantRow(
        nickname=nickname,
        nickname_norm=nickname.casefold(),
        team_number=1,
        character_num=1,
        game_rank=1,
        pre_made=1,
        give_up=0,
        ml_bot=False,
        is_ml_bot=None,
        bot_level=None,
    )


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


def testDeletingGameCascadesToEverythingInIt():
    conn = db.openDb(":memory:")
    game = replace(makeRow(1, "2026-12-10T21:00:00+09:00"), own_stats={"playerKill": 3})
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [game], "x", account_id=ACCOUNT_ID)
        game_repo.saveMyGameStats(conn, [game], "x", account_id=ACCOUNT_ID)
        saveOthers(conn, 1, [makeParticipant("A"), makeParticipant("B")])
    assert participant_repo.countEncounters(conn) == 2
    conn.execute("DELETE FROM games WHERE game_id = 1")
    for table in ("account_games", "account_game_stats", "participants", "participant_names"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    # 試合を消しても、アカウントは残る
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1


def testParticipantsRequireExistingGame():
    conn = db.openDb(":memory:")
    with pytest.raises(sqlite3.IntegrityError):
        participant_repo.replaceParticipants(conn, 99, [makeParticipant("A")])


def testReplaceParticipantsReplacesRowsOfThatGameOnly():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(
            conn,
            [makeRow(1, "2026-12-10T21:00:00+09:00"), makeRow(2, "2026-12-10T22:00:00+09:00")],
            "x",
            account_id=ACCOUNT_ID,
        )
        saveOthers(conn, 1, [makeParticipant("A"), makeParticipant("B")])
        saveOthers(conn, 2, [makeParticipant("A")])
        saveOthers(conn, 1, [makeParticipant("C")])
    names = [[(row["nickname"], row["ml_bot"]) for row in loadOthers(conn, g)] for g in (1, 2)]
    assert names == [[("C", 0)], [("A", 0)]]


def testNewDbHasOneAccountWithoutName(tmp_path):
    conn = db.openDb(tmp_path / "test.db")
    try:
        account = account_repo.loadAccount(conn, ACCOUNT_ID)
        assert account == account_repo.Account(1, None, None, None, None)
        # 新しい DB には、控えは要らない
        assert db.findBackup(conn) is None
    finally:
        conn.close()


def testMarkDetailFailedCountsAttempts():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(
            conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x", account_id=ACCOUNT_ID
        )
    game_repo.markDetailFailed(conn, 1)
    game_repo.markDetailFailed(conn, 1)
    row = conn.execute("SELECT detail_status, detail_attempts FROM games").fetchone()
    assert (row["detail_status"], row["detail_attempts"]) == ("failed", 2)


def testFindExistingGameIds():
    conn = db.openDb(":memory:")
    with db.transaction(conn):
        game_repo.insertMyGames(
            conn, [makeRow(1, "2026-12-10T21:00:00+09:00")], "x", account_id=ACCOUNT_ID
        )
    assert game_repo.findExistingGameIds(conn, [1, 2, 2], account_id=ACCOUNT_ID) == {1}
    assert game_repo.findExistingGameIds(conn, [], account_id=ACCOUNT_ID) == set()


def testSaveMyGameStatsSkipsMissingAndKeepsSaved():
    conn = db.openDb(":memory:")
    with_stats = replace(makeRow(1, "2026-12-10T21:00:00+09:00"), own_stats={"playerKill": 3})
    without = makeRow(2, "2026-12-10T22:00:00+09:00")
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [with_stats, without], "x", account_id=ACCOUNT_ID)
        assert (
            game_repo.saveMyGameStats(conn, [with_stats, without], "T1", account_id=ACCOUNT_ID) == 1
        )
    assert game_repo.loadMyGameStats(conn, 1, account_id=ACCOUNT_ID) == {"playerKill": 3}
    assert game_repo.loadMyGameStats(conn, 2, account_id=ACCOUNT_ID) is None
    assert game_repo.findGameIdsWithCurrentStats(conn, [1, 2, 3], account_id=ACCOUNT_ID) == {1}

    # 今の版で保存済みの成績は上書きしない
    changed = replace(with_stats, own_stats={"playerKill": 9})
    with db.transaction(conn):
        assert game_repo.saveMyGameStats(conn, [changed], "T2", account_id=ACCOUNT_ID) == 0
    assert game_repo.loadMyGameStats(conn, 1, account_id=ACCOUNT_ID) == {"playerKill": 3}
    row = conn.execute("SELECT keys_version, fetched_at FROM account_game_stats").fetchone()
    assert (row["keys_version"], row["fetched_at"]) == (OWN_STATS_KEYS_VERSION, "T1")


def testMyGameStatsRequireGameAndAreDeletedWithIt():
    conn = db.openDb(":memory:")
    orphan = replace(makeRow(1, "2026-12-10T21:00:00+09:00"), own_stats={})
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction(conn):
            game_repo.saveMyGameStats(conn, [orphan], "x", account_id=ACCOUNT_ID)
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [orphan], "x", account_id=ACCOUNT_ID)
        game_repo.saveMyGameStats(conn, [orphan], "x", account_id=ACCOUNT_ID)
    assert game_repo.countMyGameStats(conn) == 1
    conn.execute("DELETE FROM games WHERE game_id = 1")
    assert game_repo.countMyGameStats(conn) == 0


def testSaveMyGameStatsMergesIntoOlderVersion(monkeypatch):
    conn = db.openDb(":memory:")
    old = replace(
        makeRow(1, "2026-12-10T21:00:00+09:00"),
        own_stats={"playerKill": 3, "equipment": {"0": 101, "1": 202}},
    )
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [old], "x", account_id=ACCOUNT_ID)
        game_repo.saveMyGameStats(conn, [old], "T1", account_id=ACCOUNT_ID)

    monkeypatch.setattr(own_stats, "OWN_STATS_KEYS_VERSION", OWN_STATS_KEYS_VERSION + 1)
    assert game_repo.findGameIdsWithCurrentStats(conn, [1], account_id=ACCOUNT_ID) == set()
    new = replace(old, own_stats={"playerDeaths": 1, "equipment": {"0": 303}})
    with db.transaction(conn):
        assert game_repo.saveMyGameStats(conn, [new], "T2", account_id=ACCOUNT_ID) == 1
    # 今の応答にないキーは残し、あるキーは新しい値にする(辞書の中身は混ぜない)
    assert game_repo.loadMyGameStats(conn, 1, account_id=ACCOUNT_ID) == {
        "playerKill": 3,
        "playerDeaths": 1,
        "equipment": {"0": 303},
    }
    row = conn.execute("SELECT keys_version, fetched_at FROM account_game_stats").fetchone()
    assert (row["keys_version"], row["fetched_at"]) == (OWN_STATS_KEYS_VERSION + 1, "T2")
    assert game_repo.findGameIdsWithCurrentStats(conn, [1], account_id=ACCOUNT_ID) == {1}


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
