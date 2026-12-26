"""試合の履歴のテストで使う、DB に自分の試合と参加者を足す関数。実際の API は呼ばない。"""

from er_encounter_search.api.models import UserGameRow
from er_encounter_search.normalize import normalizeNickname
from er_encounter_search.store import account_repo, db, game_repo, participant_repo

MY_NICKNAME = "MyPlayer"
# 新しい DB にはじめからあるアカウント
ACCOUNT_ID = 1
# 開始日時を指定しないときの値
DEFAULT_START = "2026-12-10T21:00:00+09:00"


def useAccount(conn, nickname: str, account_id: int = ACCOUNT_ID) -> account_repo.Account:
    """アカウントの名前を決めて返す。アカウントがなければ足す(番号は、足した順に1から)。"""
    if account_id not in {account.account_id for account in account_repo.listAccounts(conn)}:
        assert account_repo.insertAccount(conn, None) == account_id
    account_repo.setAccountValue(conn, "nickname", nickname, account_id=account_id)
    return account_repo.loadAccount(conn, account_id)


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
        game_repo.insertMyGames(conn, [my_row], "T", account_id=ACCOUNT_ID)
        if own_stats is not None:
            game_repo.saveMyGameStats(conn, [my_row], "T", account_id=ACCOUNT_ID)
        if participants:
            for relation, row in participants:
                assert relation == ("ally" if row.team_number == my_team else "enemy")
            saveOthers(conn, game_id, [row for _relation, row in participants])
            game_repo.setDetailStatus(conn, game_id, game_repo.DETAIL_COMPLETE)
        if status is not None:
            game_repo.setDetailStatus(conn, game_id, status)
        for _ in range(failures):
            game_repo.markDetailFailed(conn, game_id)


def player(nickname: str, relation: str, rank: int | None, team: int, **overrides):
    """addGame に渡す参加者。relation は、team と合っているかを addGame が確かめる。"""
    values = {
        "nickname": nickname,
        "nickname_norm": normalizeNickname(nickname),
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
    return relation, participant_repo.ParticipantRow(**values)


def saveOthers(conn, game_id: int, others) -> None:
    """自分以外の参加者を渡し、自分の行を足して保存する(トランザクションは呼び出し側で張る)。"""
    me = conn.execute("SELECT * FROM account_games WHERE game_id = ?", (game_id,)).fetchone()
    my_row = participant_repo.ParticipantRow(
        nickname=me["nickname"],
        nickname_norm=normalizeNickname(me["nickname"]),
        team_number=me["team_number"],
        character_num=me["character_num"],
        game_rank=me["game_rank"],
        pre_made=1,
        give_up=0,
        ml_bot=False,
        is_ml_bot=False,
        bot_level=0,
    )
    participant_repo.replaceParticipants(conn, game_id, [*others, my_row])


def loadOthers(conn, game_id: int) -> list[dict]:
    """保存した自分以外の参加者の、すべての列と relation。"""
    rows = conn.execute(
        """
        SELECT p.*, n.nickname, n.nickname_norm,
               IIF(p.team_number = a.team_number, 'ally', 'enemy') AS relation
        FROM account_games a
          JOIN participants p ON p.game_id = a.game_id AND p.seat != a.seat
          JOIN participant_names n ON n.game_id = p.game_id AND n.seat = p.seat
        WHERE a.game_id = ? ORDER BY p.seat
        """,
        (game_id,),
    )
    return [dict(row) for row in rows]
