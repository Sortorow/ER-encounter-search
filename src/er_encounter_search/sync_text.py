"""同期の進み具合と結果を伝える文(CLI と GUI で共通)。docs/PLAN_REFACTORING.md の R4-2。

同じことを伝えるときも、端末と画面では出し方が違う。
- 端末(…Lines): 手順ごとに行を足していく。前の行は残るので、手順の結果はその場で出す。
- 画面(…Status): 状態の欄を書き換えていく。前の文は消えるので、結果は最後にまとめて出す。
両方に出す言い回しは、1つの関数か定数にして、ここで共有する。

次の文は、ログにも書くか、同期のほかでも使うので、core/sync_all.py に置いている。
- エラー(describeSyncError)、読めなかった行(describeUnreadable)、名前の結果
  (GameNamesOutcome.describe)、端末に出す手順の見出し(SyncStepStarted.title)
"""

from collections.abc import Sequence

from er_encounter_search.core.encounter_sync import (
    DETAIL_MAX_ATTEMPTS,
    EncounterProgress,
    EncounterSyncResult,
)
from er_encounter_search.core.game_names import NAMES_UPDATED
from er_encounter_search.core.my_games_sync import MyGamesProgress, MyGamesSyncResult
from er_encounter_search.core.rank_records import RANK_FAILED, RankOutcome
from er_encounter_search.core.sync_all import (
    STEP_COUNT,
    STEP_ENCOUNTERS,
    STEP_GAME_NAMES,
    STEP_MY_GAMES,
    AccountNotFound,
    AccountSyncStarted,
    GameNamesOutcome,
    SeasonsFailed,
    SyncAllResult,
    SyncStepStarted,
    describeUnreadable,
)
from er_encounter_search.display import formatDuration
from er_encounter_search.domain import API_HISTORY_DAYS

# 端末に、試合詳細の進捗を出す間隔(件数)
DETAIL_PROGRESS_INTERVAL = 10

# ---- 端末と画面の両方に出す言い回し ----

NO_DETAILS_TEXT = "新しく取得する試合詳細はありません"
PENDING_TEXT = "保留は進行中の試合です。次回の同期で取り直します"


def _accountLabel(account: AccountSyncStarted) -> str:
    """どのアカウントかを表す文。アカウントが1つだけなら空(今までと同じ文にする)。"""
    if account.total == 1:
        return ""
    return f"{account.nickname}({account.index} / {account.total})"


def _pagesRead(progress: MyGamesProgress) -> str:
    return f"{progress.pages_read} ページ目まで読みました"


def _newGames(progress: MyGamesProgress) -> str:
    """読んでいる途中の、新しい試合の数。成績を埋めた試合があれば、その数も続ける。"""
    filled = f"、成績を埋めた試合 {progress.stats_filled} 件" if progress.stats_filled else ""
    return f"新規 {progress.new_count} 件{filled}"


def _detailsDone(progress: EncounterProgress, rate_per_sec: float) -> str:
    """終わった試合詳細の数と、残りの時間の目安。"""
    remaining = (progress.total - progress.done) / rate_per_sec
    suffix = f"、残り{formatDuration(remaining)}" if remaining > 0 else ""
    return f"{progress.done} / {progress.total} 件{suffix}"


def _detailCounts(result: EncounterSyncResult) -> str:
    return (
        f"試合詳細: 確定 {result.completed} 件、保留 {result.pending} 件、失敗 {result.failed} 件"
    )


# ---- 端末(CLI) ----


def stepLines(step: SyncStepStarted) -> list[str]:
    return [f"[{step.index}/{step.total}] {step.title}"]


def gameNamesLines(outcome: GameNamesOutcome) -> list[str]:
    # 失敗は警告として、手順の中の行と同じく字下げする
    return [f"  {outcome.describe()}" if outcome.has_warning else outcome.describe()]


def seasonsFailedLines(event: SeasonsFailed) -> list[str]:
    return [f"  {event.describe()}"]


def rankLines(outcome: RankOutcome) -> list[str]:
    return [f"  {outcome.describe()}"]


def accountStartedLines(account: AccountSyncStarted) -> list[str]:
    label = _accountLabel(account)
    return [f"  {label}"] if label else []


