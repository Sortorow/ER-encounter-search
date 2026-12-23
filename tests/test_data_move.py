"""保存先を変えるときの、データの移し方(core/data_move.py)のテスト。

一時フォルダだけを使う。データはすべて偽の値。実際の API は呼ばない。
"""

import json
import sqlite3

import pytest

from er_encounter_search.config import AppConfig, loadConfig, saveConfig
from er_encounter_search.core import data_move
from er_encounter_search.core.data_move import (
    DataDirChange,
    DataMoveError,
    copyData,
    dataFilePaths,
    describeChange,
    describeMoveConfirmation,
    describeUseExistingConfirmation,
    hasData,
    isUnderOneDrive,
    removeData,
)
from er_encounter_search.store import db
from er_encounter_search.store.sync_lock import acquireSyncLock
from game_data import addGame

FAKE_CONFIG = AppConfig(my_nickname="偽の名前", rate_per_sec=0.5, target_modes=[3])


def makeOldData(folder, *, games=3):
    """偽の設定と、試合が games 件ある DB を作る。DB は開いたまま返す(WAL に残る分を作るため)。"""
    saveConfig(FAKE_CONFIG, folder / "config.json")
    conn = db.openDb(folder / "encounters.db")
    for game_id in range(1, games + 1):
        addGame(conn, game_id)
    return conn


