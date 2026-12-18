"""保存先を変えるときに、設定ファイルと DB を新しいフォルダに移す。

docs/PLAN.md 13章「保存先を変える機能」。途中で失敗しても、元のデータが残る順に進める。
1. copyData: 新しいフォルダに書き込めるか確かめ、DB と設定ファイルを写す。DB は SQLite の
   バックアップの機能で写す(WAL に残っている分も含めて、そろった状態で写る)。一時的な名前で
   写し、quick_check で確かめてから本来の名前にする。元になければ、空の DB と既定の設定を作る。
   失敗したら、新しいフォルダに作ったファイルを消す。
2. 呼び出す側が保存先の記録(config.saveDataDir)を書き換え、DB を開き直す。
3. removeData: 元のフォルダの、このツールのファイルだけを消す。フォルダは消さない(exe の
   フォルダのこともあるため)。消せなかったファイルは返す。

同期のロックは呼び出す側が取る(画面は app.py、データの削除と同じ)。
"""

import os
import shutil
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from er_encounter_search.config import (
    CONFIG_FILE_NAME,
    DB_FILE_NAME,
    AppConfig,
    isSameDir,
    saveConfig,
)
from er_encounter_search.store.db import openDb
from er_encounter_search.store.sync_lock import SYNC_LOCK_SUFFIX

# DB の付属のファイル(WAL、共有メモリ、同期のロック)
DB_SIDE_SUFFIXES = ("-wal", "-shm", SYNC_LOCK_SUFFIX)
# 写している途中の DB の名前(写し終えて確かめてから、本来の名前にする)
COPYING_SUFFIX = ".copying"
WRITE_TEST_NAME = ".er_encounter_search_write_test"
# OneDrive の同期のフォルダを指す環境変数
ONEDRIVE_ENV_NAMES = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")


class DataMoveError(Exception):
    """保存先を変えられなかった。メッセージはそのまま画面に出す。"""


@dataclass(frozen=True)
class DataDirChange:
    """保存先を変えた結果。

    moved: 今のデータを移したか(False なら、新しいフォルダにあったデータを使った)。
    remaining: 元のフォルダで消せなかったファイル。
    """

    new_dir: Path
    moved: bool
    remaining: tuple[Path, ...] = ()


def dataFilePaths(folder: Path) -> tuple[Path, ...]:
    """そのフォルダの、このツールのファイル(設定ファイル、DB とその付属のファイル)。"""
    return (
        folder / CONFIG_FILE_NAME,
        folder / DB_FILE_NAME,
        *(folder / (DB_FILE_NAME + suffix) for suffix in DB_SIDE_SUFFIXES),
    )


def hasData(folder: Path) -> bool:
    """そのフォルダに、このツールの設定ファイルか DB があるか。"""
    return (folder / CONFIG_FILE_NAME).exists() or (folder / DB_FILE_NAME).exists()


def isUnderOneDrive(folder: Path, env: Mapping[str, str] | None = None) -> bool:
    """OneDrive で同期しているフォルダの中か(環境変数 OneDrive などで判断する)。"""
    env = os.environ if env is None else env
    for name in ONEDRIVE_ENV_NAMES:
        root = env.get(name)
        if not root:
            continue
        root_path = os.path.normcase(os.path.abspath(root))
        target = os.path.normcase(os.path.abspath(folder))
        if target == root_path or target.startswith(root_path.rstrip(os.sep) + os.sep):
            return True
    return False


def checkWritable(folder: Path) -> None:
    """フォルダを作り(なければ)、ファイルを書けるか確かめる。書けなければ DataMoveError。"""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / WRITE_TEST_NAME
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as error:
        raise DataMoveError(
            f"このフォルダには書き込めません: {folder}({error.strerror or error})"
        ) from error


