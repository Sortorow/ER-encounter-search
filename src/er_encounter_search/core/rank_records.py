"""順位の記録。docs/PLAN_STATS.md 5.2節。

- 試合の一覧には、RP はあるが順位はない。過去の順位は後から分からないので、同期のたびに、今の
  シーズンの順位と RP をアカウントごとに1回取得して残す。
- 前の記録と値が同じなら、行を足さない。
- 終わったシーズンの最後の順位は、後からでも取得できる。Rank の試合を保存してあるシーズンだけ、
  アカウントごとに1回取得して残す(途中の順位は、後からは分からない)。
- userId は、試合一覧を読むために取得したものを受け取って使う。保存はしない。
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from er_encounter_search.api.client import ErApiClient
from er_encounter_search.api.errors import ApiAuthError, ApiError, ApiRateLimitError
from er_encounter_search.core.rp_history import IDLE_DAYS_MARKED
from er_encounter_search.domain import MODE_RANK
from er_encounter_search.store import rank_repo, season_repo
from er_encounter_search.store.db import transaction
from er_encounter_search.store.game_filter import GameFilter
from er_encounter_search.store.rank_repo import NO_RANK, RankRecord
from er_encounter_search.store.season_repo import Season

RANK_SAVED = "saved"
RANK_UNCHANGED = "unchanged"
RANK_NONE = "none"  # 今のシーズンの順位がない(Rank の試合をしていないなど)
RANK_FAILED = "failed"
RANK_NO_SEASON = "no_season"  # 今のシーズンが分からない(切り替わりのメンテナンス中など)

# シーズンが終わってから、最後の順位を取得するまで待つ時間。1回しか取得しないので、シーズンの日時の
# タイムゾーンの見立て(core/seasons.py)が違っていても、必ず終わった後になるようにする
FINAL_RANK_DELAY = timedelta(days=1)


@dataclass(frozen=True)
class RankOutcome:
    """1つのアカウントの、順位の記録の結果。

    error: 取得に失敗した理由。
    is_final: 終わったシーズンの最後の順位の結果か(False なら、今の順位の結果)。
    """

    nickname: str
    status: str
    error: str | None = None
    is_final: bool = False

    def describe(self) -> str:
        """結果の文。順位と RP の値、名前は入れない(ログにも書くため)。"""
        if self.is_final:
            return {
                RANK_SAVED: "終わったシーズンの最後の順位を記録しました",
                RANK_NONE: "終わったシーズンの順位はありませんでした",
                RANK_FAILED: (
                    f"終わったシーズンの最後の順位を記録できませんでした({self.error})。"
                    "次の同期で記録します"
                ),
            }[self.status]
        return {
            RANK_SAVED: "今の順位を記録しました",
            RANK_UNCHANGED: "順位は前の記録と同じです",
            RANK_NONE: "今のシーズンの順位はありません",
            RANK_NO_SEASON: "今のシーズンが分からないので、順位は記録しません",
            RANK_FAILED: f"順位を記録できませんでした({self.error})。次の同期で記録します",
        }[self.status]


def recordRank(
    client: ErApiClient,
    conn: sqlite3.Connection,
    *,
    account_id: int,
    nickname: str,
    user_id: str,
    now: Callable[[], datetime],
) -> RankOutcome:
    """今のシーズンの順位を取得して記録する。取得に失敗しても例外にせず、理由を返す。

    ただし、認証エラーとレート制限は、このあとの同期も失敗するので、そのまま送出する。
    """
    taken_at = now().isoformat(timespec="seconds")
    season = season_repo.findSeasonAt(conn, taken_at)
    if season is None:
        return RankOutcome(nickname, RANK_NO_SEASON)
    try:
        standing = client.getRank(user_id, season.season_id)
    except ApiAuthError, ApiRateLimitError:
        raise
    except ApiError as error:
        return RankOutcome(nickname, RANK_FAILED, str(error))
    if standing is None:
        return RankOutcome(nickname, RANK_NONE)
    record = RankRecord(
        taken_at, season.season_id, standing.rp, standing.rank, standing.server_rank
    )
    latest = rank_repo.loadLatestRecord(conn, account_id=account_id)
    if latest is not None and _values(latest) == _values(record):
        return RankOutcome(nickname, RANK_UNCHANGED)
    with transaction(conn):
        rank_repo.saveRankRecord(conn, record, account_id=account_id)
    return RankOutcome(nickname, RANK_SAVED)


def listSeasonsToFinish(conn: sqlite3.Connection, account_id: int, now: datetime) -> list[Season]:
    """最後の順位を、これから取得するシーズン(古い順)。"""
    return season_repo.listSeasonsWithoutFinalRank(
        conn,
        account_id=account_id,
        matching_mode=MODE_RANK,
        ended_by=(now - FINAL_RANK_DELAY).isoformat(timespec="seconds"),
    )


def recordFinalRank(
    client: ErApiClient,
    conn: sqlite3.Connection,
    season: Season,
    *,
    account_id: int,
    nickname: str,
    user_id: str,
) -> RankOutcome:
    """終わったシーズンの最後の順位を取得して記録する。例外は recordRank と同じ。

    順位がなかったときも印を残し、次からは取得しない。
    """
    try:
        standing = client.getRank(user_id, season.season_id)
    except ApiAuthError, ApiRateLimitError:
        raise
    except ApiError as error:
        return RankOutcome(nickname, RANK_FAILED, str(error), is_final=True)
    # シーズンの終わりは期間に含まないので、その1秒前にする(期間で絞り込んだときに出るように)
    taken_at = (datetime.fromisoformat(season.end_dtm) - timedelta(seconds=1)).isoformat()
    if standing is None:
        record = RankRecord(taken_at, season.season_id, 0, NO_RANK, None, is_final=True)
    else:
        record = RankRecord(
            taken_at,
            season.season_id,
            standing.rp,
            standing.rank,
            standing.server_rank,
            is_final=True,
        )
    with transaction(conn):
        rank_repo.saveRankRecord(conn, record, account_id=account_id)
    return RankOutcome(nickname, RANK_NONE if standing is None else RANK_SAVED, is_final=True)


def _values(record: RankRecord) -> tuple[int, int, int, int | None]:
    return record.season_id, record.rp, record.rank, record.server_rank


@dataclass(frozen=True)
class RankPoint:
    """順位の推移の1件。

    improvement: 前の記録から上がった分(下がったら負)。最初の記録と、シーズンが変わった後の最初の
        記録は None。
    idle_days: 前の記録の日付からの日数(最初の記録は 0)。
    """

    record: RankRecord
    improvement: int | None
    idle_days: int

    @property
    def is_after_break(self) -> bool:
        return self.idle_days >= IDLE_DAYS_MARKED


def loadRankHistory(conn: sqlite3.Connection, game_filter: GameFilter) -> list[RankPoint]:
    """条件のアカウントと期間の、順位の推移(古い順)。ほかの条件は見ない。"""
    if game_filter.account_id is None:
        raise ValueError("アカウントを決めてください")
    points: list[RankPoint] = []
    previous: RankRecord | None = None
    for record in rank_repo.listRankRecords(
        conn,
        account_id=game_filter.account_id,
        since=game_filter.since,
        until=game_filter.until,
    ):
        is_same_season = previous is not None and previous.season_id == record.season_id
        points.append(
            RankPoint(
                record=record,
                improvement=previous.rank - record.rank if previous and is_same_season else None,
                idle_days=_daysBetween(previous, record) if previous else 0,
            )
        )
        previous = record
    return points


def _daysBetween(earlier: RankRecord, later: RankRecord) -> int:
    dates = [datetime.fromisoformat(record.taken_at).date() for record in (earlier, later)]
    return (dates[1] - dates[0]).days
