"""データの削除(core/data_deletion.py)のテスト。API は呼ばない。"""

from datetime import datetime

import pytest

from er_encounter_search.api.models import UserGameRow
from er_encounter_search.core.data_deletion import (
    DEFAULT_OLDER_THAN_DAYS,
    DeletionRange,
    DeletionRangeError,
    deleteData,
    parseOlderThanDays,
    previewDeletion,
)
from er_encounter_search.core.search_local import searchPlayers
from er_encounter_search.display import (
    describeDeletionConfirmation,
    describeDeletionResult,
    describeDeletionTarget,
)
from er_encounter_search.normalize import normalizeNickname
from er_encounter_search.store import account_repo, db, game_repo, name_repo, participant_repo
from game_data import ACCOUNT_ID, saveOthers

NOW = datetime.fromisoformat("2026-12-15T12:00:00+09:00")
# 試合: (game_id, 開始日時, 参加者)。NOW から見て、5日前、40日前、100日前、200日前
GAMES = [
    (1, "2026-12-10T12:00:00+09:00", ["Recent01", "Shared"]),
    (2, "2026-11-05T12:00:00+09:00", ["Middle01", "Shared"]),
    # オフセットの違う日時も、文字列ではなく日時として比べる(2026-09-06 12:00 +09:00 と同じ)
    (3, "2026-09-06T03:00:00+00:00", ["OldSecret01", "Shared"]),
    (4, "2026-05-29T12:00:00+09:00", ["OldSecret02"]),
]


@pytest.fixture
def conn(tmp_path):
    # VACUUM と WAL の確認のため、メモリではなくファイルの DB にする
    connection = db.openDb(tmp_path / "encounters.db")
    for game_id, start_dtm, nicknames in GAMES:
        addGame(connection, game_id, start_dtm, nicknames)
    yield connection
    connection.close()


def addGame(conn, game_id: int, start_dtm: str, nicknames: list[str]) -> None:
    my_row = UserGameRow(
        game_id=game_id,
        nickname="MyPlayer",
        matching_mode=2,
        matching_team_mode=3,
        season_id=0,
        start_dtm=start_dtm,
        character_num=10,
        game_rank=4,
        team_number=1,
        pre_made=1,
        victory=0,
        give_up=0,
    )
    rows = [
        participant_repo.ParticipantRow(
            nickname=nickname,
            nickname_norm=normalizeNickname(nickname),
            team_number=2,
            character_num=20,
            game_rank=5,
            pre_made=1,
            give_up=0,
            ml_bot=False,
            is_ml_bot=False,
            bot_level=0,
        )
        for nickname in nicknames
    ]
    with db.transaction(conn):
        game_repo.insertMyGames(conn, [my_row], "T", account_id=ACCOUNT_ID)
        saveOthers(conn, game_id, rows)


def storedGameIds(conn) -> set[int]:
    return {row["game_id"] for row in conn.execute("SELECT game_id FROM games")}


def storedNicknames(conn) -> set[str]:
    rows = conn.execute("SELECT nickname FROM participant_names WHERE nickname != 'MyPlayer'")
    return {row["nickname"] for row in rows}


def testRangeNeedsAtLeastOneDay():
    with pytest.raises(DeletionRangeError, match="1以上"):
        DeletionRange(0)
    assert DeletionRange(1).older_than_days == 1
    assert DeletionRange(None).cutoff(NOW) == NOW


@pytest.mark.parametrize(("text", "days"), [("365", 365), (" 30 ", 30), ("1", 1), ("０７", 7)])
def testParseOlderThanDays(text, days):
    # 全角の数字も int() が読める
    assert parseOlderThanDays(text) == DeletionRange(days)


@pytest.mark.parametrize("text", ["", "abc", "1.5", "0", "-3"])
def testParseOlderThanDaysRejectsInvalidInput(text):
    with pytest.raises(DeletionRangeError, match="1以上の整数"):
        parseOlderThanDays(text)


def testDefaultIsOneYear():
    assert DEFAULT_OLDER_THAN_DAYS == 365


def testPreviewCountsGamesEncountersAndUnrecoverableOnes(conn):
    summary = previewDeletion(conn, DeletionRange(30), NOW)
    # 40日前、100日前、200日前の3試合。参加者は延べ5人、異なる人は4人
    assert summary.game_count == 3
    assert summary.encounter_count == 5
    assert summary.player_count == 4
    # 90日より前(100日前と200日前)は、同期しても戻らない
    assert summary.unrecoverable_count == 2
    assert summary.cutoff == "2026-11-15T12:00:00+09:00"
    # 数えるだけで、何も消さない
    assert storedGameIds(conn) == {1, 2, 3, 4}

    everything = previewDeletion(conn, DeletionRange(None), NOW)
    assert (everything.game_count, everything.encounter_count) == (4, 7)