def accountNotFoundLines(event: AccountNotFound) -> list[str]:
    return [
        f"  「{event.nickname}」が見つかりません。残りのアカウントを続けます"
        "(名前を変えたときは、account --rename で直してください)"
    ]


def myGamesProgressLines(progress: MyGamesProgress) -> list[str]:
    return [f"  {_pagesRead(progress)}(試合 {progress.rows_read} 件、{_newGames(progress)})"]


def myGamesResultLines(result: MyGamesSyncResult, *, saved_games: int) -> list[str]:
    """自分の試合一覧の結果。saved_games は、保存済みの試合の合計。"""
    lines = [f"自分の試合一覧: 新規 {len(result.new_game_ids)} 件、保存済みの合計 {saved_games} 件"]
    if result.restored_count:
        lines.append(
            f"  削除した範囲の試合 {result.restored_count} 件を取り直しました(新規に含みます)"
        )
    if result.stats_filled:
        lines.append(f"  すでにある試合 {result.stats_filled} 件に、自分の成績を埋めました")
    lines += _unreadableLines(result.unreadable_count, 0)
    if not result.backfill_done:
        lines.append("試合一覧をまだ最後まで読めていません。もう一度実行してください")
    return lines


def detailProgressLines(progress: EncounterProgress, rate_per_sec: float) -> list[str]:
    """試合詳細の進捗。1件ずつ出すと流れてしまうので、初めと、決まった件数ごとと、終わりに出す。"""
    lines = []
    if progress.done == 1:
        estimate = formatDuration(progress.total / rate_per_sec)
        lines.append(f"  対象 {progress.total} 件({estimate})。Ctrl+C で中断できます")
    if progress.done % DETAIL_PROGRESS_INTERVAL == 0 or progress.done == progress.total:
        lines.append(f"  {_detailsDone(progress, rate_per_sec)}")
    return lines


def detailResultLines(result: EncounterSyncResult, *, saved_participants: int) -> list[str]:
    """試合詳細の結果。saved_participants は、保存済みの参加者の延べ人数。"""
    lines = []
    if result.total == 0:
        lines.append(f"  {NO_DETAILS_TEXT}")
    lines.append(f"{_detailCounts(result)}。保存済みの参加者は延べ {saved_participants} 人")
    if result.pending:
        lines.append(f"  {PENDING_TEXT}")
    if result.failed:
        lines.append(
            "  失敗した試合は、次回以降の同期で取り直します"
            f"({DETAIL_MAX_ATTEMPTS}回失敗したものは、sync のときだけ取り直します)"
        )
    lines += _unreadableLines(0, result.unreadable_count)
    return lines


def _unreadableLines(games: int, participants: int) -> list[str]:
    text = describeUnreadable(games, participants)
    return [f"  {text}"] if text is not None else []


# ---- 画面(状態の欄) ----
# full は core/sync_all.py の syncAll と同じ(True なら「同期」、False なら「最新の情報を取得」)

STEP_LABELS = {
    STEP_GAME_NAMES: "名前(キャラクター、アイテムなど)とシーズンを確認しています",
    STEP_ENCOUNTERS: "試合詳細を取得しています",
}
# 手順2は、押したボタンで読み方が違う({全体か: 文})
MY_GAMES_STEP_LABELS = {
    True: f"自分の試合一覧を、直近{API_HISTORY_DAYS}日分すべて読み直しています",
    False: "自分の試合一覧の、新しい分を取得しています",
}
# 押したボタンの操作の名前とボタンの名前({全体か: (操作, ボタン)})
SYNC_ACTIONS = {
    True: ("同期", "同期"),
    False: ("最新の情報の取得", "最新の情報を取得"),
}
CANCELLING_STATUS = (
    "キャンセルしています。区切りのよいところで止まります"
    "(通信の応答を待っているときは、少しかかります)"
)


def startStatus(full: bool) -> str:
    return "同期を始めます" if full else "最新の情報を取得します"


def closingStatus(full: bool) -> str:
    """ウィンドウを閉じるために、同期を止めているとき。"""
    action, _button = SYNC_ACTIONS[full]
    return (
        f"{action}を止めています。止まったらウィンドウを閉じます"
        "(もう一度閉じると、待たずに閉じます)"
    )


