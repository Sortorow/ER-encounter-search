"""表示用の整形(CLI と GUI で共通)。docs/PLAN.md 3章・4.3節。"""

from collections.abc import Collection
from datetime import datetime, timedelta

from er_encounter_search.core.data_deletion import DeletionSummary
from er_encounter_search.core.encounter_sync import DETAIL_MAX_ATTEMPTS
from er_encounter_search.core.match_history import (
    STATUS_COMPLETE,
    STATUS_FAILED,
    STATUS_NOT_TARGET,
    STATUS_PENDING,
    participantStatus,
)
from er_encounter_search.domain import (
    API_HISTORY_DAYS,
    MODE_NAMES,
    RELATION_ALLY,
    RELATION_ENEMY,
    RELATION_SELF,
)
from er_encounter_search.store.game_repo import GameListItem

RELATION_LABELS = {RELATION_SELF: "自分", RELATION_ALLY: "味方", RELATION_ENEMY: "敵"}

# 同期を促す警告を出し始める日数(API_HISTORY_DAYS を超える前に知らせる。PLAN.md 3章)
SYNC_WARNING_DAYS = 80
STALE_SYNC_REQUEST = "早めに最新の情報を取得してください"

# 試合の一覧の各列の説明。CLI では試合の一覧の下と search --help に、GUI では一覧の下に出す
ENCOUNTER_LEGEND_LINES = [
    "凡例(「キャラ」「順位」「参加形態」は、その人のもの)",
    "  関係: 自分から見て、同じチームなら味方、別のチームなら敵",
    "  キャラ: その人が使ったキャラクター(名前を取得していないときは番号)",
    "  順位: その試合でのチームの順位(#1 が1位)",
    "  参加形態: その人がマッチングに入ったときのパーティの人数",
    "    ソロ = 1人で参加、2人組・3人組 = その人数で組んで参加、- = bot または値なし",
    "    味方の「3人組」は、自分も含めた3人で組んでいたということ",
]


def formatDtm(value: str) -> str:
    """保存した日時(オフセット付き)を、そのオフセットのまま「年-月-日 時:分」で表示する。"""
    return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M")


def formatMode(matching_mode: int) -> str:
    return MODE_NAMES.get(matching_mode, str(matching_mode))


def formatRelation(relation: str) -> str:
    return RELATION_LABELS[relation]


def formatRank(rank: int | None) -> str:
    return "-" if rank is None else f"#{rank}"


def formatParty(pre_made: int | None) -> str:
    """preMade(パーティの人数)を表示用にする。0(bot)や値がないときは「-」。"""
    if pre_made is None or pre_made <= 0:
        return "-"
    return "ソロ" if pre_made == 1 else f"{pre_made}人組"


def formatCharacter(name: str | None, character_num: int | None) -> str:
    """キャラクター名。名前を取得していなければ番号、番号もなければ「-」。"""
    if name:
        return name
    return "-" if character_num is None else str(character_num)


def formatDuration(seconds: float) -> str:
    """所要時間の目安を「約○分」「約○秒」の形にする。"""
    if seconds >= 90:
        return f"約{round(seconds / 60)}分"
    return f"約{max(1, round(seconds))}秒"


def formatElapsed(since: datetime, now: datetime) -> str:
    """ある時刻から今までの経過を「○分前」「○時間前」「○日前」の形にする。

    どちらもオフセット付きの datetime を渡す。時計のずれで未来になったときは「たった今」とする。
    """
    seconds = (now - since).total_seconds()
    if seconds < 60:
        return "たった今"
    if seconds < 3600:
        return f"{int(seconds // 60)}分前"
    if seconds < 86400:
        return f"{int(seconds // 3600)}時間前"
    return f"{int(seconds // 86400)}日前"


