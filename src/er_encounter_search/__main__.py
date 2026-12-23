"""CLI: python -m er_encounter_search <コマンド>

コマンド:
  config          設定の表示と変更(APIキーは値を表示せず、見つかった場所だけを表示する)
  sync-my-games   自分の試合一覧の新しい分だけを取得する(実際の API を呼ぶ)
  update          方式A: 最新の情報を取得する(画面の「最新の情報を取得」)。名前の確認、
                  自分の試合一覧の新しい分の取得、試合詳細からの参加者の保存(実際の API を呼ぶ)。
                  削除した範囲の試合は取り直さない
  sync            方式A: 同期する(画面の「同期」)。update と同じ手順で、自分の試合一覧は直近90日分を
                  すべて読み直す。削除した範囲の試合も取り直す(実際の API を呼ぶ)
  search          方式A: 保存した参加者をニックネームの一部で検索する(API は呼ばない)
  delete-data     方式A: N 日より前、またはすべての試合と、その参加者を削除する(API は呼ばない)
  gui             方式A: 画面を開く(検索と同期)
"""

import argparse
import sqlite3
import sys
from collections.abc import Callable
from datetime import datetime

import requests

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiError
from er_encounter_search.api.rate_limiter import TokenBucket
from er_encounter_search.app_log import logStart, startLogging
from er_encounter_search.config import (
    ApiKeyNotFoundError,
    AppConfig,
    ConfigError,
    describeApiKeyStatus,
    getConfigPath,
    getDataDir,
    getDbPath,
    loadConfig,
    resolveApiKey,
    saveConfig,
)
from er_encounter_search.core.data_deletion import (
    DeletionRange,
    DeletionRangeError,
    deleteData,
    previewDeletion,
)
from er_encounter_search.core.encounter_sync import (
    DETAIL_MAX_ATTEMPTS,
    EncounterProgress,
    EncounterSyncResult,
)
from er_encounter_search.core.my_games_sync import (
    MyGamesProgress,
    MyGamesSyncResult,
    MyNicknameNotFoundError,
    syncMyGames,
)
from er_encounter_search.core.search_local import searchPlayers
from er_encounter_search.core.sync_all import (
    NICKNAME_MISSING_MESSAGE,
    GameNamesOutcome,
    SyncEvent,
    SyncStepStarted,
    describeSyncError,
    describeUnreadable,
    logStoppedError,
    syncAll,
)
from er_encounter_search.display import (
    ENCOUNTER_LEGEND_LINES,
    describeDeletionConfirmation,
    describeDeletionResult,
    describeDeletionTarget,
    describeStaleSync,
    formatCharacter,
    formatDtm,
    formatDuration,
    formatMode,
    formatParty,
    formatRank,
    formatRelation,
)
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.setting_items import SettingError, iterSettings
from er_encounter_search.store import game_repo, meta_repo, name_repo, participant_repo
from er_encounter_search.store.db import SchemaVersionError, openDb
from er_encounter_search.store.participant_repo import EncounterDetail, PlayerSummary
from er_encounter_search.store.sync_lock import SyncLockedError, acquireSyncLock
from er_encounter_search.text_table import formatTable
from er_encounter_search.time_util import nowDatetime

EXIT_OK = 0
EXIT_API_ERROR = 1
EXIT_CONFIG_ERROR = 2
# 別の画面か CLI が同期している
EXIT_SYNC_LOCKED = 3
EXIT_INTERRUPTED = 130

# 試合詳細の進捗を表示する間隔(件数)
DETAIL_PROGRESS_INTERVAL = 10
# search で表示する人数の既定値
DEFAULT_SEARCH_LIMIT = 20


def createClient(api_key: str, rate_per_sec: float) -> ErApiClient:
    """API クライアントを作る。テストでは偽のサーバーにつながるものに差し替える。"""
    return ErApiClient(api_key, TokenBucket(rate_per_sec=rate_per_sec))


def createDownloadSession() -> requests.Session:
    """言語データのダウンロード用のセッションを作る(APIキーは持たせない)。テストでは差し替える。"""
    return requests.Session()


def loadCliConfig() -> AppConfig:
    """設定を読む。不正な項目を既定値にしたら、そのことを端末に出す。"""
    config = loadConfig(getConfigPath())
    for problem in config.problems:
        print(f"注意: {problem}", file=sys.stderr)
    return config


