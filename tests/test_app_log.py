"""ログ(app_log.py)のテスト。書いてはいけないものが、ログに入らないことを確かめる。

一時フォルダだけを使う。名前などはすべて偽の値。同期を通したときのログは test_gui_app.py と
test_cli.py で確かめる。
"""

import logging
import sqlite3

import pytest

from er_encounter_search import app_log
from er_encounter_search.api.errors import ApiError, ApiResponseError
from er_encounter_search.api.models import parseUserGameRow
from er_encounter_search.app_log import (
    LOG_FILE_NAME,
    describeError,
    describeErrorWithPlace,
    logStart,
    startLogging,
)
from er_encounter_search.config import ConfigError
from er_encounter_search.core.my_games_sync import MyNicknameNotFoundError
from er_encounter_search.store.db import SchemaVersionError
from fakes import loadFixture

PRIVATE = "秘密の名前"
logger = logging.getLogger("er_encounter_search.test")


@pytest.fixture
def log_path(tmp_path):
    startLogging(tmp_path)
    yield tmp_path / LOG_FILE_NAME
    startLogging(None)


def readLog(path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        # 値を入れないと決めた例外と SQLite の例外は、文も書く
        (ApiError("403: /v1/games/1"), "ApiError: 403: /v1/games/1"),
        (SchemaVersionError("版が新しい"), "SchemaVersionError: 版が新しい"),
        (sqlite3.OperationalError("disk I/O error"), "OperationalError: disk I/O error"),
        # ほかは種類だけ。名前、パス、応答の値が入っているかもしれない
        (KeyError(PRIVATE), "KeyError"),
        (ValueError(PRIVATE), "ValueError"),
        (MyNicknameNotFoundError(PRIVATE), "MyNicknameNotFoundError"),
        (ConfigError(f"C:/Users/{PRIVATE}/config.json"), "ConfigError"),
        (OSError(PRIVATE), "OSError"),
    ],
)
def testDescribeErrorWritesOnlySafeMessages(error, expected):
    assert describeError(error) == expected


def testOsErrorHasTheReasonButNotTheFileName():
    text = describeError(PermissionError(13, "Permission denied", f"C:/Users/{PRIVATE}/a.db"))
    assert text == "PermissionError: Permission denied(errno 13)"


def raiseChained():
    try:
        raise KeyError(PRIVATE)
    except KeyError as error:
        raise RuntimeError(f"{PRIVATE} を処理できません") from error


def testTracebackHasPlacesButNoMessagesOrFolders():
    with pytest.raises(RuntimeError) as caught:
        raiseChained()
    lines = describeErrorWithPlace(caught.value).splitlines()
    assert lines[0] == "  RuntimeError"
    assert "  元になったエラー: KeyError" in lines
    places = [line for line in lines if line.startswith("    ")]
    assert any(line.endswith(" raiseChained") for line in places)
    # テストはパッケージの外なので、ファイル名だけになる
    assert all(line.startswith("    test_app_log.py:") for line in places)


def testPackageFilesAreShownFromThePackageFolder():
    with pytest.raises(ApiResponseError) as caught:
        parseUserGameRow({})
    text = describeErrorWithPlace(caught.value)
    assert "    er_encounter_search/api/models.py:" in text
    assert "src" not in text


def testLoggedExceptionStaysSafeEvenAfterAnotherHandlerFormattedIt(log_path):
    # 標準の Formatter は、例外の文を record.exc_text に残す。それを使い回さないこと
    other = logging.StreamHandler(open(log_path.with_name("other.txt"), "w", encoding="utf-8"))
    package_logger = logging.getLogger("er_encounter_search")
    package_logger.handlers.insert(0, other)
    try:
        logger.error("失敗しました", exc_info=ValueError(PRIVATE))
    finally:
        package_logger.removeHandler(other)
        other.stream.close()
    assert PRIVATE in readLog(log_path.with_name("other.txt"))
    text = readLog(log_path)
    assert "ERROR test: 失敗しました\n  ValueError\n" in text
    assert PRIVATE not in text


def testStartLineHasVersionsForInvestigation(log_path):
    logStart("画面")
    text = readLog(log_path)
    assert "INFO app_log: 起動しました: 画面(ソース)、版 " in text
    assert f"SQLite {sqlite3.sqlite_version}" in text


def testFileIsClosedAfterEachLineAndCanBeMoved(log_path):
    logger.info("1件目")
    log_path.rename(log_path.with_name("moved.log"))
    logger.info("2件目")
    assert "1件目" not in readLog(log_path)
    assert "2件目" in readLog(log_path)


def testSizeIsLimited(log_path, monkeypatch):
    monkeypatch.setattr(app_log, "MAX_LOG_BYTES", 2000)
    startLogging(log_path.parent)
    for index in range(200):
        logger.info("偽の行 %04d", index)
    names = sorted(path.name for path in log_path.parent.iterdir())
    assert names == ["er_encounter.log", "er_encounter.log.1"]
    assert all(path.stat().st_size <= 2000 for path in log_path.parent.iterdir())
    assert "偽の行 0199" in readLog(log_path)


def testStoppingAndSwitchingTheFolder(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    startLogging(first)
    logger.info("最初")
    startLogging(second)
    logger.info("次")
    startLogging(None)
    logger.warning("書かれない")
    assert "次" not in readLog(first / LOG_FILE_NAME)
    assert readLog(second / LOG_FILE_NAME).count("\n") == 1


def testMissingFolderDoesNotStopTheAppNorMakeTheFolder(tmp_path, capsys):
    startLogging(tmp_path / "gone")
    try:
        logger.error("書けない")
    finally:
        startLogging(None)
    assert not (tmp_path / "gone").exists()
    assert capsys.readouterr().err == ""


def testParseErrorsNeverContainTheValue():
    # ApiResponseError の文はログにも書くので、どの項目が想定外でも、値を入れない
    row = loadFixture("user_games_page1.json")["userGames"][0]
    failed = 0
    for key in row:
        for value in (PRIVATE, [PRIVATE], {"name": PRIVATE}, f"2026-12-10 {PRIVATE}"):
            try:
                parseUserGameRow({**row, key: value}, with_own_stats=True)
            except ApiResponseError as error:
                failed += 1
                assert PRIVATE not in str(error)
    assert failed > 0