def describeStaleSync(last_sync: datetime, now: datetime) -> str | None:
    """最終同期から80日を超えていれば、取得を促す文を返す。超えていなければ None。

    API は直近90日分の試合しか返さないので、90日より長く取得しないと、その間の古い試合を
    取りこぼす。その前に知らせる。
    最終同期は、「最新の情報を取得」と「同期」のどちらかを最後まで行った日時。取りこぼしを防ぐには
    「最新の情報を取得」で足りる(「同期」は削除した試合まで取り直してしまう)ので、そちらを促す。
    """
    elapsed = now - last_sync
    if elapsed > timedelta(days=API_HISTORY_DAYS):
        return (
            f"最終同期から{API_HISTORY_DAYS}日を超えました。"
            f"取りこぼした試合があるかもしれません。{STALE_SYNC_REQUEST}"
        )
    if elapsed > timedelta(days=SYNC_WARNING_DAYS):
        return (
            f"最終同期から{SYNC_WARNING_DAYS}日を超えました。"
            f"{API_HISTORY_DAYS}日を超えると古い試合を取りこぼします。{STALE_SYNC_REQUEST}"
        )
    return None


def describeMissingParticipants(game: GameListItem, target_modes: Collection[int]) -> str | None:
    """参加者を出せない理由。参加者を取得済みなら None。"""
    status = participantStatus(game, target_modes)
    if status == STATUS_COMPLETE:
        return None
    if status == STATUS_NOT_TARGET:
        return (
            f"{formatMode(game.matching_mode)} は「設定」の「対象モード」に入っていないので、"
            "参加者を取得していません"
        )
    if status == STATUS_PENDING:
        return (
            "取得したときに試合が終わっていなかったので、保留にしています。次の同期で取り直します"
        )
    if status == STATUS_FAILED:
        if game.detail_attempts >= DETAIL_MAX_ATTEMPTS:
            return (
                f"参加者の取得に {game.detail_attempts} 回失敗しました。"
                "「同期」を押すと、もう一度取り直します"
            )
        return f"参加者の取得に失敗しました({game.detail_attempts} 回)。次の同期で取り直します"
    return "参加者をまだ取得していません。「最新の情報を取得」を押すと取得します"


def describeDeletionTarget(summary: DeletionSummary) -> str:
    """対象の説明(「2025-12-15 21:03 より前の試合 3 件(参加者 延べ 60 人)」など)。"""
    if summary.deletion_range.older_than_days is None:
        games = f"すべての試合 {summary.game_count} 件"
    else:
        games = f"{formatDtm(summary.cutoff)} より前の試合 {summary.game_count} 件"
    return f"{games}(参加者 延べ {summary.encounter_count} 人)"


def describeDeletionConfirmation(summary: DeletionSummary) -> str:
    """削除する前の確認の文。"""
    lines = [
        f"{describeDeletionTarget(summary)}を削除します。試合ごとの自分の成績も消えます。元に戻せません。"
    ]
    recoverable = summary.game_count - summary.unrecoverable_count
    if summary.unrecoverable_count == 0:
        lines.append(f"直近{API_HISTORY_DAYS}日の試合なので、「同期」を押すと取り直せます。")
    elif recoverable == 0:
        lines.append(f"どれも{API_HISTORY_DAYS}日より前の試合なので、同期しても戻りません。")
    else:
        lines.append(
            f"このうち {summary.unrecoverable_count} 件は{API_HISTORY_DAYS}日より前の試合なので、"
            f"同期しても戻りません(残りの {recoverable} 件は「同期」で取り直せます)。"
        )
    lines.append("「最新の情報を取得」では、削除した試合は取り直しません。")
    if summary.has_backup:
        lines.append(
            "アプリの更新のときに作ったデータの控え(encounters.db.backup)も、一緒に削除します。"
        )
    return "\n".join(lines)


def describeDeletionResult(summary: DeletionSummary) -> str:
    """削除した後の文。"""
    if summary.game_count == 0:
        return "削除する試合はありませんでした"
    return (
        f"試合 {summary.game_count} 件と、その参加者 延べ {summary.encounter_count} 人を"
        "削除しました"
    )