def runConfig(args: argparse.Namespace) -> int:
    data_dir = getDataDir()
    config_path = getConfigPath(data_dir)
    config = loadCliConfig()
    changed = False
    for name, item in iterSettings(config):
        text = getattr(args, name, None)
        if text is None:
            continue
        try:
            setattr(config, name, item.fromCli(text))
        except SettingError as error:
            print(f"{name} は{error}", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        changed = True
    if changed:
        saveConfig(config, config_path)
        print(f"設定を保存しました: {config_path}")

    print(f"保存先      : {data_dir}(画面の「設定」で変えられます)")
    print(f"設定ファイル: {config_path}")
    for name, item in iterSettings(config):
        print(f"  {name:<12}: {item.describe(getattr(config, name))}({item.label})")
    print(f"  DB          : {getDbPath(data_dir)}")
    print(f"  APIキー     : {describeApiKeyStatus(config)}")
    return EXIT_OK


def loadSyncConfig() -> tuple[AppConfig, str] | None:
    """同期に必要な設定と、自分のニックネームを読む。未設定なら、案内を出して None を返す。"""
    config = loadCliConfig()
    if not config.my_nickname:
        print(NICKNAME_MISSING_MESSAGE, file=sys.stderr)
        return None
    return config, config.my_nickname


def printMyGamesProgress(progress: MyGamesProgress) -> None:
    filled = f"、成績を埋めた試合 {progress.stats_filled} 件" if progress.stats_filled else ""
    print(
        f"  {progress.pages_read} ページ目まで読みました"
        f"(試合 {progress.rows_read} 件、新規 {progress.new_count} 件{filled})"
    )


def printMyGamesResult(conn: sqlite3.Connection, result: MyGamesSyncResult) -> None:
    print(
        f"自分の試合一覧: 新規 {len(result.new_game_ids)} 件、"
        f"保存済みの合計 {game_repo.countMyGames(conn)} 件"
    )
    if result.restored_count:
        print(f"  削除した範囲の試合 {result.restored_count} 件を取り直しました(新規に含みます)")
    if result.stats_filled:
        print(f"  すでにある試合 {result.stats_filled} 件に、自分の成績を埋めました")
    printUnreadable(result.unreadable_count, 0)
    if not result.backfill_done:
        print("試合一覧をまだ最後まで読めていません。もう一度実行してください")


def printUnreadable(games: int, participants: int) -> None:
    message = describeUnreadable(games, participants)
    if message is not None:
        print(f"  {message}")


def printDetailProgress(progress: EncounterProgress, rate_per_sec: float) -> None:
    if progress.done == 1:
        estimate = formatDuration(progress.total / rate_per_sec)
        print(f"  対象 {progress.total} 件({estimate})。Ctrl+C で中断できます")
    if progress.done % DETAIL_PROGRESS_INTERVAL == 0 or progress.done == progress.total:
        remaining = (progress.total - progress.done) / rate_per_sec
        suffix = f"、残り{formatDuration(remaining)}" if remaining > 0 else ""
        print(f"  {progress.done} / {progress.total} 件{suffix}")


def printEncounterResult(conn: sqlite3.Connection, result: EncounterSyncResult) -> None:
    if result.total == 0:
        print("  新しく取得する試合詳細はありません")
    print(
        f"試合詳細: 確定 {result.completed} 件、保留 {result.pending} 件、"
        f"失敗 {result.failed} 件。"
        f"保存済みの参加者は延べ {participant_repo.countEncounters(conn)} 人"
    )
    if result.pending:
        print("  保留は進行中の試合です。次回の同期で取り直します")
    if result.failed:
        print(
            "  失敗した試合は、次回以降の同期で取り直します"
            f"({DETAIL_MAX_ATTEMPTS}回失敗したものは、sync のときだけ取り直します)"
        )
    printUnreadable(0, result.unreadable_count)


def runSyncMyGames(args: argparse.Namespace) -> int:
    loaded = loadSyncConfig()
    if loaded is None:
        return EXIT_CONFIG_ERROR
    config, my_nickname = loaded
    key = resolveApiKey(config)
    print(f"APIキー: {key.source}")

    client = createClient(key.value, config.rate_per_sec)
    db_path = getDbPath()
    # 画面や別の CLI と同時に同期しない(合わせて毎秒の上限を超えないように)
    with acquireSyncLock(db_path):
        conn = openDb(db_path)
        try:
            # 差分だけを読む(削除した範囲は取り直さない)。全体を読み直すのは sync
            result = syncMyGames(client, conn, my_nickname, on_progress=printMyGamesProgress)
            printMyGamesResult(conn, result)
        finally:
            conn.close()
    return EXIT_OK


def runSync(args: argparse.Namespace) -> int:
    """方式A の sync(全体)と update(差分): 名前の確認、自分の試合一覧の同期、
    試合詳細の取得を続けて行う。args.full で、自分の試合一覧の読み方を選ぶ。

    手順は GUI と共通(core/sync_all.py)。ここでは進捗を端末に表示するだけ。
    中断は Ctrl+C(KeyboardInterrupt)で行う。
    """
    loaded = loadSyncConfig()
    if loaded is None:
        return EXIT_CONFIG_ERROR
    config, my_nickname = loaded
    key = resolveApiKey(config)
    print(f"APIキー: {key.source}")

    client = createClient(key.value, config.rate_per_sec)
    db_path = getDbPath()
    # 画面や別の CLI と同時に同期しない(合わせて毎秒の上限を超えないように)
    with acquireSyncLock(db_path):
        conn = openDb(db_path)
        try:
            syncAll(
                client,
                conn,
                my_nickname=my_nickname,
                target_modes=config.target_modes,
                full=args.full,
                session_factory=createDownloadSession,
                on_event=makeSyncPrinter(conn, config.rate_per_sec),
            )
        finally:
            conn.close()
    return EXIT_OK


def makeSyncPrinter(conn: sqlite3.Connection, rate_per_sec: float) -> Callable[[SyncEvent], None]:
    """同期の進捗を端末に表示する関数を作る。"""

    def printEvent(event: SyncEvent) -> None:
        match event:
            case SyncStepStarted():
                print(f"[{event.index}/{event.total}] {event.title}")
            case GameNamesOutcome():
                # 失敗は警告として、手順の中の行と同じく字下げする
                print(f"  {event.describe()}" if event.has_warning else event.describe())
            case MyGamesProgress():
                printMyGamesProgress(event)
            case MyGamesSyncResult():
                printMyGamesResult(conn, event)
            case EncounterProgress():
                printDetailProgress(event, rate_per_sec)
            case EncounterSyncResult():
                printEncounterResult(conn, event)

    return printEvent


def formatSummaryTable(summaries: list[PlayerSummary]) -> list[str]:
    rows = [
        [s.nickname, str(s.ally_count), str(s.enemy_count), formatDtm(s.last_met)]
        for s in summaries
    ]
    return formatTable(["ニックネーム", "味方", "敵", "最後に会った日時"], rows, {1, 2})


def formatEncounterTable(details: list[EncounterDetail]) -> list[str]:
    rows = [
        [
            formatDtm(d.start_dtm),
            formatMode(d.matching_mode),
            formatRelation(d.relation),
            formatCharacter(d.character_name, d.character_num),
            formatRank(d.game_rank),
            formatRank(d.my_game_rank),
            formatParty(d.pre_made),
        ]
        for d in details
    ]
    # 「相手の」は、味方の行では対戦相手と読めてしまうので付けない。凡例で説明する
    headers = [
        "日時",
        "モード",
        "関係",
        "キャラ",
        "順位",
        "自分の順位",
        "参加形態",
    ]
    return formatTable(headers, rows, set())


def printStaleSyncWarning(conn: sqlite3.Connection) -> None:
    """最終同期から80日を超えていれば、同期を促す(PLAN.md 3章)。"""
    last_sync_at = meta_repo.getMeta(conn, meta_repo.META_LAST_SYNC_AT)
    if last_sync_at is None:
        return
    message = describeStaleSync(datetime.fromisoformat(last_sync_at), nowDatetime())
    if message is not None:
        print(f"注意: {message}(python -m er_encounter_search update)")
        print(f"  最終同期: {formatDtm(last_sync_at)}")
        print()


def runSearch(args: argparse.Namespace) -> int:
    """方式A のローカル検索(PLAN.md 4.3節)。API は呼ばない。"""
    if args.limit <= 0:
        print("--limit は1以上にしてください", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    config = loadCliConfig()
    exclude_bots = config.exclude_bots and not args.include_bots
    db_path = getDbPath()
    no_data_message = (
        "参加者のデータがありません。先に python -m er_encounter_search sync を実行してください"
    )
    if not db_path.exists():
        print(no_data_message)
        return EXIT_OK

    conn = openDb(db_path)
    try:
        if participant_repo.countEncounters(conn) == 0:
            print(no_data_message)
            return EXIT_OK
        printStaleSyncWarning(conn)
        # 続きがあるかを知るため、1人多く取得する
        found = searchPlayers(conn, args.query, exclude_bots=exclude_bots, limit=args.limit + 1)
        has_more = len(found) > args.limit
        summaries = found[: args.limit]
        bot_note = "bot を除いています" if exclude_bots else "bot を含めています"
        if not summaries:
            print(f"{args.query!r} に一致する人は見つかりませんでした({bot_note})")
            return EXIT_OK

        print(f"{len(summaries)} 人見つかりました({bot_note}。完全一致の名前が先頭)")
        for line in formatSummaryTable(summaries):
            print(f"  {line}")
        if has_more:
            print(f"  上位 {args.limit} 人だけを表示しています。--limit で増やせます")

        # 1人だけ見つかったとき、または --games のときは、試合の一覧も表示する
        if args.games or (len(summaries) == 1 and not has_more):
            for summary in summaries:
                details = participant_repo.listEncounters(
                    conn, summary.nickname, exclude_bots=exclude_bots
                )
                print()
                print(f"{summary.nickname} と同じだった試合({len(details)} 件、新しい順)")
                for line in formatEncounterTable(details):
                    print(f"  {line}")
            # 凡例は、何人分の一覧を出しても最後に1回だけ出す
            print()
            for line in ENCOUNTER_LEGEND_LINES:
                print(f"  {line}")
            if name_repo.countCharacterNames(conn) == 0:
                print(
                    "  キャラクター名をまだ取得していないので、番号で表示しています。"
                    "sync を実行すると名前を取得します"
                )
    finally:
        conn.close()
    return EXIT_OK


def runDeleteData(args: argparse.Namespace) -> int:
    """方式A のデータの削除(core/data_deletion.py)。--yes がなければ、対象を数えるだけ。"""
    try:
        deletion_range = DeletionRange(None if args.all else args.older_than_days)
    except DeletionRangeError as error:
        print(error, file=sys.stderr)
        return EXIT_CONFIG_ERROR
    # 以前の db_path が書いてあれば、別の DB を消さないように止める
    loadCliConfig()
    db_path = getDbPath()
    if not db_path.exists():
        # 空の DB を作らない
        print("削除するデータがありません")
        return EXIT_OK

    if not args.yes:
        conn = openDb(db_path)
        try:
            summary = previewDeletion(conn, deletion_range, nowDatetime())
        finally:
            conn.close()
        if summary.game_count == 0:
            print(f"対象: {describeDeletionTarget(summary)}。削除する試合はありません")
            return EXIT_OK
        print(describeDeletionConfirmation(summary))
        print("削除するには、--yes を付けてもう一度実行してください")
        return EXIT_OK

    # 同期と同時には消さない(同期中の試合を消したり、消した直後に書き戻されたりしないように)
    with acquireSyncLock(db_path):
        conn = openDb(db_path)
        try:
            summary = deleteData(conn, deletion_range, nowDatetime())
        finally:
            conn.close()
    print(describeDeletionResult(summary))
    return EXIT_OK


def buildParser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m er_encounter_search")
    subparsers = parser.add_subparsers(dest="command", required=True)

    config_parser = subparsers.add_parser("config", help="設定の表示と変更")
    for name, item in iterSettings(AppConfig):
        if item.cli_help is not None:
            config_parser.add_argument(
                "--" + name.replace("_", "-"), choices=item.cliChoices(), help=item.cli_help
            )
    config_parser.set_defaults(handler=runConfig)

    sync_my_games_parser = subparsers.add_parser(
        "sync-my-games", help="自分の試合一覧の新しい分だけを取得する"
    )
    sync_my_games_parser.set_defaults(handler=runSyncMyGames, writes_log=True)

    update_parser = subparsers.add_parser(
        "update",
        help="最新の情報を取得する。新しい試合の参加者を保存する(方式A。削除した範囲は取り直さない)",
    )
    update_parser.set_defaults(handler=runSync, full=False, writes_log=True)

    sync_parser = subparsers.add_parser(
        "sync",
        help=(
            f"同期する。直近{API_HISTORY_DAYS}日分の試合を読み直し、参加者を保存する"
            "(方式A。削除した範囲も取り直す)"
        ),
    )
    sync_parser.set_defaults(handler=runSync, full=True, writes_log=True)

    search_parser = subparsers.add_parser(
        "search",
        help="保存した参加者をニックネームの一部で検索する(方式A。API は呼ばない)",
        # 凡例の改行と字下げを保つため、整形しないフォーマッタにする
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="試合の一覧の" + "\n".join(ENCOUNTER_LEGEND_LINES),
    )
    search_parser.add_argument(
        "query", help="ニックネームの一部(全角と半角、大文字と小文字は区別しない)"
    )
    search_parser.add_argument(
        "--limit", type=int, default=DEFAULT_SEARCH_LIMIT, help="表示する人数(既定 20)"
    )
    search_parser.add_argument(
        "--games", action="store_true", help="表示した全員について、同じだった試合の一覧も出す"
    )
    search_parser.add_argument(
        "--include-bots", action="store_true", help="設定に関係なく、この検索では bot も含める"
    )
    search_parser.set_defaults(handler=runSearch)

    delete_parser = subparsers.add_parser(
        "delete-data",
        help="試合とその参加者を削除する(方式A。--yes がなければ、対象を数えるだけ)",
    )
    delete_range = delete_parser.add_mutually_exclusive_group(required=True)
    delete_range.add_argument(
        "--older-than-days", type=int, metavar="N", help="N 日より前に始まった試合を削除する"
    )
    delete_range.add_argument("--all", action="store_true", help="すべての試合を削除する")
    delete_parser.add_argument("--yes", action="store_true", help="確認せずに削除する")
    delete_parser.set_defaults(handler=runDeleteData, writes_log=True)

    gui_parser = subparsers.add_parser("gui", help="画面を開く(方式A の検索と同期)")
    gui_parser.set_defaults(handler=runGui)
    return parser


def runGui(args: argparse.Namespace) -> int:
    # tkinter は画面を開くときだけ読み込む(ほかのコマンドでは使わないため)
    from er_encounter_search.gui import app as gui_app

    return gui_app.main()


def startCliLogging(command: str) -> None:
    """データを変えるコマンドで、画面と同じログに書き始める。"""
    try:
        data_dir = getDataDir()
        config = loadConfig(getConfigPath(data_dir))
    except ConfigError:
        # このあとコマンドも同じエラーで止まり、端末に出す
        return
    if config.write_log:
        startLogging(data_dir)
        logStart(f"CLI {command}")


def main(argv: list[str] | None = None) -> int:
    args = buildParser().parse_args(argv)
    if getattr(args, "writes_log", False):
        startCliLogging(args.command)
    try:
        return runCommand(args)
    finally:
        startLogging(None)


def runCommand(args: argparse.Namespace) -> int:
    """コマンドを実行し、エラーを端末に出す文と終了コードに直す。"""
    try:
        return args.handler(args)
    except (ConfigError, ApiKeyNotFoundError, SchemaVersionError) as error:
        logStoppedError(error)
        print(describeSyncError(error), file=sys.stderr)
        return EXIT_CONFIG_ERROR
    except (MyNicknameNotFoundError, ApiError) as error:
        logStoppedError(error)
        # 文面は GUI と共通(core/sync_all.py)
        print(describeSyncError(error), file=sys.stderr)
        return EXIT_API_ERROR
    except SyncLockedError as error:
        print(describeSyncError(error), file=sys.stderr)
        return EXIT_SYNC_LOCKED
    except KeyboardInterrupt:
        print("中断しました。保存済みの分は残っています。もう一度実行すると続きから取得します")
        return EXIT_INTERRUPTED
    except Exception as error:
        # 想定外のエラー。端末には、これまでどおりトレースバックを出す
        logStoppedError(error)
        raise


if __name__ == "__main__":
    sys.exit(main())
