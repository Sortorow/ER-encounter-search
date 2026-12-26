"""設定のウィンドウで保存先を変える流れ(gui/settings_dialog.py、gui/app.py)のテスト。

docs/PLAN.md 13章「保存先を変える機能」。一時フォルダだけを使い、データはすべて偽の値。
実際の API は呼ばない。確認とフォルダの選択は、ダイアログを出さずに答える。
Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import json
import tkinter as tk
from pathlib import Path

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.config import (
    AppConfig,
    getConfigPath,
    getDefaultDataDir,
    getLocationPath,
    loadConfig,
    saveConfig,
)
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.settings_dialog import SettingsDialog
from er_encounter_search.store import account_repo, db
from er_encounter_search.store.sync_lock import SYNC_LOCKED_MESSAGE, acquireSyncLock
from game_data import addGame

FAKE_NICKNAME = "偽の名前"


@pytest.fixture
def tk_root():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass  # テストの中で閉じた


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """既定の保存先と exe のフォルダを、一時フォルダに差し替える。

    本物のキーのファイルと、リポジトリのルート(ソースから動かしたときの exe のフォルダ)に
    触れない。差し替えが効かずにルートへ書いてしまったら、テストを失敗させる。
    """
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(config_module, "getAppRoot", lambda: tmp_path / "app")
    monkeypatch.delenv("ER_API_KEY", raising=False)
    monkeypatch.delenv("OneDrive", raising=False)
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "ER-encounter-search.exe").write_bytes(b"fake exe")
    root_files = [REPO_ROOT / "config.json", REPO_ROOT / "encounters.db"]
    existed = [path.exists() for path in root_files]
    yield tmp_path
    for path, before in zip(root_files, existed, strict=True):
        assert before or not path.exists(), f"テストがリポジトリのルートに書きました: {path}"


class Answers:
    """確認とフォルダの選択に、決めておいた答えを返す。聞かれた文は残す。"""

    def __init__(self, *, confirm: bool = True, chosen: Path | None = None):
        self.confirm = confirm
        self.chosen = chosen
        self.questions: list[tuple[str, str]] = []
        self.opened: list[Path] = []

    def ask(self, title: str, message: str) -> bool:
        self.questions.append((title, message))
        return self.confirm

    def choose(self, _initial: Path) -> Path | None:
        return self.chosen

    def open(self, folder: Path) -> None:
        self.opened.append(folder)


def makeApp(root: tk.Tk, answers: Answers) -> EncounterApp:
    app = EncounterApp(
        root, confirm=answers.ask, choose_dir=answers.choose, open_folder=answers.open
    )
    root.update()
    return app


def openSettings(app: EncounterApp) -> SettingsDialog:
    app.openSettings()
    dialog = app.settings_dialog
    assert dialog is not None
    dialog.window.withdraw()
    return dialog


def addFakeData(games: int, nickname: str = FAKE_NICKNAME) -> None:
    """既定の保存先に、偽の設定と試合を入れておく(アプリを起動する前に呼ぶ)。"""
    saveConfig(AppConfig(legacy_nickname=nickname), getConfigPath())
    conn = db.openDb(getDefaultDataDir() / "encounters.db")
    try:
        for game_id in range(1, games + 1):
            addGame(conn, game_id)
    finally:
        conn.close()


def accountNames(app: EncounterApp) -> list[str | None]:
    assert app.conn is not None
    return [account.nickname for account in account_repo.listAccounts(app.conn)]


def gameCount(app: EncounterApp) -> int:
    assert app.conn is not None
    return app.conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]


def fileNames(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def testSettingsShowTheDataDir(isolated, tk_root):
    answers = Answers()
    app = makeApp(tk_root, answers)
    dialog = openSettings(app)

    default = getDefaultDataDir()
    assert dialog.data_dir_var.get() == str(default)
    # 今の保存先と同じ場所のボタンは押せない
    assert str(dialog.default_dir_button["state"]) == "disabled"
    assert str(dialog.app_dir_button["state"]) == "normal"

    dialog.openDataDir()
    assert answers.opened == [default]


def testMovingDataToAnotherFolder(isolated, tk_root):
    addFakeData(games=3)
    new_dir = isolated / "chosen" / "ER"
    answers = Answers(chosen=new_dir)
    app = makeApp(tk_root, answers)
    dialog = openSettings(app)
    default = getDefaultDataDir()

    dialog.chooseDataDir()

    title, message = answers.questions[-1]
    assert title == "保存先の変更"
    assert f"新しい保存先: {new_dir}" in message
    assert "exe" not in message
    # 画面は新しい保存先の DB を使う
    assert app.data_dir == new_dir
    assert app.db_path == new_dir / "encounters.db"
    assert gameCount(app) == 3
    assert accountNames(app) == [FAKE_NICKNAME]
    # 元のフォルダには、保存先の記録だけが残る
    assert fileNames(default) == ["location.json"]
    assert json.loads(getLocationPath().read_text(encoding="utf-8")) == {"data_dir": str(new_dir)}
    # 設定のウィンドウも新しい保存先を出す
    assert dialog.data_dir_var.get() == str(new_dir)
    assert dialog.data_dir_message_var.get() == "保存先を変え、データを移しました"
    assert app.status_var.get() == f"保存先を変え、データを {new_dir} に移しました"
    assert str(dialog.default_dir_button["state"]) == "normal"

    # 保存すると、新しい保存先の設定ファイルに書く
    dialog.fields["rate_per_sec"].set("0.5")
    dialog.save()
    assert loadConfig(new_dir / "config.json").rate_per_sec == 0.5
    assert fileNames(default) == ["location.json"]

    # 起動し直しても、新しい保存先を使う
    app.onClose()
    restarted = makeApp(tk_root := tk.Tk(), Answers())
    try:
        assert restarted.data_dir == new_dir
        assert gameCount(restarted) == 3
    finally:
        restarted.onClose()
        try:
            tk_root.destroy()
        except tk.TclError:
            pass


def testExeFolderWarnsAndMovingBackKeepsTheExe(isolated, tk_root):
    addFakeData(games=2)
    answers = Answers()
    app = makeApp(tk_root, answers)
    dialog = openSettings(app)
    app_dir = isolated / "app"

    dialog.useAppDir()
    assert "exe を新しい版に入れ替えるときは" in answers.questions[-1][1]
    assert app.data_dir == app_dir
    # 開いている DB の付属のファイル(-wal、-shm)もある
    assert {"ER-encounter-search.exe", "config.json", "encounters.db"} <= set(fileNames(app_dir))
    assert str(dialog.app_dir_button["state"]) == "disabled"

    # 既定の場所に戻すと、保存先の記録を消し、exe のフォルダには exe だけが残る
    dialog.useDefaultDir()
    assert app.data_dir == getDefaultDataDir()
    assert gameCount(app) == 2
    assert not getLocationPath().exists()
    assert fileNames(app_dir) == ["ER-encounter-search.exe"]


def testFolderWithDataIsUsedNotOverwritten(isolated, tk_root):
    addFakeData(games=3)
    # 前に使っていたフォルダ(別の設定と、試合が1件の DB)
    other = isolated / "other"
    other.mkdir()
    saveConfig(AppConfig(legacy_nickname="別の偽の名前", exclude_bots=False), other / "config.json")
    conn = db.openDb(other / "encounters.db")
    addGame(conn, 99)
    conn.close()
    answers = Answers(chosen=other)
    app = makeApp(tk_root, answers)
    dialog = openSettings(app)

    dialog.chooseDataDir()
    assert "上書きしません" in answers.questions[-1][1]
    assert app.data_dir == other
    assert gameCount(app) == 1
    # アカウントの一覧と入力欄は、そのフォルダの内容で読み直す
    assert accountNames(app) == ["別の偽の名前"]
    assert dialog.accounts.tree.item("1", "values")[0] == "別の偽の名前"
    assert dialog.fields["exclude_bots"].get() is False
    assert dialog.data_dir_message_var.get() == (
        "保存先を変えました。そのフォルダにあったデータを使います"
    )
    assert app.status_var.get() == f"保存先を変えました。{other} のデータを使います"
    # 今までのフォルダのデータは消さない
    default = getDefaultDataDir()
    assert {"config.json", "encounters.db"} <= set(fileNames(default))


def testDecliningChangesNothing(isolated, tk_root):
    addFakeData(games=1)
    new_dir = isolated / "chosen"
    answers = Answers(confirm=False, chosen=new_dir)
    app = makeApp(tk_root, answers)
    dialog = openSettings(app)

    dialog.chooseDataDir()
    assert len(answers.questions) == 1
    assert app.data_dir == getDefaultDataDir()
    assert not new_dir.exists()
    assert not getLocationPath().exists()

    # フォルダを選ばずに閉じたときは、何も聞かない
    answers.chosen = None
    dialog.chooseDataDir()
    assert len(answers.questions) == 1


def testUnsavedChangesAreMentionedAndReverted(isolated, tk_root):
    addFakeData(games=1)
    answers = Answers(chosen=isolated / "chosen")
    app = makeApp(tk_root, answers)
    dialog = openSettings(app)

    dialog.fields["rate_per_sec"].set("0.5")
    dialog.chooseDataDir()
    assert "まだ保存していない変更は、元に戻ります" in answers.questions[-1][1]
    assert dialog.fields["rate_per_sec"].get() == "1"


def testChangeIsRefusedWhileAnotherProcessSyncs(isolated, tk_root):
    addFakeData(games=1)
    new_dir = isolated / "chosen"
    app = makeApp(tk_root, Answers(chosen=new_dir))
    dialog = openSettings(app)

    assert app.db_path is not None
    with acquireSyncLock(app.db_path):
        dialog.chooseDataDir()
    assert dialog.data_dir_message_var.get() == SYNC_LOCKED_MESSAGE
    assert app.data_dir == getDefaultDataDir()
    assert not new_dir.exists()
    assert gameCount(app) == 1


def testMissingDataDirAtStartupCanBeResetToDefault(isolated, tk_root):
    addFakeData(games=2)
    gone = isolated / "gone"
    getLocationPath().write_text(json.dumps({"data_dir": str(gone)}), encoding="utf-8")

    answers = Answers(confirm=True)
    app = makeApp(tk_root, answers)
    title, message = answers.questions[0]
    assert title == "保存先が見つかりません"
    assert str(gone) in message
    # 既定の場所に戻して始める(見つからないフォルダは作らない)
    assert app.data_dir == getDefaultDataDir()
    assert gameCount(app) == 2
    assert not getLocationPath().exists()
    assert not gone.exists()


def testMissingDataDirAtStartupCanBeLeftAlone(isolated, tk_root):
    gone = isolated / "gone"
    getDefaultDataDir().mkdir(parents=True)
    getLocationPath().write_text(json.dumps({"data_dir": str(gone)}), encoding="utf-8")

    app = makeApp(tk_root, Answers(confirm=False))
    assert app.conn is None
    assert app.status_var.get().startswith("起動できませんでした: 保存先のフォルダが見つかりません")
    # [設定] で別の保存先に変えられる(下のテスト)
    assert str(app.settings_button["state"]) == "normal"
    assert str(app.sync_button["state"]) == "disabled"
    # 記録は残す(ドライブをつないで起動し直せば使える)
    assert getLocationPath().exists()
    assert not gone.exists()


# ---- 開けない保存先(PLAN_REFACTORING.md の R2-2) ----


def makeNewerDb(folder: Path) -> None:
    """このアプリより新しい版の DB(開けない)を作る。"""
    folder.mkdir(parents=True, exist_ok=True)
    conn = db.openDb(folder / "encounters.db")
    conn.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
    conn.close()


def testFolderWithUnopenableDbIsRefusedAndTheCurrentOneIsKept(isolated, tk_root):
    # 前は、保存先の記録を先に書き換えていたので、起動し直しても使えなくなった
    addFakeData(games=3)
    newer = isolated / "newer"
    makeNewerDb(newer)
    app = makeApp(tk_root, Answers(chosen=newer))
    dialog = openSettings(app)

    dialog.chooseDataDir()
    message = dialog.data_dir_message_var.get()
    assert message.startswith("そのフォルダのデータを開けないので、保存先は変えていません: DB の")
    assert not getLocationPath().exists()
    # 今の保存先のまま使える
    assert app.data_dir == getDefaultDataDir()
    assert gameCount(app) == 3
    assert dialog.data_dir_var.get() == str(getDefaultDataDir())
    assert str(app.sync_button["state"]) == "normal"


def testFileThatIsNotADbIsRefusedAndNotLocked(isolated, tk_root):
    addFakeData(games=1)
    other = isolated / "other"
    other.mkdir()
    (other / "encounters.db").write_bytes(b"this is not a database file" * 100)
    app = makeApp(tk_root, Answers(chosen=other))
    dialog = openSettings(app)
    dialog.chooseDataDir()
    assert "開けないので、保存先は変えていません" in dialog.data_dir_message_var.get()
    # 失敗した接続が残っていると、Windows では消せない
    (other / "encounters.db").unlink()
    assert gameCount(app) == 1


def testFailedMoveLeavesNothingInTheNewFolder(isolated, tk_root, monkeypatch):
    addFakeData(games=2)
    new_dir = isolated / "chosen"
    app = makeApp(tk_root, Answers(chosen=new_dir))
    dialog = openSettings(app)

    def failSave(_data_dir):
        raise PermissionError(13, "アクセスが拒否されました")

    monkeypatch.setattr("er_encounter_search.core.data_move.saveDataDir", failSave)
    dialog.chooseDataDir()
    assert "保存先を記録できませんでした" in dialog.data_dir_message_var.get()
    assert fileNames(new_dir) == []
    assert app.data_dir == getDefaultDataDir()
    assert gameCount(app) == 2


def testUnopenableCurrentDataCanBeLeftForANewFolder(isolated, tk_root):
    makeNewerDb(getDefaultDataDir())
    new_dir = isolated / "chosen"
    answers = Answers(chosen=new_dir)
    app = makeApp(tk_root, answers)
    assert app.status_var.get().startswith("起動できませんでした: DB のスキーマ(バージョン 999)")
    assert "「設定」の「保存先」" in app.status_var.get()
    assert str(app.sync_button["state"]) == "disabled"

    dialog = openSettings(app)
    # 出すのは保存先だけ(設定の項目、データの削除、保存は出さない)
    assert dialog.fields == {}
    assert dialog.delete_button is None
    assert dialog.data_dir_var.get() == str(getDefaultDataDir())
    assert str(dialog.default_dir_button["state"]) == "disabled"

    dialog.chooseDataDir()
    assert "今の保存先のデータは、消さずにそのまま残します" in answers.questions[-1][1]
    # ウィンドウを閉じ、空の状態から使えるようになる
    assert dialog.closed and app.settings_dialog is None
    assert app.data_dir == new_dir
    assert gameCount(app) == 0
    assert app.status_var.get() == f"保存先を {new_dir} に変えました。空の状態から始めます"
    assert str(app.sync_button["state"]) == "normal"
    assert str(app.search_tab.query_entry["state"]) == "normal"
    assert str(app.history_tab.mode_combo["state"]) == "readonly"
    assert str(app.stats_tab.min_games_check["state"]) == "normal"
    # 開けなかったデータには触らない
    assert (getDefaultDataDir() / "encounters.db").exists()
    # ふつうの設定の画面を開ける
    assert "rate_per_sec" in openSettings(app).fields


def testMissingDataDirCanBeReplacedByAFolderWithData(isolated, tk_root):
    addFakeData(games=2)
    gone = isolated / "gone"
    getLocationPath().write_text(json.dumps({"data_dir": str(gone)}), encoding="utf-8")
    answers = Answers(confirm=False)
    app = makeApp(tk_root, answers)
    dialog = openSettings(app)
    assert dialog.data_dir_var.get() == str(gone)
    assert str(dialog.open_folder_button["state"]) == "disabled"

    # やめれば、何も変えない
    dialog.useDefaultDir()
    assert not dialog.closed
    assert app.conn is None
    answers.confirm = True
    dialog.useDefaultDir()
    assert "上書きしません" in answers.questions[-1][1]
    assert app.data_dir == getDefaultDataDir()
    assert gameCount(app) == 2
    assert not getLocationPath().exists()
    assert not gone.exists()


def testBrokenLocationRecordCanBeFixedFromTheSettings(isolated, tk_root):
    getDefaultDataDir().mkdir(parents=True)
    getLocationPath().write_text("{broken", encoding="utf-8")
    app = makeApp(tk_root, Answers())
    dialog = openSettings(app)
    assert dialog.data_dir_var.get() == "(分かりません)"
    dialog.useDefaultDir()
    assert app.data_dir == getDefaultDataDir()
    assert app.conn is not None
    assert not getLocationPath().exists()


def testRecoveryWindowStaysOpenWhenTheNewFolderAlsoFails(isolated, tk_root):
    makeNewerDb(getDefaultDataDir())
    newer = isolated / "newer"
    makeNewerDb(newer)
    app = makeApp(tk_root, Answers(chosen=newer))
    dialog = openSettings(app)
    dialog.chooseDataDir()
    assert not dialog.closed
    assert "保存先は変えていません" in dialog.data_dir_message_var.get()
    assert app.conn is None
    assert not getLocationPath().exists()


# ---- ログ ----


def testLogMovesWithTheData(isolated, tk_root):
    addFakeData(games=1)
    new_dir = isolated / "chosen"
    default = getDefaultDataDir()
    (default / "er_encounter.log.1").write_text("古いログ\n", encoding="utf-8")
    (default / "config.json.broken").write_text("{broken", encoding="utf-8")
    app = makeApp(tk_root, Answers(chosen=new_dir))
    openSettings(app).chooseDataDir()
    assert fileNames(default) == ["location.json"]
    text = (new_dir / "er_encounter.log").read_text(encoding="utf-8")
    # 移す前の行に続けて、新しい保存先で書く
    assert text.index("起動しました") < text.index("保存先を変えました(データを移した)")
    assert (new_dir / "er_encounter.log.1").read_text(encoding="utf-8") == "古いログ\n"
    assert (new_dir / "config.json.broken").exists()


def testFirstStartIsLoggedBeforeTheDbIsMade(isolated, tk_root):
    assert not getDefaultDataDir().exists()
    makeApp(tk_root, Answers())
    text = (getDefaultDataDir() / "er_encounter.log").read_text(encoding="utf-8")
    # DB の形を新しくした記録は、更新した後の不具合を調べるのに要る
    assert text.index("起動しました") < text.index("DB の形を版 0 から") < text.index("設定: ")


def testNothingIsLoggedAtStartupWhenTurnedOff(isolated, tk_root):
    makeNewerDb(getDefaultDataDir())
    saveConfig(AppConfig(write_log=False), getConfigPath())
    app = makeApp(tk_root, Answers())
    assert app.conn is None
    assert not (getDefaultDataDir() / "er_encounter.log").exists()


def testStartupFailureIsLogged(isolated, tk_root):
    makeNewerDb(getDefaultDataDir())
    makeApp(tk_root, Answers())
    text = (getDefaultDataDir() / "er_encounter.log").read_text(encoding="utf-8")
    assert "SchemaVersionError: DB のスキーマ(バージョン 999)" in text
    assert str(isolated) not in text


def testMissingDataDirIsLoggedInTheDefaultFolder(isolated, tk_root):
    getDefaultDataDir().mkdir(parents=True)
    gone = isolated / "gone"
    getLocationPath().write_text(json.dumps({"data_dir": str(gone)}), encoding="utf-8")
    makeApp(tk_root, Answers(confirm=False))
    text = (getDefaultDataDir() / "er_encounter.log").read_text(encoding="utf-8")
    assert "DataDirMissingError" in text
    assert "gone" not in text
