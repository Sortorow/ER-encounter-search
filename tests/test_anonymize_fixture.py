"""scripts/anonymize_fixture.py のテスト。合成したデータだけを使う(samples/ は読まない)。"""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "anonymize_fixture.py"
MY_NAME = "RealMe"
OTHER_NAME = "RealOtherPerson"


def loadScript():
    spec = importlib.util.spec_from_file_location("anonymize_fixture", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


anonymize_fixture = loadScript()


def gameRow(game_id: int, nickname: str, team: int, **extra) -> dict:
    row = {
        "gameId": game_id,
        "nickname": nickname,
        "matchingMode": 2,
        "startDtm": "2026-12-12T17:22:02.002+0900",
        "teamNumber": team,
        "gameRank": 1,
        "killer": OTHER_NAME,  # ホワイトリストにないので落ちるはず
    }
    row.update(extra)
    return row


def writeSamples(samples_dir: Path, message: str = "Success") -> None:
    """spike_api.py と同じ名前で、合成した samples/ を作る。"""
    samples_dir.mkdir()
    files = {
        "01_user_nickname_http200.json": {
            "code": 200,
            "message": message,
            "user": {"userId": "real-user-id-123", "nickname": MY_NAME, "extra": 1},
        },
        "02_user_games_http200.json": {
            "code": 200,
            "message": message,
            "userGames": [gameRow(88000002, MY_NAME, 3), gameRow(88000001, MY_NAME, 5)],
            "next": 88000001,
        },
        "03_user_games_http200.json": {
            "code": 200,
            "message": message,
            "userGames": [gameRow(87000000, MY_NAME, 2)],
        },
        "04_game_rank_88000001_http200.json": {
            "code": 200,
            "message": message,
            "userGames": [gameRow(88000001, OTHER_NAME, 1), gameRow(88000001, MY_NAME, 5)],
        },
        "05_game_normal_88000002_http200.json": {
            "code": 200,
            "message": message,
            "userGames": [gameRow(88000002, MY_NAME, 3), gameRow(88000002, OTHER_NAME, 4)],
        },
        "06_nickname_swapcase_http200.json": {
            "code": 200,
            "user": {"userId": "another-real-id", "nickname": "rEALmE"},
        },
        "07_nickname_padded_spaces_http200.json": {"code": 404, "message": "Not Found"},
    }
    for name, body in files.items():
        (samples_dir / name).write_text(json.dumps(body), encoding="utf-8")


def testRunAnonymizesAndKeepsRelationships(tmp_path, capsys):
    samples_dir = tmp_path / "samples"
    out_dir = tmp_path / "fixtures"
    writeSamples(samples_dir)

    assert anonymize_fixture.run(samples_dir, out_dir, MY_NAME) == 0

    text = "".join(path.read_text(encoding="utf-8") for path in sorted(out_dir.glob("*.json")))
    for secret in (MY_NAME, OTHER_NAME, "rEALmE", "real-user-id-123", "88000001", "87000000"):
        assert secret not in text
    # 標準出力にも元の名前を出さない
    assert MY_NAME not in capsys.readouterr().out

    rank = json.loads((out_dir / "game_rank.json").read_text(encoding="utf-8"))
    normal = json.loads((out_dir / "game_normal.json").read_text(encoding="utf-8"))
    page1 = json.loads((out_dir / "user_games_page1.json").read_text(encoding="utf-8"))
    # 同じ人は、ファイルをまたいでも同じ仮名
    assert [row["nickname"] for row in rank["userGames"]] == ["Player01", "MyPlayer"]
    assert [row["nickname"] for row in normal["userGames"]] == ["MyPlayer", "Player01"]
    # ホワイトリストにないフィールドは落ちる
    assert "killer" not in rank["userGames"][0]
    # gameId と next は大小関係を保って置き換わり、ファイル間の対応も保たれる
    assert [row["gameId"] for row in page1["userGames"]] == [1003, 1002]
    assert page1["next"] == 1002
    assert rank["userGames"][0]["gameId"] == 1002
    user = json.loads((out_dir / "user_nickname.json").read_text(encoding="utf-8"))["user"]
    assert user == {"userId": "anon-user-id-1", "nickname": "MyPlayer"}


def testRunRefusesToWriteWhenOriginalValueRemains(tmp_path):
    samples_dir = tmp_path / "samples"
    out_dir = tmp_path / "fixtures"
    # message はそのまま残すフィールドなので、ここに名前が入っていると漏れになる
    writeSamples(samples_dir, message=f"hello {OTHER_NAME}")

    assert anonymize_fixture.run(samples_dir, out_dir, MY_NAME) == 1
    assert not out_dir.exists()


def testRunRequiresExpectedFiles(tmp_path):
    samples_dir = tmp_path / "samples"
    writeSamples(samples_dir)
    (samples_dir / "04_game_rank_88000001_http200.json").unlink()

    with pytest.raises(anonymize_fixture.AnonymizeError):
        anonymize_fixture.run(samples_dir, tmp_path / "fixtures", MY_NAME)
