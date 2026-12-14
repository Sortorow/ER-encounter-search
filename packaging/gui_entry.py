"""exe の入口(PyInstaller 用)。docs/PLAN.md A5-1。

exe をダブルクリックすると、画面(方式A の検索と同期)を開く。
CLI は exe にしない(python -m er_encounter_search で使う)。
"""

import sys

from er_encounter_search.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
