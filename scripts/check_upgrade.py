"""DB の形を新しくする処理を、DB の写しで試す。docs/PLAN.md 13章。

使い方: .venv\\Scripts\\python scripts\\check_upgrade.py [DB のパス]

- パスを省くと、今の保存先の DB を使う。元の DB は写すだけで、書き換えない。API は呼ばない。
- 出すのは件数と時間だけ(名前や試合の番号は出さない)。
- 写しは一時フォルダに作り、終わったら消す(DB の大きさの約4倍の空きが要る)。
"""

import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from er_encounter_search.config import getDbPath
from er_encounter_search.store.db import (
    SCHEMA_VERSION,
    DbUpgradeError,
    SchemaVersionError,
    copyDb,
    openDb,
)

# 数えるもの。前の版と新しい版の問い合わせ
_OTHERS = """
    FROM account_games a
      JOIN participants p ON p.game_id = a.game_id AND p.seat != a.seat
      JOIN participant_names n ON n.game_id = p.game_id AND n.seat = p.seat
"""
COUNTS = {
    "試合": ("SELECT COUNT(*) FROM my_games", "SELECT COUNT(*) FROM games"),
    "90日より前の試合": (
        "SELECT COUNT(*) FROM my_games WHERE unixepoch(start_dtm) < unixepoch('now', '-90 days')",
        "SELECT COUNT(*) FROM games WHERE unixepoch(start_dtm) < unixepoch('now', '-90 days')",
    ),
    "自分の成績": (
        "SELECT COUNT(*) FROM my_game_stats",
        "SELECT COUNT(*) FROM account_game_stats",
    ),
    "味方(延べ)": (
        "SELECT COUNT(*) FROM encounters WHERE relation = 'ally'",
        f"SELECT COUNT(*) {_OTHERS} WHERE p.team_number IS a.team_number",
    ),
    "敵(延べ)": (
        "SELECT COUNT(*) FROM encounters WHERE relation = 'enemy'",
        f"SELECT COUNT(*) {_OTHERS} WHERE p.team_number IS NOT a.team_number",
    ),
    "異なる名前": (
        "SELECT COUNT(DISTINCT nickname) FROM encounters",
        f"SELECT COUNT(DISTINCT n.nickname) {_OTHERS}",
    ),
}


def readCounts(db_path: Path, index: int) -> dict[str, int | None]:
    """それぞれの件数。その版にない表なら None。"""
    counts: dict[str, int | None] = {}
    with closing(sqlite3.connect(str(db_path))) as conn:
        for label, queries in COUNTS.items():
            try:
                counts[label] = conn.execute(queries[index]).fetchone()[0]
            except sqlite3.OperationalError:
                counts[label] = None
    return counts


def readVersion(db_path: Path) -> int:
    with closing(sqlite3.connect(str(db_path))) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0])


def checkUpgrade(db_path: Path) -> bool:
    """写しで試し、前と後の件数を出す。全部同じなら True。"""
    with tempfile.TemporaryDirectory(prefix="er_encounter_check_") as folder:
        copy_path = Path(folder) / "encounters.db"
        copyDb(db_path, copy_path)
        version = readVersion(copy_path)
        if version >= SCHEMA_VERSION:
            print(f"この DB は、もう新しい形です(版 {version})")
            return True
        before = readCounts(copy_path, 0)
        started = time.perf_counter()
        openDb(copy_path).close()
        elapsed = time.perf_counter() - started
        after = readCounts(copy_path, 1)

    print(f"版 {version} から {SCHEMA_VERSION} にしました({elapsed:.1f} 秒)")
    all_same = True
    for label, old_count in before.items():
        new_count = after[label]
        # 前の版にない表は、0件になる
        is_same = (old_count or 0) == new_count
        all_same = all_same and is_same
        print(f"  {label}: {old_count or 0} → {new_count} {'同じ' if is_same else '違う'}")
    return all_same


def main(argv: list[str]) -> int:
    db_path = Path(argv[0]) if argv else getDbPath()
    if not db_path.is_file():
        print("DB がありません")
        return 1
    try:
        all_same = checkUpgrade(db_path)
    except (DbUpgradeError, SchemaVersionError, OSError, sqlite3.Error) as error:
        print(f"できませんでした: {error}")
        return 1
    print("結果: 問題は見つかりませんでした" if all_same else "結果: 件数が違います")
    print("元の DB は変えていません")
    return 0 if all_same else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
