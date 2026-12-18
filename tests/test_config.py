"""設定と APIキーの読み込みのテスト。

本物のキーのファイル(data/private/)には触れない。app_root と env は必ず差し替える。
"""

import json
import sys
from pathlib import Path

import pytest

from er_encounter_search.config import (
    DEFAULT_API_KEY_RELATIVE_PATH,
    ApiKeyNotFoundError,
    AppConfig,
    ConfigError,
    DataDirMissingError,
    describeApiKeyStatus,
    getAppRoot,
    getConfigPath,
    getDataDir,
    getDbPath,
    getDefaultDataDir,
    getLocationPath,
    isSameDir,
    loadConfig,
    resolveApiKey,
    saveConfig,
    saveDataDir,
)


def testDescribeApiKeyStatusShowsOnlyWhereItWasFound(tmp_path):
    secret = "status-secret-value"
    from_env = describeApiKeyStatus(AppConfig(), env={"ER_API_KEY": secret}, app_root=tmp_path)
    assert from_env == "見つかりました(環境変数 ER_API_KEY)"

    key_path = writeKeyFile(tmp_path, secret)
    from_file = describeApiKeyStatus(AppConfig(), env={}, app_root=tmp_path)
    assert from_file == f"見つかりました(ファイル {key_path})"
    assert secret not in from_env + from_file


def testDescribeApiKeyStatusListsSearchedLocationsWhenMissing(tmp_path):
    status = describeApiKeyStatus(AppConfig(), env={}, app_root=tmp_path)
    assert status.startswith("APIキーが見つかりません。次の場所を探しました: 環境変数 ER_API_KEY")


def writeKeyFile(app_root, content: str, encoding: str = "utf-8"):
    path = app_root / DEFAULT_API_KEY_RELATIVE_PATH
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding=encoding)
    return path


def testLoadConfigReturnsDefaultsWhenMissing(tmp_path):
    config = loadConfig(tmp_path / "config.json")
    assert config == AppConfig()
    assert config.target_modes == [2, 3]
    assert config.rate_per_sec == 1.0
    assert config.exclude_bots is True


def testOldConfigWithoutExcludeBotsDefaultsToOn(tmp_path):
    # exclude_bots を追加する前に保存した設定ファイル
    path = tmp_path / "config.json"
    path.write_text('{"my_nickname": "Me", "rate_per_sec": 1.0}', encoding="utf-8")
    assert loadConfig(path).exclude_bots is True


def testSaveAndLoadRoundTrip(tmp_path):
    path = tmp_path / "sub" / "config.json"
    config = AppConfig(
        my_nickname="自分の名前", rate_per_sec=0.5, target_modes=[3], exclude_bots=False
    )
    saveConfig(config, path)
    assert loadConfig(path) == config
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["my_nickname"] == "自分の名前"
    assert saved["exclude_bots"] is False


@pytest.mark.parametrize(
    "content",
    [
        '{"rate_per_sec": 0}',
        '{"rate_per_sec": "1"}',
        '{"target_modes": [2, "3"]}',
        '{"exclude_bots": "yes"}',
        '{"exclude_bots": 1}',
        "[]",
        "{broken",
    ],
)
def testLoadConfigRejectsInvalid(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError):
        loadConfig(path)


def testDefaultDataDirUsesAppdata(tmp_path):
    assert getDefaultDataDir({"APPDATA": str(tmp_path)}) == tmp_path / "er_encounter_search"


def testDataDirIsDefaultUntilChanged(tmp_path):
    default = tmp_path / "default"
    assert getDataDir(default) == default
    assert getConfigPath(default) == default / "config.json"
    assert getDbPath(default) == default / "encounters.db"
    assert not getLocationPath(default).exists()


def testSavedDataDirIsUsedAndDefaultRemovesTheRecord(tmp_path):
    default = tmp_path / "default"
    custom = tmp_path / "custom"
    custom.mkdir()

    saveDataDir(custom, default)
    assert getDataDir(default) == custom
    recorded = json.loads(getLocationPath(default).read_text(encoding="utf-8"))
    assert recorded == {"data_dir": str(custom)}

    # 既定の場所に戻すと、記録を消す(大文字と小文字の違いは同じフォルダとみなす)
    saveDataDir(Path(str(default).upper()) if sys.platform == "win32" else default, default)
    assert not getLocationPath(default).exists()
    assert getDataDir(default) == default


def testMissingDataDirIsAnError(tmp_path):
    default = tmp_path / "default"
    gone = tmp_path / "gone"
    gone.mkdir()
    saveDataDir(gone, default)
    gone.rmdir()
    with pytest.raises(DataDirMissingError) as caught:
        getDataDir(default)
    assert caught.value.data_dir == gone
    assert str(gone) in str(caught.value)
    # 設定ファイルの誤りとして扱う(CLI と画面の既存のエラー処理で出せるように)
    assert isinstance(caught.value, ConfigError)


