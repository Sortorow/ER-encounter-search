"""前の版の DB の形を新しくする処理のテスト(PLAN.md 13章)。"""

import sqlite3
import threading
from datetime import datetime

import pytest

from er_encounter_search.core.data_deletion import DeletionRange, deleteData, previewDeletion
from er_encounter_search.core.data_move import copyData, removeOldData
from er_encounter_search.core.match_history import listParticipants
from er_encounter_search.core.search_local import searchPlayers
from er_encounter_search.display import describeDeletionConfirmation
from er_encounter_search.store import (
    account_migration,
    account_repo,
    db,
    game_repo,
    meta_repo,
    name_repo,
    participant_repo,
    rank_repo,
)
from er_encounter_search.store.game_filter import GameFilter
from er_encounter_search.store.sync_lock import SyncLockedError, acquireSyncLock
from game_data import ACCOUNT_ID
from old_db import GAME_IDS, STATS, dumpDb, makeOldDb

NOW = datetime.fromisoformat("2026-12-20T12:00:00+09:00")


@pytest.fixture
def path(tmp_path):
    return tmp_path / "encounters.db"


def tableNames(conn) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row["name"] for row in rows}


@pytest.mark.parametrize("version", range(1, 6))
def testEveryOldVersionIsUpgraded(path, version):
    makeOldDb(path, version)
    before = dumpDb(path)
    conn = db.openDb(path)
    try:
        assert meta_repo.getMeta(conn, "schema_version") == str(db.SCHEMA_VERSION)
        assert tableNames(conn) == {
            "meta",
            "game_names",
            "accounts",
            "games",
            "account_games",
            "account_game_stats",
            "participants",
            "participant_names",
            "seasons",
            "rank_records",
        }
        games = game_repo.listMyGames(conn, GameFilter(account_id=ACCOUNT_ID))
        assert [game.game_id for game in games] == [4, 3, 2, 1]
        assert game_repo.countMyGameStats(conn) == (3 if version >= 4 else 0)
        assert participant_repo.countEncounters(conn) == (6 if version >= 2 else 0)
        assert name_repo.loadCharacterNames(conn) == ({10: "キャラA"} if version >= 3 else {})
        account = account_repo.loadAccount(conn, ACCOUNT_ID)
        assert account == account_repo.Account(
            account_id=1,
            nickname="MyPlayer",
            last_sync_at="2026-12-15T11:00:00+09:00",
            list_read_version="1.1" if version >= 4 else None,
            deleted_before="2026-10-01T00:00:00+09:00",
        )
        keys = {row["key"] for row in conn.execute("SELECT key FROM meta")}
        assert keys == {"schema_version", "detail_read_version"}
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # 控えは、形を新しくする前の中身のまま
        assert dumpDb(db.getBackupPath(path)) == before
    finally:
        conn.close()
    assert not list(path.parent.glob("*.making*"))


def testContentsLookTheSameAfterUpgrade(path):
    makeOldDb(path, 5, last_nickname="RenamedMe")
    conn = db.openDb(path)
    try:
        # 名前は最も新しい試合のもの。試合ごとの当時の名前も残る
        assert account_repo.loadAccount(conn, ACCOUNT_ID).nickname == "RenamedMe"
        assert game_repo.loadMyNicknames(conn, 1) == {"MyPlayer"}
        assert game_repo.loadMyGameStats(conn, 1, account_id=ACCOUNT_ID) == STATS

        first = {p.nickname: p for p in listParticipants(conn, 1, account_id=ACCOUNT_ID)}
        assert {name: p.relation for name, p in first.items()} == {
            "MyPlayer": "self",
            "Ａｌｌｙ１": "ally",
            "Enemy1": "enemy",
            "Shared": "enemy",
        }
        assert first["MyPlayer"].pre_made == 2
        second = {p.nickname: p for p in listParticipants(conn, 2, account_id=ACCOUNT_ID)}
        assert (second["NoTeam"].relation, second["NoTeam"].character_num) == ("enemy", None)
        assert second["Bot1"].is_bot
        # 参加者のない試合は、自分だけ
        assert [p.relation for p in listParticipants(conn, 3, account_id=ACCOUNT_ID)] == ["self"]

        shared = searchPlayers(conn, "shared", exclude_bots=True, account_id=None)[0]
        assert (shared.ally_count, shared.enemy_count) == (1, 1)
        assert shared.last_met == "2026-12-02T21:00:00+09:00"
        assert [
            p.nickname for p in searchPlayers(conn, "ally1", exclude_bots=True, account_id=None)
        ] == ["Ａｌｌｙ１"]
        # 自分は、検索に出ない
        assert searchPlayers(conn, "myplayer", exclude_bots=True, account_id=None) == []

        targets = game_repo.selectDetailTargets(conn, (2, 3), 3)
        assert [target.game_id for target in targets] == [3, 4]
        assert (
            game_repo.listMyGames(conn, GameFilter(account_id=ACCOUNT_ID))[0].detail_attempts == 2
        )
    finally:
        conn.close()


def testUpgradeFromVersion6KeepsEveryRow(path, monkeypatch):
    makeOldDb(path, 5)
    with monkeypatch.context() as patch:
        patch.setattr(db, "SCHEMA_VERSION", 6)
        db.openDb(path).close()
    before = dumpDb(path)
    db.openDb(path).close()
    after = dumpDb(path)
    # 足したのは2つの表だけ
    lost = [line for line in before if line not in after and "schema_version" not in line]
    assert lost == []
    added = [line for line in after if line not in before and "schema_version" not in line]
    assert [line.split("(")[0].strip() for line in added] == [
        "CREATE TABLE rank_records",
        "CREATE TABLE seasons",
    ]
    assert dumpDb(db.getBackupPath(path)) == before


