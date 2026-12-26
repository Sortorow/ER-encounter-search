"""meta(名前と値の組)の読み書き。アカウントごとの記録は account_repo.py にある。"""

import json
import sqlite3

from er_encounter_search.api import own_stats
from er_encounter_search.store.db import toJson

# 試合詳細の取り直しを終えたときの、読み方の版(core/encounter_sync.py)
META_DETAIL_READ_VERSION = "detail_read_version"
# API に後から増えたキーの名前と型(JSON の辞書。値は残さない。api/own_stats.py)
META_UNKNOWN_FIELDS = "unknown_fields"
# 名前を取り出した言語データの URL。URL に版(日時)が入っているので、変わったら取り直す
META_L10N_PATH = "l10n_path"
# 言語データから取り出す名前の種類の版(core/game_names.py の NAMES_VERSION)。
# 種類を足したときは、URL が同じでも取り直す
META_L10N_NAMES_VERSION = "l10n_names_version"
# 戦術スキルの名前だけを更新できなかった印。次の同期で、ゲームデータの表だけを取り直す
# (core/game_names.py、PLAN_STATS.md 4.4節)
META_TACTICAL_NAMES_PENDING = "tactical_names_pending"
# 画面に表示するアカウント(store/account_repo.py)
META_SELECTED_ACCOUNT = "selected_account"
# 前の版の設定ファイルにあった自分の名前を、アカウントに移した印(core/accounts.py)
META_CONFIG_NICKNAME_MOVED = "config_nickname_moved"


def getMeta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else None


def setMeta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def deleteMeta(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM meta WHERE key = ?", (key,))


def loadUnknownFields(conn: sqlite3.Connection) -> dict[str, str]:
    """API に後から増えたキーの名前と型を返す。今の版が知っているキーは除く。"""
    text = getMeta(conn, META_UNKNOWN_FIELDS)
    if text is None:
        return {}
    return {
        key: type_name
        for key, type_name in json.loads(text).items()
        if not own_stats.isKnownKey(key)
    }


def recordUnknownFields(conn: sqlite3.Connection, fields: dict[str, str]) -> None:
    """知らないキーの名前と型を、これまでの記録に足す。増えていなければ書かない。"""
    recorded = loadUnknownFields(conn)
    merged = own_stats.mergeUnknownFields(recorded, fields)
    if merged != recorded:
        setMeta(conn, META_UNKNOWN_FIELDS, toJson(merged))