def _removeQuietly(paths: list[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _backupDb(source_path: Path, target_path: Path) -> None:
    """DB を写し、写したものを quick_check で確かめる。"""
    source = sqlite3.connect(str(source_path))
    try:
        target = sqlite3.connect(str(target_path))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    check = sqlite3.connect(str(target_path))
    try:
        result = check.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        check.close()
    if result != "ok":
        raise DataMoveError(f"写した DB を確かめたところ、壊れていました: {result}")


def copyData(old_dir: Path, new_dir: Path) -> None:
    """old_dir の DB と設定ファイルを new_dir に写す。元になければ、空の DB と既定の設定を作る。

    元のフォルダは変えない。失敗したら、new_dir に作ったファイルを消して DataMoveError。
    new_dir に設定ファイルか DB がすでにあるときは呼ばないこと(hasData で確かめる)。
    """
    if isSameDir(old_dir, new_dir):
        raise DataMoveError("今の保存先と同じフォルダです")
    checkWritable(new_dir)
    new_db = new_dir / DB_FILE_NAME
    copying_db = new_dir / (DB_FILE_NAME + COPYING_SUFFIX)
    created = [
        *dataFilePaths(new_dir),
        copying_db,
        *(copying_db.with_name(copying_db.name + suffix) for suffix in ("-wal", "-shm")),
    ]
    try:
        old_db = old_dir / DB_FILE_NAME
        if old_db.exists():
            _backupDb(old_db, copying_db)
            os.replace(copying_db, new_db)
        else:
            openDb(new_db).close()
        old_config = old_dir / CONFIG_FILE_NAME
        new_config = new_dir / CONFIG_FILE_NAME
        if old_config.exists():
            shutil.copy2(old_config, new_config)
        else:
            saveConfig(AppConfig(), new_config)
    except DataMoveError:
        _removeQuietly(created)
        raise
    except (OSError, sqlite3.Error) as error:
        _removeQuietly(created)
        raise DataMoveError(f"データを新しいフォルダに写せませんでした: {error}") from error


def removeData(folder: Path) -> tuple[Path, ...]:
    """そのフォルダの、このツールのファイルだけを消す。消せなかったファイルを返す。"""
    remaining: list[Path] = []
    for path in dataFilePaths(folder):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            remaining.append(path)
    return tuple(remaining)


# ---- 画面に出す文 ----


def describeMoveConfirmation(
    old_dir: Path,
    new_dir: Path,
    *,
    app_dir: Path,
    unsaved: bool,
    env: Mapping[str, str] | None = None,
) -> str:
    """今のデータを新しいフォルダに移すときの、確認の文。"""
    lines = [
        "保存先を変えます。",
        "",
        f"今: {old_dir}",
        f"新しい保存先: {new_dir}",
        "",
        "設定ファイル(config.json)と DB(encounters.db)を新しい保存先に移し、"
        "今のフォルダからは消します。DB が大きいと、少し時間がかかります。",
    ]
    if isSameDir(new_dir, app_dir):
        lines += [
            "",
            "exe と同じ場所です。exe を新しい版に入れ替えるときは、"
            "config.json と encounters.db を消さずに残してください。",
        ]
    if isUnderOneDrive(new_dir, env):
        lines += [
            "",
            "このフォルダは OneDrive で同期されています。同期の最中に DB が壊れることがあるので、"
            "おすすめしません。",
        ]
    if unsaved:
        lines += ["", "この画面でまだ保存していない変更は、元に戻ります。"]
    lines += ["", "変えますか？"]
    return "\n".join(lines)


def describeUseExistingConfirmation(new_dir: Path, *, unsaved: bool) -> str:
    """新しいフォルダに、すでにデータがあるときの確認の文。"""
    lines = [
        f"{new_dir} には、すでに設定ファイルか DB があります。",
        "",
        "[はい] を押すと、そのフォルダのデータを使います(上書きしません)。"
        "今のフォルダのデータは、移さずにそのまま残します。",
        "[いいえ] を押すと、保存先を変えません。",
    ]
    if unsaved:
        lines += ["", "この画面でまだ保存していない変更は、元に戻ります。"]
    return "\n".join(lines)


def describeChange(change: DataDirChange, *, include_dir: bool = True) -> str:
    """保存先を変えた後に出す文。

    include_dir: 新しい保存先のパスを入れるか(設定のウィンドウでは、すぐ上にパスを出すので省く)。
    """
    if not change.moved:
        where = f"{change.new_dir} の" if include_dir else "そのフォルダにあった"
        text = f"保存先を変えました。{where}データを使います"
    else:
        where = f" {change.new_dir} に" if include_dir else ""
        text = f"保存先を変え、データを{where}移しました"
    if change.remaining:
        names = "、".join(path.name for path in change.remaining)
        text += (
            f"。元のフォルダの {names} は消せませんでした"
            "(別の画面か CLI で開いているかもしれません)。閉じてから、手で消してください"
        )
    return text
