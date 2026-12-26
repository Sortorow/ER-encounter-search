"""scripts/build_exe.py の検査の部分のテスト。PyInstaller は動かさない(時間がかかるため)。

ビルドの結果に見立てたフォルダを一時フォルダに作って検査する。本物の data/private には触れない。
"""

import builtins
import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "build_exe.py"
SPEC_PATH = REPO_ROOT / "packaging" / "er_encounter_search.spec"


def loadScript():
    spec = importlib.util.spec_from_file_location("build_exe", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_exe = loadScript()


def licenseTextPaths() -> list[str]:
    return [
        (build_exe.LICENSE_TEXTS_IN_APP / entry.file_name).as_posix()
        for entry in build_exe.LICENSE_ENTRIES
    ]


def makeAppDir(root: Path, extra: list[str] = ()) -> Path:
    """ビルドの結果に見立てたフォルダを作る。extra は追加するファイルの相対パス。"""
    app_dir = root / build_exe.APP_NAME
    files = [
        build_exe.EXE_NAME,
        "_internal/python315.dll",
        "_internal/base_library.zip",
        "_internal/_tcl_data/encoding/utf-8.enc",
        "_internal/certifi/cacert.pem",
        *licenseTextPaths(),
        *extra,
    ]
    for relative in files:
        path = app_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"dummy")
    return app_dir


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        ("data/private/my_x_api_key.txt", "data/private(APIキーの置き場所)"),
        ("_internal/data/private", "data/private(APIキーの置き場所)"),
        ("_internal/Data/Private/other.txt", "data/private(APIキーの置き場所)"),
        ("my_x_api_key.txt", "APIキーのファイル"),
        ("_internal/MY_X_API_KEY.TXT", "APIキーのファイル"),
        ("samples/game_1.json", "生の API のレスポンス(samples/)"),
        ("encounters.db", "DB のファイル(他プレイヤーのニックネームを含む)"),
        ("_internal/encounters.db-wal", "DB のファイル(他プレイヤーのニックネームを含む)"),
        ("encounters.db.backup", "DB のファイル(他プレイヤーのニックネームを含む)"),
        ("encounters.db.sync.lock", "DB のファイル(他プレイヤーのニックネームを含む)"),
        ("config.json", "設定ファイル"),
        ("config.json.broken", "設定ファイル"),
        ("er_encounter.log", "ログ"),
        ("er_encounter.log.1", "ログ"),
        (".env", "環境変数のファイル"),
        ("ER-encounter-search.exe", None),
        ("_internal/data/other.txt", None),
        ("_internal/private/other.txt", None),
        ("_internal/database.py", None),
        ("_internal/er_encounter_search/license_texts/python.txt", None),
    ],
)
def testDescribeForbidden(relative, expected):
    assert build_exe.describeForbidden(Path(relative)) == expected


def testCleanAppDirPasses(tmp_path, capsys):
    app_dir = makeAppDir(tmp_path)
    assert build_exe.findForbiddenFiles(app_dir) == []
    assert build_exe.findMissingLicenseTexts(app_dir) == []
    assert build_exe.main(["--check-only", "--app-dir", str(app_dir)]) == 0
    out = capsys.readouterr().out
    assert "検査に通りました" in out
    assert f"ライセンスの画面に出す文 {len(build_exe.LICENSE_ENTRIES)} 個" in out


def testMissingLicenseTextFails(tmp_path, capsys):
    app_dir = makeAppDir(tmp_path)
    missing = build_exe.LICENSE_TEXTS_IN_APP / "python.txt"
    (app_dir / missing).unlink()
    assert build_exe.findMissingLicenseTexts(app_dir) == [missing]
    assert build_exe.main(["--check-only", "--app-dir", str(app_dir)]) == 1
    err = capsys.readouterr().err
    assert "ライセンスの画面に出す文が入っていません" in err
    assert "python.txt" in err


def testAppDirWithKeyFileFails(tmp_path, capsys):
    app_dir = makeAppDir(tmp_path, ["data/private/my_x_api_key.txt", "_internal/encounters.db"])
    found = build_exe.findForbiddenFiles(app_dir)
    assert [relative.as_posix() for relative, _ in found] == [
        "_internal/encounters.db",
        "data/private",
        "data/private/my_x_api_key.txt",
    ]
    assert build_exe.main(["--check-only", "--app-dir", str(app_dir)]) == 1
    err = capsys.readouterr().err
    assert "含めてはいけないもの" in err
    assert "my_x_api_key.txt" in err


