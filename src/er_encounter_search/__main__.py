"""CLI: python -m er_encounter_search <コマンド>

コマンド:
  config          設定の表示と変更(APIキーは値を表示せず、見つかった場所だけを表示する)
  account         自分のアカウントの一覧、追加、名前の変更、削除(API は呼ばない)
  sync-my-games   自分の試合一覧の新しい分だけを取得する(実際の API を呼ぶ)
                  同期のコマンドは、すべてのアカウントを順番に行う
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
from collections.abc import Callable, Sequence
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
from er_encounter_search.core.accounts import (
    AccountError,
    addAccount,
    adoptConfigNickname,
    listAccountInfos,
    listNamedAccounts,
    previewRemoval,
    removeAccount,
    renameAccount,
)
from er_encounter_search.core.data_deletion import (
    DeletionRange,
    DeletionRangeError,
    deleteData,
    previewDeletion,
)
from er_encounter_search.core.encounter_sync import (
    EncounterProgress,
    EncounterSyncResult,
)
from er_encounter_search.core.my_games_sync import (
    MyGamesProgress,
    MyGamesSyncResult,
    MyNicknameNotFoundError,
    syncMyGames,
)
from er_encounter_search.core.rank_records import RankOutcome
from er_encounter_search.core.search_local import searchPlayers
from er_encounter_search.core.sync_all import (
    NO_ACCOUNT_MESSAGE,
    AccountNotFound,
    AccountSyncStarted,
    GameNamesOutcome,
    NoAccountError,
    SeasonsFailed,
    SyncEvent,
    SyncStepStarted,
    describeSyncError,
    logStoppedError,
    syncAll,
)
from er_encounter_search.display import (
    ENCOUNTER_LEGEND_LINES,
    describeAccountRemoval,
    describeAccountRemoved,
    describeDeletionConfirmation,
    describeDeletionResult,
    describeDeletionTarget,
    describeStaleAccounts,
    formatAccountName,
    formatCharacter,
    formatDtm,
    formatLastSync,
    formatMode,
    formatParty,
    formatRank,
    formatRelation,
)
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.setting_items import SettingError, iterSettings
from er_encounter_search.store import account_repo, game_repo, name_repo, participant_repo
from er_encounter_search.store.account_repo import Account
from er_encounter_search.store.db import DbUpgradeError, SchemaVersionError, openDb
from er_encounter_search.store.participant_repo import EncounterDetail, PlayerSummary
from er_encounter_search.store.sync_lock import SyncLockedError, acquireSyncLock
from er_encounter_search.sync_text import (
    accountNotFoundLines,
    accountStartedLines,
    detailProgressLines,
    detailResultLines,
    gameNamesLines,
    myGamesProgressLines,
    myGamesResultLines,
    rankLines,
    seasonsFailedLines,
    stepLines,
)
from er_encounter_search.text_table import formatTable
from er_encounter_search.time_util import nowDatetime

EXIT_OK = 0
EXIT_API_ERROR = 1
EXIT_CONFIG_ERROR = 2
# 別の画面か CLI が同期している
EXIT_SYNC_LOCKED = 3
EXIT_INTERRUPTED = 130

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


def openUserDb(config: AppConfig, *, lock_held: bool = False) -> sqlite3.Connection:
    """今の保存先の DB を開く。設定ファイルに前の版の自分の名前があれば、アカウントに移す。"""
    conn = openDb(getDbPath(), lock_held=lock_held)
    try:
        adoptConfigNickname(conn, config, getConfigPath())
    except BaseException:
        conn.close()
        raise
    return conn


def runAccount(args: argparse.Namespace) -> int:
    """自分のアカウントの一覧と、追加、名前の変更、削除(core/accounts.py)。"""
    config = loadCliConfig()

    def findAccountId(conn: sqlite3.Connection, nickname: str) -> int:
        for account in account_repo.listAccounts(conn):
            if account.nickname == nickname:
                return account.account_id
        raise AccountError(f"「{nickname}」は一覧にありません")

    if args.remove is not None and args.yes:
        # 同期と同時には消さない(データの削除と同じ)
        with acquireSyncLock(getDbPath()):
            conn = openUserDb(config, lock_held=True)
            try:
                removal = removeAccount(conn, findAccountId(conn, args.remove), nowDatetime())
            finally:
                conn.close()
        print(describeAccountRemoved(removal))
        return EXIT_OK

    conn = openUserDb(config)
    try:
        if args.remove is not None:
            removal = previewRemoval(conn, findAccountId(conn, args.remove), nowDatetime())
            print(describeAccountRemoval(removal))
            print("削除するには、--yes を付けてもう一度実行してください")
            return EXIT_OK
        if args.add is not None:
            addAccount(conn, args.add)
        elif args.rename is not None:
            old_name, new_name = args.rename
            renameAccount(conn, findAccountId(conn, old_name), new_name)
        rows = [
            [
                formatAccountName(info.account.nickname),
                str(info.game_count),
                formatLastSync(info.account.last_sync_at),
            ]
            for info in listAccountInfos(conn)
        ]
        if not rows:
            print(NO_ACCOUNT_MESSAGE)
            return EXIT_OK
        for line in formatTable(["ニックネーム", "試合", "最終同期"], rows, {1}):
            print(line)
    finally:
        conn.close()
    return EXIT_OK


def runSyncMyGames(args: argparse.Namespace) -> int:
    config = loadCliConfig()
    db_path = getDbPath()
    not_found: MyNicknameNotFoundError | None = None
    # 画面や別の CLI と同時に同期しない(合わせて毎秒の上限を超えないように)
    with acquireSyncLock(db_path):
        conn = openUserDb(config, lock_held=True)
        try:
            accounts = listNamedAccounts(conn)
            if not accounts:
                raise NoAccountError(NO_ACCOUNT_MESSAGE)
            key = resolveApiKey(config)
            print(f"APIキー: {key.source}")
            client = createClient(key.value, config.rate_per_sec)
            # 差分だけを読む(削除した範囲は取り直さない)。全体を読み直すのは sync
            print_event = makeSyncPrinter(conn, config.rate_per_sec)
            for index, account in enumerate(accounts, start=1):
                nickname = account.nickname or ""
                print_event(AccountSyncStarted(index, len(accounts), account.account_id, nickname))
                try:
                    print_event(syncMyGames(client, conn, account, on_progress=print_event))
                except MyNicknameNotFoundError as error:
                    not_found = error
                    if len(accounts) > 1:
                        print_event(AccountNotFound(nickname))
        finally:
            conn.close()
    if not_found is not None:
        raise not_found
    return EXIT_OK


def runSync(args: argparse.Namespace) -> int:
    """方式A の sync(全体)と update(差分): 名前の確認、自分の試合一覧の同期、
    試合詳細の取得を続けて行う。args.full で、自分の試合一覧の読み方を選ぶ。

    手順は GUI と共通(core/sync_all.py)。ここでは進捗を端末に表示するだけ。
    中断は Ctrl+C(KeyboardInterrupt)で行う。名前が見つからないアカウントがあれば、残りを
    続けたうえで、終了コードを EXIT_API_ERROR にする。
    """
    config = loadCliConfig()
    db_path = getDbPath()
    # 画面や別の CLI と同時に同期しない(合わせて毎秒の上限を超えないように)
    with acquireSyncLock(db_path):
        conn = openUserDb(config, lock_held=True)
        try:
            if not listNamedAccounts(conn):
                raise NoAccountError(NO_ACCOUNT_MESSAGE)
            key = resolveApiKey(config)
            print(f"APIキー: {key.source}")
            result = syncAll(
                createClient(key.value, config.rate_per_sec),
                conn,
                target_modes=config.target_modes,
                full=args.full,
                session_factory=createDownloadSession,
                on_event=makeSyncPrinter(conn, config.rate_per_sec),
            )
        finally:
            conn.close()
    return EXIT_API_ERROR if result.missing else EXIT_OK


def makeSyncPrinter(conn: sqlite3.Connection, rate_per_sec: float) -> Callable[[SyncEvent], None]:
    """同期の進捗と結果を端末に表示する関数を作る。文は sync_text.py で作る。"""
    current: AccountSyncStarted | None = None

    def countSavedGames() -> int:
        if current is None:
            return 0
        return game_repo.countMyGames(conn, account_id=current.account_id)

    def eventLines(event: SyncEvent) -> list[str]:
        nonlocal current
        match event:
            case AccountSyncStarted():
                current = event
                return accountStartedLines(event)
            case AccountNotFound():
                return accountNotFoundLines(event)
            case SyncStepStarted():
                return stepLines(event)
            case GameNamesOutcome():
                return gameNamesLines(event)
            case SeasonsFailed():
                return seasonsFailedLines(event)
            case MyGamesProgress():
                return myGamesProgressLines(event)
            case MyGamesSyncResult():
                return myGamesResultLines(event, saved_games=countSavedGames())
            case RankOutcome():
                return rankLines(event)
            case EncounterProgress():
                return detailProgressLines(event, rate_per_sec)
            case EncounterSyncResult():
                saved_participants = participant_repo.countEncounters(conn)
                return detailResultLines(event, saved_participants=saved_participants)

    def printEvent(event: SyncEvent) -> None:
        for line in eventLines(event):
            print(line)

    return printEvent


def formatSummaryTable(summaries: list[PlayerSummary]) -> list[str]:
    rows = [
        [s.nickname, str(s.ally_count), str(s.enemy_count), formatDtm(s.last_met)]
        for s in summaries
    ]
    return formatTable(["ニックネーム", "味方", "敵", "最後に会った日時"], rows, {1, 2})


def formatEncounterTable(details: list[EncounterDetail], accounts: Sequence[Account]) -> list[str]:
    """同じだった試合の表。アカウントが2つ以上あれば、どのアカウントの試合かも出す。"""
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
    if len(accounts) > 1:
        names = {account.account_id: formatAccountName(account.nickname) for account in accounts}
        headers = ["アカウント", *headers]
        rows = [
            [names.get(detail.account_id, ""), *row]
            for detail, row in zip(details, rows, strict=True)
        ]
    return formatTable(headers, rows, set())


def printStaleSyncWarning(accounts: Sequence[Account]) -> None:
    """最終同期から80日を超えたアカウントがあれば、同期を促す(PLAN.md 3章)。"""
    message = describeStaleAccounts(accounts, nowDatetime())
    if message is not None:
        print(f"注意: {message}(python -m er_encounter_search update)")
        oldest = min(
            (account.last_sync_at for account in accounts if account.last_sync_at is not None),
            key=datetime.fromisoformat,
        )
        print(f"  最終同期: {formatDtm(oldest)}")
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

    conn = openUserDb(config)
    try:
        if participant_repo.countEncounters(conn) == 0:
            print(no_data_message)
            return EXIT_OK
        accounts = account_repo.listAccounts(conn)
        printStaleSyncWarning(accounts)
        # 続きがあるかを知るため、1人多く取得する
        found = searchPlayers(
            conn,
            args.query,
            account_id=None,
            exclude_bots=exclude_bots,
            limit=args.limit + 1,
        )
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
                    conn, summary.nickname, account_id=None, exclude_bots=exclude_bots
                )
                print()
                print(f"{summary.nickname} と同じだった試合({len(details)} 件、新しい順)")
                for line in formatEncounterTable(details, accounts):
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
    config = loadCliConfig()
    db_path = getDbPath()
    if not db_path.exists():
        # 空の DB を作らない
        print("削除するデータがありません")
        return EXIT_OK

    if not args.yes:
        conn = openUserDb(config)
        try:
            summary = previewDeletion(conn, deletion_range, nowDatetime())
        finally:
            conn.close()
        if summary.is_empty:
            print(f"対象: {describeDeletionTarget(summary)}。削除する試合はありません")
            return EXIT_OK
        print(describeDeletionConfirmation(summary))
        print("削除するには、--yes を付けてもう一度実行してください")
        return EXIT_OK

    # 同期と同時には消さない(同期中の試合を消したり、消した直後に書き戻されたりしないように)
    with acquireSyncLock(db_path):
        conn = openUserDb(config, lock_held=True)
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

    account_parser = subparsers.add_parser(
        "account", help="自分のアカウントの一覧、追加、名前の変更、削除(何も付けなければ一覧)"
    )
    account_action = account_parser.add_mutually_exclusive_group()
    account_action.add_argument("--add", metavar="NAME", help="アカウントを追加する")
    account_action.add_argument(
        "--rename",
        nargs=2,
        metavar=("OLD", "NEW"),
        help="ゲーム内で名前を変えたときに、一覧の名前も変える",
    )
    account_action.add_argument(
        "--remove",
        metavar="NAME",
        help="アカウントと、その試合を削除する(--yes がなければ、対象を数えるだけ)",
    )
    account_parser.add_argument("--yes", action="store_true", help="--remove で、すぐに削除する")
    account_parser.set_defaults(handler=runAccount)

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
    except (
        ConfigError,
        ApiKeyNotFoundError,
        NoAccountError,
        AccountError,
        SchemaVersionError,
        DbUpgradeError,
    ) as error:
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
