"""ログ(保存先の er_encounter.log)。docs/PLAN.md 2.3節。

exe には端末がないので、不具合の報告を受けたときに原因をたどれるように残す。設定の write_log で
やめられる。

書かないもの: APIキー、ニックネーム(自分のものも)、userId、API の応答の値、フォルダのパス
(Windows のユーザー名が入るため)。利用者が、ログをそのまま人に渡せるようにするため。
- ログの文には、これらを入れない。件数、試合の番号、項目の名前、版などだけを書く。
- 例外の文には、何が入っているか分からないものがある。そのため、文まで書くのは、値を入れないと
  決めた例外(is_log_safe = True のクラス)と SQLite の例外だけにする。ほかの例外は、種類と、
  起きた場所(ファイル、行、関数)だけを書く。OS の例外は、エラー番号とその説明も書く。
- 例外を書くときは、exc_info か describeError() を使う。str(error) を文に入れない。

使い方: 各モジュールは logging.getLogger(__name__) に書く。startLogging() を呼ぶまでは、どこにも
出ない。書き込みに失敗しても(ディスクがいっぱい、フォルダがないなど)、アプリの動きは変えない。
"""

import logging
import sqlite3
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path, PurePath

from er_encounter_search import __version__

LOG_FILE_NAME = "er_encounter.log"
# これを超えたら、er_encounter.log.1 に名前を変えて、新しく書き始める(合わせて約2MBまで)
MAX_LOG_BYTES = 1_000_000
LOG_BACKUP_COUNT = 1
LOG_FILE_NAMES = (LOG_FILE_NAME, f"{LOG_FILE_NAME}.1")

PACKAGE_NAME = "er_encounter_search"
# 1つの例外について書く、起きた場所と、元になった例外の数の上限
MAX_FRAMES = 30
MAX_CHAINED_ERRORS = 5

logger = logging.getLogger(__name__)


def describeError(error: BaseException) -> str:
    """例外を、ログに書いてよい範囲の文にする(モジュールの説明を参照)。"""
    name = type(error).__name__
    if getattr(error, "is_log_safe", False) or isinstance(error, sqlite3.Error):
        return f"{name}: {error}"
    if isinstance(error, OSError) and error.errno is not None:
        code = f"errno {error.errno}"
        win_code = getattr(error, "winerror", None)
        if win_code is not None:
            code += f"、winerror {win_code}"
        return f"{name}: {error.strerror}({code})"
    return name


def _shortenPath(file_name: str) -> str:
    """ソースのファイル名から、フォルダのパスを除く。"""
    parts = PurePath(file_name).parts
    if PACKAGE_NAME in parts:
        last = len(parts) - 1 - parts[::-1].index(PACKAGE_NAME)
        return "/".join(parts[last:])
    return parts[-1] if parts else file_name


def describeErrorWithPlace(error: BaseException) -> str:
    """例外と、その元になった例外の、種類と起きた場所。"""
    lines: list[str] = []
    current: BaseException | None = error
    for _ in range(MAX_CHAINED_ERRORS):
        if current is None:
            break
        prefix = "元になったエラー: " if lines else ""
        lines.append(f"  {prefix}{describeError(current)}")
        frames = traceback.extract_tb(current.__traceback__)
        if len(frames) > MAX_FRAMES:
            lines.append(f"    (ほか {len(frames) - MAX_FRAMES} か所)")
        lines.extend(
            f"    {_shortenPath(frame.filename)}:{frame.lineno} {frame.name}"
            for frame in frames[-MAX_FRAMES:]
        )
        if current.__cause__ is not None:
            current = current.__cause__
        else:
            current = None if current.__suppress_context__ else current.__context__
    return "\n".join(lines)


class _LogFormatter(logging.Formatter):
    """1件を「日時 種類 モジュール: 文」にする。例外は、書いてよい範囲だけにする。

    標準の Formatter は、例外の文とソースの行をそのまま書くので、使わない。
    """

    def format(self, record: logging.LogRecord) -> str:
        time_text = self.formatTime(record, "%Y-%m-%d %H:%M:%S")
        module = record.name.removeprefix(PACKAGE_NAME + ".")
        text = f"{time_text} {record.levelname} {module}: {record.getMessage()}"
        error = record.exc_info[1] if record.exc_info else None
        if error is not None:
            text += "\n" + describeErrorWithPlace(error)
        return text


class _LogFileHandler(RotatingFileHandler):
    """1件書くたびにファイルを閉じる。

    開いたままだと、Windows では、別の画面か CLI も書いているときに、大きくなったファイルの名前を
    変えられない。保存先を変えるときに、ログを移すこともできない。書くのは1回の同期で数件なので、
    開き直す手間は問題にならない。
    """

    def __init__(self, path: Path):
        super().__init__(
            path,
            maxBytes=MAX_LOG_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        self.setFormatter(_LogFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    def handleError(self, record: logging.LogRecord) -> None:
        # 書けなくても、アプリの動きは変えない(標準の動きは、端末にエラーを出す)
        pass


def startLogging(folder: Path | None) -> None:
    """ログを folder に書く。None なら書かない。書き先を変えるときも、これを呼ぶ。"""
    package_logger = logging.getLogger(PACKAGE_NAME)
    for handler in list(package_logger.handlers):
        if isinstance(handler, _LogFileHandler):
            package_logger.removeHandler(handler)
            handler.close()
    if folder is not None:
        package_logger.setLevel(logging.INFO)
        package_logger.addHandler(_LogFileHandler(folder / LOG_FILE_NAME))


def logStart(kind: str) -> None:
    """起動したことと、不具合を調べるときに要る版を書く。kind は「画面」か、CLI のコマンド。"""
    if sys.platform == "win32":
        version = sys.getwindowsversion()
        os_text = f"Windows {version.major}.{version.minor}.{version.build}"
    else:
        os_text = sys.platform
    logger.info(
        "起動しました: %s(%s)、版 %s、Python %s、SQLite %s、%s",
        kind,
        "exe" if getattr(sys, "frozen", False) else "ソース",
        __version__,
        sys.version.split()[0],
        sqlite3.sqlite_version,
        os_text,
    )
