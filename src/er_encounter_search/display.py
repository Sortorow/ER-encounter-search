"""表示用の整形(CLI と GUI で共通)。docs/PLAN.md 3章・4.3節。"""

from datetime import datetime, timedelta

MODE_NAMES = {2: "Normal", 3: "Rank", 6: "Cobalt"}

# API が返す試合一覧の範囲(直近90日)と、同期を促す警告を出し始める日数(PLAN.md 3章)
API_HISTORY_DAYS = 90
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
    return "味方" if relation == "ally" else "敵"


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