def testMissingExeFails(tmp_path, capsys):
    app_dir = makeAppDir(tmp_path)
    (app_dir / build_exe.EXE_NAME).unlink()
    assert build_exe.main(["--check-only", "--app-dir", str(app_dir)]) == 1
    assert "exe が見つかりません" in capsys.readouterr().err


def testCheckLooksOnlyAtNamesAndNeverOpensFiles(tmp_path, monkeypatch):
    # APIキーのファイルを読まないことを確かめる: 検査の間は、ファイルを開くとテストが失敗する
    app_dir = makeAppDir(tmp_path, ["data/private/my_x_api_key.txt"])

    def refuseOpen(*args, **kwargs):
        raise AssertionError(f"ファイルを開こうとしました: {args[0]!r}")

    monkeypatch.setattr(builtins, "open", refuseOpen)
    monkeypatch.setattr(Path, "open", refuseOpen)
    found = build_exe.findForbiddenFiles(app_dir)
    assert len(found) == 2
    assert build_exe.findMissingLicenseTexts(app_dir) == []


def testExeIsNamedAfterProjectFolder():
    # exe とフォルダの名前は、プロジェクトのフォルダ名に合わせる(ユーザーの決定)
    assert build_exe.APP_NAME == "ER-encounter-search"
    # spec とビルドのスクリプトで、名前を食い違わせない(食い違うと検査が exe を見つけられない)
    text = SPEC_PATH.read_text(encoding="utf-8")
    assert f'APP_NAME = "{build_exe.APP_NAME}"' in text


def testSpecIncludesOnlyLicenseTextsAndHasNoConsole():
    # spec にライセンス文のほかの datas を足したり、端末を出したりする変更を防ぐ
    text = SPEC_PATH.read_text(encoding="utf-8")
    assert 'LICENSE_TEXTS = ROOT / "src" / "er_encounter_search" / "license_texts"' in text
    assert 'datas=[(str(LICENSE_TEXTS), "er_encounter_search/license_texts")],' in text
    # 置き先は、検査で確かめる場所と同じにする
    assert (
        build_exe.LICENSE_TEXTS_IN_APP.as_posix() == "_internal/er_encounter_search/license_texts"
    )
    assert "console=False," in text
    assert "upx=False," in text
    assert "private" not in text
    assert "my_x_api_key" not in text


def testInstalledVersionsMatchThePinnedOnes():
    """今の環境が、exe を作る版と同じか。違えば、constraints-exe.txt のとおりに入れ直す。"""
    pinned = build_exe.readPinnedVersions()
    assert "requests" in pinned and "pyinstaller" in pinned
    assert build_exe.findVersionMismatches(pinned) == []


def testEveryLibraryInTheExeIsPinned():
    """ライセンスの画面に出すライブラリ(Python 本体を除く)は、すべて版を固定してある。"""
    pinned = {name.lower() for name in build_exe.readPinnedVersions()}
    libraries = {entry.name.lower() for entry in build_exe.LICENSE_ENTRIES}
    assert libraries - pinned <= {"python", "er encounter", "er-encounter-search"}


def testBuildStopsWhenVersionsDiffer(tmp_path, monkeypatch, capsys):
    path = tmp_path / "constraints.txt"
    path.write_text("# 説明\n\nrequests==0.0.1\nno-such-library==1.0\n", encoding="utf-8")
    pinned = build_exe.readPinnedVersions(path)
    assert pinned == {"requests": "0.0.1", "no-such-library": "1.0"}

    monkeypatch.setattr(build_exe, "readPinnedVersions", lambda: pinned)
    monkeypatch.setattr(build_exe, "build", lambda: pytest.fail("ビルドしてはいけない"))
    assert build_exe.main([]) == 1
    message = capsys.readouterr().err
    assert "固定した版 0.0.1" in message
    assert "no-such-library: 入っている版 なし、固定した版 1.0" in message
