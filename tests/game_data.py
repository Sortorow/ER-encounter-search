"""試合の履歴のテストで使う、DB に自分の試合と参加者を足す関数。実際の API は呼ばない。"""

from er_encounter_search.api.models import UserGameRow
from er_encounter_search.core.normalize import normalizeNickname
from er_encounter_search.store import db, game_repo, participant_repo

MY_NICKNAME = "MyPlayer"
# 開始日時を指定しないときの値
DEFAULT_START = "2026-12-10T21:00:00+09:00"


def addGame(
    conn,
    game_id: int,
    start_dtm: str = DEFAULT_START,
    *,
    mode: int = 2,
    my_rank: int | None = 4,
    my_character: int = 10,
    my_team: int = 1,
    participants=(),
    status: str | None = None,
    failures: int = 0,
    own_stats: dict | None = None,
):
    """自分の試合を1件足す。participants を渡すと、参加者を取得済み(complete)にする。

    own_stats を渡すと、自分の成績も保存する(値は偽のものを渡すこと)。
    """
    my_row = UserGameRow(
        game_id=game_id,
        nickname=MY_NICKNAME,
        matching_mode=mode,
        matching_team_mode=3,
        season_id=0,
        start_dtm=start_dtm,
        character_num=my_character,
        game_rank=my_rank,
        team_number=my_team,
        pre_made=1,
        victory=0,
        give_up=0,
        own_stats=own_stats,
    )
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [my_row], "T")
        if own_stats is not None:
            game_repo.saveMyGameStats(conn, [my_row], "T")
        if participants:
            participant_repo.replaceEncounters(
                conn, game_id, [make(game_id) for make in participants]
            )
            game_repo.setDetailStatus(conn, game_id, game_repo.DETAIL_COMPLETE)
        if status is not None:
            game_repo.setDetailStatus(conn, game_id, status)
        for _ in range(failures):
            game_repo.markDetailFailed(conn, game_id)


def player(nickname: str, relation: str, rank: int | None, team: int, **overrides):
    """addGame に渡す参加者。game_id は addGame が埋める。"""

    def make(game_id: int) -> participant_repo.EncounterRow:
        values = {
            "game_id": game_id,
            "nickname": nickname,
            "nickname_norm": normalizeNickname(nickname),
            "relation": relation,
            "team_number": team,
            "character_num": 20,
            "game_rank": rank,
            "pre_made": 1,
            "give_up": 0,
            "ml_bot": False,
            "is_ml_bot": False,
            "bot_level": 0,
        }
        values.update(overrides)
        return participant_repo.EncounterRow(**values)

    return make