def stepStatus(step: SyncStepStarted, full: bool) -> str:
    if step.index == STEP_MY_GAMES:
        label = MY_GAMES_STEP_LABELS[full]
    else:
        label = STEP_LABELS.get(step.index, step.title)
    return f"[{step.index}/{step.total}] {label}"


def myGamesProgressStatus(progress: MyGamesProgress, account: AccountSyncStarted | None) -> str:
    label = _accountLabel(account) if account is not None else ""
    return (
        f"[{STEP_MY_GAMES}/{STEP_COUNT}] {label or '自分'}の試合一覧: "
        f"{_pagesRead(progress)}({_newGames(progress)})"
    )


def detailProgressStatus(progress: EncounterProgress, rate_per_sec: float) -> str:
    return f"[{STEP_ENCOUNTERS}/{STEP_COUNT}] 試合詳細: {_detailsDone(progress, rate_per_sec)}"


def gameNamesNote(outcome: GameNamesOutcome) -> str | None:
    """最後の結果に添える、名前の結果。知らせることがなければ None。

    失敗したとき(戦術スキルだけの失敗を含む)と、名前を取り直したとき(ゲームの更新の後など)
    だけ知らせる。
    """
    if outcome.has_warning or outcome.status == NAMES_UPDATED:
        return outcome.describe()
    return None


def rankNote(outcome: RankOutcome) -> str | None:
    """最後の結果に添える、順位の記録の結果。失敗したときだけ知らせる。"""
    if outcome.status != RANK_FAILED:
        return None
    return f"「{outcome.nickname}」の{outcome.describe()}"


def failedStatus(message: str, full: bool) -> str:
    action, _button = SYNC_ACTIONS[full]
    return f"{action}を中断しました。{message}"


def resultStatus(result: SyncAllResult, full: bool, notes: Sequence[str] = ()) -> str:
    """同期全体の結果。notes は、最後に添える文(名前の結果など)。"""
    action, button = SYNC_ACTIONS[full]
    if result.cancelled:
        lines = [
            f"{action}をキャンセルしました。もう一度「{button}」を押すと、"
            "続きから取得します(取得済みの分は保存済み)"
        ]
    else:
        lines = ["同期が終わりました" if full else "最新の情報を取得しました"]
    results = [games for _nickname, games in result.my_games]
    encounters = result.encounters
    details: list[str] = []
    if results:
        details.append(f"自分の試合: 新規 {_newGamesByAccount(result)}")
        stats_filled = sum(games.stats_filled for games in results)
        if stats_filled:
            details.append(f"成績を埋めた試合: {stats_filled} 件")
    if encounters is not None:
        details.append(NO_DETAILS_TEXT if encounters.total == 0 else _detailCounts(encounters))
    if details:
        lines.append("、".join(details))
    if result.missing:
        lines.append(missingAccountsStatus(result.missing))
    if encounters is not None and encounters.pending:
        lines.append(PENDING_TEXT)
    unreadable = describeUnreadable(
        sum(games.unreadable_count for games in results),
        encounters.unreadable_count if encounters is not None else 0,
    )
    if unreadable is not None:
        lines.append(unreadable)
    return "\n".join([*lines, *notes])


def _newGamesByAccount(result: SyncAllResult) -> str:
    """新しい試合の数。アカウントが2つ以上なら、新しい試合があったアカウントごとの数も添える。"""
    results = [games for _nickname, games in result.my_games]
    notes = []
    restored = sum(games.restored_count for games in results)
    if restored:
        notes.append(f"うち削除した範囲から {restored} 件")
    if len(result.my_games) + len(result.missing) > 1:
        by_account = [
            f"{nickname} {len(games.new_game_ids)} 件"
            for nickname, games in result.my_games
            if games.new_game_ids
        ]
        if by_account:
            notes.append("、".join(by_account))
    total = sum(len(games.new_game_ids) for games in results)
    return f"{total} 件" + "".join(f"({note})" for note in notes)


def missingAccountsStatus(nicknames: Sequence[str]) -> str:
    """名前が見つからず、同期できなかったアカウントを知らせる文。"""
    names = "".join(f"「{nickname}」" for nickname in nicknames)
    return (
        f"{names}は見つかりませんでした。"
        "ゲーム内で名前を変えたときは、「設定」の「アカウント」で直してください"
    )