def testUpgradeFromVersion7KeepsRankRecords(path, monkeypatch):
    makeOldDb(path, 5)
    with monkeypatch.context() as patch:
        patch.setattr(db, "SCHEMA_VERSION", 7)
        conn = db.openDb(path)
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO rank_records VALUES (1, '2026-12-01T12:00:00+09:00', 9, 3000, 5, NULL)"
            )
        conn.close()
    conn = db.openDb(path)
    try:
        assert rank_repo.listRankRecords(conn, account_id=1, since=None, until=None) == [
            rank_repo.RankRecord("2026-12-01T12:00:00+09:00", 9, 3000, 5, None, is_final=False)
        ]
    finally:
        conn.close()


@pytest.mark.parametrize("step", ["check", "drop"])
def testFailedUpgradeLeavesTheOldDb(path, monkeypatch, step):
    """写した中身が違うときも、前の表を消した後の失敗でも、元のまま残る。"""
    makeOldDb(path, 4)
    before = dumpDb(path)
    with monkeypatch.context() as patch:
        if step == "check":
            broken = tuple(
                f"{sql} LIMIT 2" if "INTO account_game_stats" in sql else sql
                for sql in account_migration._COPY
            )
            patch.setattr(account_migration, "_COPY", broken)
            message = "自分の成績の中身が前と違います"
        else:

            def failAfterDrop(conn):
                account_migration.migrateToAccounts(conn)
                assert "my_games" not in tableNames(conn)
                raise sqlite3.OperationalError("偽の失敗")

            patch.setitem(db._MIGRATIONS, 6, failAfterDrop)
            message = "偽の失敗"
        with pytest.raises(db.DbUpgradeError, match=message):
            db.openDb(path)
    assert dumpDb(path) == before
    # 直ったアプリなら、そのまま開ける
    conn = db.openDb(path)
    assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == len(GAME_IDS)
    conn.close()


def testNoUpgradeWithoutBackup(path, monkeypatch):
    makeOldDb(path, 5)
    before = dumpDb(path)
    with monkeypatch.context() as patch:

        def failToCopy(_source, _target):
            raise sqlite3.OperationalError("database or disk is full")

        patch.setattr(db, "copyDb", failToCopy)
        with pytest.raises(db.DbUpgradeError, match="控えを作れませんでした"):
            db.openDb(path)
        patch.undo()
        patch.setattr(db, "quickCheck", lambda _path: "broken")
        with pytest.raises(db.DbUpgradeError, match="控えが壊れていました"):
            db.openDb(path)
    assert dumpDb(path) == before
    assert not list(path.parent.glob("*.backup*"))


def testUpgradeWaitsForTheLock(path, monkeypatch):
    makeOldDb(path, 5)
    before = dumpDb(path)
    monkeypatch.setattr(db, "UPGRADE_LOCK_WAIT_SEC", 0.3)
    with acquireSyncLock(path):
        with pytest.raises(SyncLockedError):
            db.openDb(path)
        assert dumpDb(path) == before
        # ロックを取ってある同期からは、そのまま新しくできる
        db.openDb(path, lock_held=True).close()
        # 新しい形になっていれば、同期中でも開ける
        db.openDb(path).close()


def testTwoWindowsCanOpenTheOldDbAtTheSameTime(path):
    for _ in range(5):
        for file in path.parent.glob("encounters.db*"):
            file.unlink()
        makeOldDb(path, 5)
        barrier = threading.Barrier(2)
        results: list[object] = []

        def openIt(barrier=barrier, results=results):
            barrier.wait()
            try:
                conn = db.openDb(path)
                results.append(game_repo.countMyGames(conn, account_id=ACCOUNT_ID))
                conn.close()
            except Exception as error:
                results.append(error)

        threads = [threading.Thread(target=openIt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert results == [len(GAME_IDS)] * 2


def testBackupCanBeOpenedAgain(path):
    """控えを元の名前に戻せば、前の版の DB として使える(もう一度、形を新しくできる)。"""
    makeOldDb(path, 5)
    db.openDb(path).close()
    path.unlink()
    db.getBackupPath(path).rename(path)
    conn = db.openDb(path)
    assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == len(GAME_IDS)
    conn.close()


def testBackupMovesWithTheData(tmp_path):
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()
    makeOldDb(old_dir / "encounters.db", 5)
    db.openDb(old_dir / "encounters.db").close()
    copyData(old_dir, new_dir)
    assert removeOldData(old_dir, new_dir) == ()
    assert (new_dir / "encounters.db.backup").exists()
    # 消したはずの名前が、元のフォルダに残らない
    assert list(old_dir.iterdir()) == []


def testDeletingDataRemovesTheBackup(path):
    makeOldDb(path, 5)
    conn = db.openDb(path)
    try:
        backup_path = db.getBackupPath(path)
        nothing = deleteData(conn, DeletionRange(365), NOW)
        # 消す試合がなければ、控えも残す
        assert nothing.game_count == 0 and backup_path.exists()

        summary = previewDeletion(conn, DeletionRange(None), NOW)
        assert "encounters.db.backup" in describeDeletionConfirmation(summary)
        deleteData(conn, DeletionRange(None), NOW)
        assert not backup_path.exists()
        after = previewDeletion(conn, DeletionRange(None), NOW)
        assert "encounters.db.backup" not in describeDeletionConfirmation(after)
    finally:
        conn.close()
    # 消したはずの名前が、どのファイルにも残っていない
    for file in path.parent.iterdir():
        assert b"Enemy1" not in file.read_bytes(), file.name
