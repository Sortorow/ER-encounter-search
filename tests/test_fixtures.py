"""手で作った偽のフィクスチャが、フェーズ0で確かめた API の性質を保っているかを調べる。

フィクスチャを直したときに、後のテストの前提が崩れていないことを確かめるためのテスト。
"""

import re
from collections import defaultdict
from datetime import datetime

import pytest

from er_encounter_search.api.models import parseUserGameRow
from fakes import loadFixture

MY_NICKNAME = "MyPlayer"
GAME_FIXTURES = ("game_rank.json", "game_normal.json")
PAGE_FIXTURES = ("user_games_page1.json", "user_games_page2.json")

# フィクスチャに置いてよいキー。実際の応答を貼り付けたときに気付けるように、限っておく
ALLOWED_ROW_KEYS = {
    "gameId",
    "nickname",
    "matchingMode",
    "matchingTeamMode",
    "seasonId",
    "startDtm",
    "characterNum",
    "gameRank",
    "teamNumber",
    "preMade",
    "victory",
    "giveUp",
    "mlbot",
    "isMLBot",
    "botLevel",
    "matchSize",
}


def gameRows(name: str) -> list[dict]:
    return loadFixture(name)["userGames"]


@pytest.mark.parametrize("name", PAGE_FIXTURES + GAME_FIXTURES)
def testRowsParseAndKeepOnlyAllowedKeys(name):
    for raw in gameRows(name):
        assert set(raw) <= ALLOWED_ROW_KEYS
        parseUserGameRow(raw)


@pytest.mark.parametrize("name", PAGE_FIXTURES + GAME_FIXTURES)
def testNicknamesAreFake(name):
    for row in gameRows(name):
        assert re.fullmatch(rf"{MY_NICKNAME}|Player\d{{2}}", row["nickname"])


def testPagesAreNewestFirstAndHoldOnlyMyRows():
    rows = [row for name in PAGE_FIXTURES for row in gameRows(name)]
    assert [len(gameRows(name)) for name in PAGE_FIXTURES] == [10, 10]
    times = [datetime.fromisoformat(row["startDtm"]) for row in rows]
    assert times == sorted(times, reverse=True)
    assert {row["nickname"] for row in rows} == {MY_NICKNAME}


@pytest.mark.parametrize(
    ("name", "expected_rows"), [("game_rank.json", 24), ("game_normal.json", 21)]
)
def testGameDetailProperties(name, expected_rows):
    rows = gameRows(name)
    assert len(rows) == expected_rows
    # 参加人数は matchSize と一致する
    assert {row["matchSize"] for row in rows} == {expected_rows}
    # 全員が同じ試合、同じ開始時刻
    assert len({row["gameId"] for row in rows}) == 1
    assert len({row["startDtm"] for row in rows}) == 1
    # ニックネームは重複せず、自分の行はちょうど1つ
    nicknames = [row["nickname"] for row in rows]
    assert len(nicknames) == len(set(nicknames))
    assert nicknames.count(MY_NICKNAME) == 1
    # 同じチームの行は同じ順位。1位のチームがある(終了済み)
    ranks_by_team = defaultdict(set)
    for row in rows:
        ranks_by_team[row["teamNumber"]].add(row["gameRank"])
    assert all(len(ranks) == 1 for ranks in ranks_by_team.values())
    assert any(ranks == {1} for ranks in ranks_by_team.values())


@pytest.mark.parametrize("name", GAME_FIXTURES)
def testMyTeamNumberMatchesListRow(name):
    detail_rows = gameRows(name)
    game_id = detail_rows[0]["gameId"]
    my_detail_row = next(row for row in detail_rows if row["nickname"] == MY_NICKNAME)
    list_rows = [row for page in PAGE_FIXTURES for row in gameRows(page)]
    my_list_row = next(row for row in list_rows if row["gameId"] == game_id)
    assert my_detail_row["teamNumber"] == my_list_row["teamNumber"]
    assert my_detail_row["startDtm"] == my_list_row["startDtm"]


def testNormalGameHasMissingTeamNumber():
    # 21人の試合では、チーム番号が1から連続しない(PLAN.md 2.1節)
    team_numbers = {row["teamNumber"] for row in gameRows("game_normal.json")}
    assert len(team_numbers) == 7
    assert team_numbers != set(range(1, 8))
