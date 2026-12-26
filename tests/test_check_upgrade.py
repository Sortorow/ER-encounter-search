"""scripts/check_upgrade.py のテスト。偽の DB だけを使う。"""

import importlib.util
from pathlib import Path

from er_encounter_search.store import db
from old_db import dumpDb, makeOldDb

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_upgrade.py"


def loadScript():
    spec = importlib.util.spec_from_file_location("check_upgrade", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_upgrade = loadScript()


def testShowsOnlyCountsAndKeepsTheOriginal(tmp_path, capsys):
    path = tmp_path / "encounters.db"
    makeOldDb(path, 5)
    before = dumpDb(path)

    assert check_upgrade.main([str(path)]) == 0
    output = capsys.readouterr().out
    assert "試合: 4 → 4 同じ" in output
    assert "味方(延べ): 2 → 2 同じ" in output
    assert "敵(延べ): 4 → 4 同じ" in output
    assert "問題は見つかりませんでした" in output
    for name in ("MyPlayer", "Enemy1", "Shared", str(tmp_path)):
        assert name not in output
    # 元の DB は、前の版のまま。控えも作らない
    assert dumpDb(path) == before
    assert not db.getBackupPath(path).exists()


def testAlreadyNewOrMissing(tmp_path, capsys):
    path = tmp_path / "encounters.db"
    assert check_upgrade.main([str(path)]) == 1
    assert "DB がありません" in capsys.readouterr().out
    db.openDb(path).close()
    assert check_upgrade.main([str(path)]) == 0
    assert "もう新しい形です" in capsys.readouterr().out