def testDeleteOlderThanDaysRemovesGamesAndTheirEncounters(conn):
    summary = deleteData(conn, DeletionRange(30), NOW)

    assert (summary.game_count, summary.encounter_count) == (3, 5)
    assert storedGameIds(conn) == {1}
    # 参加者は外部キーで一緒に消える。残った試合の参加者は残る
    assert storedNicknames(conn) == {"Recent01", "Shared"}
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before == "2026-11-15T12:00:00+09:00"
    # 検索にも出なくなる
    assert searchPlayers(conn, "OldSecret", exclude_bots=True, account_id=None) == []
    shared = searchPlayers(conn, "Shared", exclude_bots=True, account_id=None)
    assert [(s.nickname, s.enemy_count) for s in shared] == [("Shared", 1)]


def testDeleteAllKeepsCharacterNamesAndLastSync(conn):
    with db.transaction(conn):
        name_repo.replaceGameNames(
            conn,
            {name_repo.KIND_CHARACTER: {1: "ジャッキー"}},
            "https://cdn.example.invalid/v1.txt",
        )
        account_repo.setAccountValue(
            conn, "last_sync_at", "2026-12-15T11:00:00+09:00", account_id=ACCOUNT_ID
        )
        account_repo.setAccountValue(conn, "list_read_version", "1.1", account_id=ACCOUNT_ID)

    summary = deleteData(conn, DeletionRange(None), NOW)

    assert (summary.game_count, summary.encounter_count) == (4, 7)
    assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == 0
    assert participant_repo.countEncounters(conn) == 0
    # すべてのときは、今より前を削除した範囲として記録する
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before == "2026-12-15T12:00:00+09:00"
    assert name_repo.countCharacterNames(conn) == 1
    assert account_repo.loadAccount(conn, ACCOUNT_ID).last_sync_at == "2026-12-15T11:00:00+09:00"
    assert account_repo.loadAccount(conn, ACCOUNT_ID).list_read_version == "1.1"


def testDeletedRangeRecordKeepsTheNewestCutoff(conn):
    deleteData(conn, DeletionRange(10), NOW)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before == "2026-12-05T12:00:00+09:00"
    # 削除した範囲の試合が戻っていた(途中で止めた同期など)ところで、より古い範囲を消しても、
    # 記録は新しいほうのまま(範囲はいつも「ある日時より前」なので、広いほうを残す)
    addGame(conn, 5, "2026-11-01T12:00:00+09:00", ["Restored"])
    summary = deleteData(conn, DeletionRange(30), NOW)
    assert summary.game_count == 1
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before == "2026-12-05T12:00:00+09:00"
    # より新しい範囲を消せば、記録も新しくなる
    deleteData(conn, DeletionRange(1), NOW)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before == "2026-12-14T12:00:00+09:00"


def testNothingToDeleteChangesNothing(conn):
    summary = deleteData(conn, DeletionRange(365), NOW)
    assert summary.game_count == 0
    assert storedGameIds(conn) == {1, 2, 3, 4}
    # 何も消していないので、削除した範囲も記録しない(差分の取得に影響させない)
    assert account_repo.loadAccount(conn, ACCOUNT_ID).deleted_before is None
    assert describeDeletionResult(summary) == "削除する試合はありませんでした"


def testDeletedNicknamesAreGoneFromTheDbFiles(conn, tmp_path):
    deleteData(conn, DeletionRange(30), NOW)
    # SQLite は行を消してもファイルに中身が残るので、詰め直しと WAL の空にしたことを確かめる
    contents = b"".join(
        path.read_bytes() for path in tmp_path.iterdir() if path.name.startswith("encounters.db")
    )
    assert b"OldSecret" not in contents
    assert b"Middle01" not in contents
    assert b"Recent01" in contents


def testDescribeTargetAndResult(conn):
    summary = previewDeletion(conn, DeletionRange(30), NOW)
    assert describeDeletionTarget(summary) == "2026-11-15 12:00 より前の試合 3 件(参加者 延べ 5 人)"
    everything = previewDeletion(conn, DeletionRange(None), NOW)
    assert describeDeletionTarget(everything) == "すべての試合 4 件(参加者 延べ 7 人)"
    assert describeDeletionResult(summary) == "試合 3 件と、その参加者 延べ 5 人を削除しました"


@pytest.mark.parametrize(
    ("deleted_first", "days", "expected"),
    [
        # 90日より前を先に消しておくと、30日より前は40日前の1試合だけで、同期で戻る
        (True, 30, "直近90日の試合なので、「同期」を押すと取り直せます。"),
        (False, 95, "どれも90日より前の試合なので、同期しても戻りません。"),
        # すべて(days=None)は、戻るものと戻らないものが混ざる
        (
            False,
            None,
            "このうち 2 件は90日より前の試合なので、同期しても戻りません"
            "(残りの 2 件は「同期」で取り直せます)。",
        ),
    ],
)
def testConfirmationTellsWhatSyncCanRestore(conn, deleted_first, days, expected):
    if deleted_first:
        deleteData(conn, DeletionRange(90), NOW)
    text = describeDeletionConfirmation(previewDeletion(conn, DeletionRange(days), NOW))
    lines = text.splitlines()
    assert lines[0].endswith("を削除します。試合ごとの自分の成績も消えます。元に戻せません。")
    assert lines[1] == expected
    assert lines[2] == "「最新の情報を取得」では、削除した試合は取り直しません。"