@pytest.mark.parametrize(
    "content",
    ["{broken", "[]", '{"data_dir": 1}', '{"data_dir": "relative/dir"}', "{}"],
)
def testBrokenLocationRecordIsAnError(tmp_path, content):
    default = tmp_path / "default"
    default.mkdir()
    getLocationPath(default).write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match="保存先の記録"):
        getDataDir(default)


def testIsSameDir(tmp_path):
    assert isSameDir(tmp_path / "a", tmp_path / "a" / ".." / "a")
    assert not isSameDir(tmp_path / "a", tmp_path / "b")
    if sys.platform == "win32":
        assert isSameDir(tmp_path / "a", Path(str(tmp_path / "a").upper()))


def testOldDbPathSettingIsRejected(tmp_path):
    # 以前の db_path(DB だけを別の場所に置く設定)に値があれば、黙って別の DB で始めない
    path = tmp_path / "config.json"
    path.write_text('{"my_nickname": "Me", "db_path": "D:/other/encounters.db"}', encoding="utf-8")
    with pytest.raises(ConfigError, match="db_path は使えなくなりました"):
        loadConfig(path)
    # 値が null なら(以前に保存した設定ファイル)、そのまま読む。保存し直すと消える
    path.write_text('{"my_nickname": "Me", "db_path": null}', encoding="utf-8")
    config = loadConfig(path)
    assert config.my_nickname == "Me"
    saveConfig(config, path)
    assert "db_path" not in json.loads(path.read_text(encoding="utf-8"))


def testApiKeyFromEnvHasPriority(tmp_path):
    writeKeyFile(tmp_path, "file-key")
    result = resolveApiKey(AppConfig(), env={"ER_API_KEY": " env-key \n"}, app_root=tmp_path)
    assert result.value == "env-key"
    assert "環境変数" in result.source


def testApiKeyFromConfiguredFile(tmp_path):
    configured = tmp_path / "elsewhere.txt"
    configured.write_text("configured-key", encoding="utf-8")
    writeKeyFile(tmp_path, "default-key")
    config = AppConfig(api_key_file=str(configured))
    result = resolveApiKey(config, env={}, app_root=tmp_path)
    assert result.value == "configured-key"


def testApiKeyFromDefaultFileStripsBomAndWhitespace(tmp_path):
    writeKeyFile(tmp_path, "  default-key\r\n", encoding="utf-8-sig")
    result = resolveApiKey(AppConfig(), env={}, app_root=tmp_path)
    assert result.value == "default-key"
    assert str(tmp_path / DEFAULT_API_KEY_RELATIVE_PATH) in result.source


def testEmptyKeyFileIsTreatedAsMissing(tmp_path):
    writeKeyFile(tmp_path, " \n")
    with pytest.raises(ApiKeyNotFoundError):
        resolveApiKey(AppConfig(), env={"ER_API_KEY": ""}, app_root=tmp_path)


def testMissingKeyErrorListsSearchedLocations(tmp_path):
    config = AppConfig(api_key_file=str(tmp_path / "nope.txt"))
    with pytest.raises(ApiKeyNotFoundError) as caught:
        resolveApiKey(config, env={}, app_root=tmp_path)
    message = str(caught.value)
    assert "ER_API_KEY" in message
    assert "nope.txt" in message
    assert "my_x_api_key.txt" in message


def testAppRootIsRepositoryWhenRunFromSource(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert (getAppRoot() / "pyproject.toml").is_file()


def testAppRootIsExeFolderWhenFrozen(tmp_path, monkeypatch):
    # exe(PyInstaller)で動いているときは sys.frozen が立ち、sys.executable が exe を指す。
    # フォルダごと別の場所にコピーしても、その場所がアプリのルートになる
    exe_dir = tmp_path / "copied" / "ER-encounter-search"
    exe_dir.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "ER-encounter-search.exe"))
    assert getAppRoot() == exe_dir.resolve()

    # キーの既定の置き場所は、exe の横の data/private になる
    writeKeyFile(exe_dir, "exe-side-key")
    result = resolveApiKey(AppConfig(), env={})
    assert result.value == "exe-side-key"
    assert result.source == f"ファイル {exe_dir.resolve() / DEFAULT_API_KEY_RELATIVE_PATH}"


def testApiKeyResultReprHidesValue(tmp_path):
    result = resolveApiKey(AppConfig(), env={"ER_API_KEY": "secret-value"}, app_root=tmp_path)
    assert "secret-value" not in repr(result)
