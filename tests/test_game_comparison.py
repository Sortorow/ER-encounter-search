"""1試合の比較(core/game_comparison.py)のテスト。偽の値だけを使い、実際の API は呼ばない。"""

import pytest

from er_encounter_search.core import game_comparison
from er_encounter_search.core.encounter_sync import MyRowNotFoundError
from er_encounter_search.core.game_comparison import STAT_KEYS, fetchComparison
from fakes import QueuedTransport, jsonResponse, makeClient

GAME_ID = 77


def detailRow(nickname: str, team: int, rank: int | None, **values):
    """試合詳細の1行。"""
    return {
        "gameId": GAME_ID,
        "nickname": nickname,
        "matchingMode": 3,
        "matchingTeamMode": 3,
        "seasonId": 9,
        "startDtm": "2026-12-10T21:00:00.000+0900",
        "characterNum": 10,
        "gameRank": rank,
        "teamNumber": team,
        "preMade": 1,
        "giveUp": 0,
        "playerKill": 3,
        "damageToPlayer": 12345,
        "equipment": {"0": 101},
        **values,
    }


def fetch(rows):
    transport = QueuedTransport([jsonResponse({"code": 200, "userGames": rows})])
    return fetchComparison(makeClient(transport), GAME_ID, my_nickname="MyPlayer"), transport


def testPlayersAreOrderedAndRelatedToMe():
    comparison, transport = fetch(
        [
            detailRow("EnemyLow", 5, 3),
            detailRow("Friend", 2, 2),
            detailRow("MyPlayer", 2, 2),
            detailRow("Winner", 4, 1, mlbot=True),
        ]
    )
    assert [(p.participant.nickname, p.participant.relation) for p in comparison.players] == [
        ("Winner", "enemy"),
        ("MyPlayer", "self"),
        ("Friend", "ally"),
        ("EnemyLow", "enemy"),
    ]
    assert [p.participant.is_bot for p in comparison.players] == [True, False, False, False]
    assert comparison.is_finished and comparison.unreadable_count == 0
    assert len(transport.calls) == 1


def testOnlyShownNumbersAreKept():
    comparison, _transport = fetch(
        [
            detailRow(
                "MyPlayer",
                2,
                1,
                mmrAfter=3000,
                mmrGain=20,
                killer="OtherName",
                healAmount="文字列",
                accountLevel=50,
            )
        ]
    )
    [player] = comparison.players
    assert player.stats == {"playerKill": 3, "damageToPlayer": 12345, "equipment": {"0": 101}}
    assert not any(key.startswith("mmr") for key in STAT_KEYS)


def testOthersCanBeHiddenInOnePlace(monkeypatch):
    monkeypatch.setattr(game_comparison, "SHOW_OTHERS_STATS", False)
    comparison, _transport = fetch([detailRow("Winner", 4, 1), detailRow("MyPlayer", 2, 2)])
    assert [player.participant.nickname for player in comparison.players] == ["MyPlayer"]
    # 終わったかどうかは、隠した行も見て決める
    assert comparison.is_finished


def testUnfinishedAndUnreadableRows():
    comparison, _transport = fetch(
        [detailRow("MyPlayer", 2, 5), detailRow("Broken", 3, 6, teamNumber="?")]
    )
    assert not comparison.is_finished
    assert comparison.unreadable_count == 1


def testMyRowIsRequired():
    with pytest.raises(MyRowNotFoundError):
        fetch([detailRow("Winner", 4, 1)])