def countGames(db_path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM my_games").fetchone()[0]
    finally:
        conn.close()


def testCopyDataCopiesConfigAndDbIncludingUncheckpointedRows(tmp_path):
    old_dir, new_dir = tmp_path / "old", tmp_path / "new" / "deep"
    old_dir.mkdir()
    conn = makeOldData(old_dir)
    try:
        # 接続を開いたままなので、書いた行は WAL に残っている(本体の DB にはまだない)
        assert (old_dir / "encounters.db-wal").exists()
        copyData(old_dir, new_dir)
    finally:
        conn.close()

    assert loadConfig(new_dir / "config.json") == FAKE_CONFIG
    assert countGames(new_dir / "encounters.db") == 3
    # 写している途中の名前のファイルは残らない
    assert not (new_dir / "encounters.db.copying").exists()
    # 元のフォルダは変えない
    assert countGames(old_dir / "encounters.db") == 3
    assert (old_dir / "config.json").exists()


def testCopyDataCreatesDefaultsWhenOldFolderIsEmpty(tmp_path):
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()
    copyData(old_dir, new_dir)

    assert loadConfig(new_dir / "config.json") == AppConfig()
    conn = db.openDb(new_dir / "encounters.db")
    try:
        assert conn.execute("SELECT COUNT(*) FROM my_games").fetchone()[0] == 0
    finally:
        conn.close()


def testCopyDataRemovesWhatItMadeWhenItFails(tmp_path, monkeypatch):
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()
    makeOldData(old_dir).close()

    def failCopy(source, target):
        raise OSError("偽の書き込みの失敗")

    monkeypatch.setattr(data_move.shutil, "copy2", failCopy)
    with pytest.raises(DataMoveError, match="写せませんでした"):
        copyData(old_dir, new_dir)
    # DB は写し終えていたが、消して元のまま
    assert list(new_dir.iterdir()) == []
    assert countGames(old_dir / "encounters.db") == 3


def testCopyDataStopsWhenFolderIsNotWritable(tmp_path, monkeypatch):
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()

    def failWrite(self, data):
        raise PermissionError(13, "アクセスが拒否されました")

    monkeypatch.setattr(data_move.Path, "write_bytes", failWrite)
    with pytest.raises(DataMoveError, match="書き込めません"):
        copyData(old_dir, new_dir)
    assert not (new_dir / "encounters.db").exists()


def testCopyDataRejectsSameFolder(tmp_path):
    with pytest.raises(DataMoveError, match="同じフォルダ"):
        copyData(tmp_path, tmp_path / "." / "")


def testHasData(tmp_path):
    assert not hasData(tmp_path)
    (tmp_path / "encounters.db").write_bytes(b"")
    assert hasData(tmp_path)
    (tmp_path / "encounters.db").unlink()
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    assert hasData(tmp_path)


def testRemoveDataRemovesOnlyThisToolsFiles(tmp_path):
    folder = tmp_path / "exe_folder"
    folder.mkdir()
    makeOldData(folder).close()
    acquireSyncLock(folder / "encounters.db").release()
    (folder / "ER-encounter-search.exe").write_bytes(b"fake")
    (folder / "memo.txt").write_text("偽のメモ", encoding="utf-8")

    assert removeData(folder) == ()
    assert sorted(path.name for path in folder.iterdir()) == ["ER-encounter-search.exe", "memo.txt"]


def testRemoveDataReportsFilesInUse(tmp_path):
    folder = tmp_path / "old"
    folder.mkdir()
    makeOldData(folder).close()
    with acquireSyncLock(folder / "encounters.db"):
        remaining = removeData(folder)
    # ロックしているファイルは、Windows では消せない(ほかの OS では消せる)
    assert set(remaining) <= set(dataFilePaths(folder))
    assert not (folder / "config.json").exists()


def testIsUnderOneDrive(tmp_path):
    root = tmp_path / "OneDrive"
    env = {"OneDrive": str(root)}
    assert isUnderOneDrive(root / "Desktop" / "ER", env)
    assert isUnderOneDrive(root, env)
    assert not isUnderOneDrive(tmp_path / "OneDriveOther", env)
    assert not isUnderOneDrive(tmp_path / "data", {})


def testMoveConfirmationWarnsAboutExeFolderOneDriveAndUnsavedChanges(tmp_path):
    old_dir, app_dir = tmp_path / "old", tmp_path / "app"
    plain = describeMoveConfirmation(
        old_dir, tmp_path / "new", app_dir=app_dir, unsaved=False, env={}
    )
    assert f"今: {old_dir}" in plain
    assert "今のフォルダからは消します" in plain
    assert "exe" not in plain
    assert "OneDrive" not in plain
    assert "保存していない変更" not in plain

    warned = describeMoveConfirmation(
        old_dir, app_dir, app_dir=app_dir, unsaved=True, env={"OneDrive": str(tmp_path)}
    )
    assert "exe を新しい版に入れ替えるときは" in warned
    assert "OneDrive で同期されています" in warned
    assert "まだ保存していない変更は、元に戻ります" in warned


def testUseExistingConfirmationAndResultTexts(tmp_path):
    text = describeUseExistingConfirmation(tmp_path, unsaved=False)
    assert "上書きしません" in text
    assert "保存していない変更" not in text

    assert describeChange(DataDirChange(tmp_path, moved=True)) == (
        f"保存先を変え、データを {tmp_path} に移しました"
    )
    assert describeChange(DataDirChange(tmp_path, moved=False)) == (
        f"保存先を変えました。{tmp_path} のデータを使います"
    )
    # 設定のウィンドウでは、パスを省く(すぐ上に出しているため)
    assert describeChange(DataDirChange(tmp_path, moved=True), include_dir=False) == (
        "保存先を変え、データを移しました"
    )
    assert describeChange(DataDirChange(tmp_path, moved=False), include_dir=False) == (
        "保存先を変えました。そのフォルダにあったデータを使います"
    )
    left = describeChange(
        DataDirChange(tmp_path, moved=True, remaining=(tmp_path / "old" / "encounters.db",))
    )
    assert "encounters.db は消せませんでした" in left


def testCopiedConfigKeepsUnknownKeys(tmp_path):
    # 写すのはファイルそのもの(このツールが知らない項目も残す)
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()
    (old_dir / "config.json").write_text(
        json.dumps({"my_nickname": "偽", "future_option": 1}), encoding="utf-8"
    )
    copyData(old_dir, new_dir)
    assert json.loads((new_dir / "config.json").read_text(encoding="utf-8"))["future_option"] == 1


def testCopyDataRejectsBrokenCopy(tmp_path, monkeypatch):
    """写した DB が壊れていたら、使わずに消して、元のまま続ける。"""
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()
    makeOldData(old_dir).close()

    monkeypatch.setattr(data_move, "quickCheck", lambda path: "偽の壊れ方")
    with pytest.raises(DataMoveError, match="壊れていました: 偽の壊れ方"):
        copyData(old_dir, new_dir)
    assert list(new_dir.iterdir()) == []
    assert countGames(old_dir / "encounters.db") == 3
