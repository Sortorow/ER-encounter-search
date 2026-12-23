"""meta(同期の記録など、名前と値の組)の読み書き。"""

import json
import sqlite3

from er_encounter_search.api import own_stats
from er_encounter_search.store.db import toJson

# 試合一覧を最後まで読み切ったときの、読み方の版(core/my_games_sync.py)。今の版と違えば
# (まだ読み切っていないときを含む)、次の同期で最後まで読む
META_LIST_READ_VERSION = "list_read_version"
# 上の版にまとめる前の印。もう読まないので、一覧を読み切ったときに消す
LEGACY_LIST_READ_KEYS = ("my_games_backfill_done", "own_stats_backfill_done")
# 試合詳細の取り直しを終えたときの、読み方の版(core/encounter_sync.py)
META_DETAIL_READ_VERSION = "detail_read_version"
# API に後から増えたキーの名前と型(JSON の辞書。値は残さない。api/own_stats.py)
META_UNKNOWN_FIELDS = "unknown_fields"
META_LAST_SYNC_AT = "last_sync_at"
# 名前を取り出した言語データの URL。URL に版(日時)が入っているので、変わったら取り直す
META_L10N_PATH = "l10n_path"
# 言語データから取り出す名前の種類の版(core/game_names.py の NAMES_VERSION)。
# 種類を足したときは、URL が同じでも取り直す
META_L10N_NAMES_VERSION = "l10n_names_version"
# 戦術スキルの名前だけを更新できなかった印。次の同期で、ゲームデータの表だけを取り直す
# (core/game_names.py、PLAN_STATS.md 4.4節)
META_TACTICAL_NAMES_PENDING = "tactical_names_pending"
# データを削除した範囲(この日時より前の試合は削除済み)。「最新の情報を取得」は、この範囲の試合を
# 取り直さない。「同期」(全体)が最後まで読めたら消す(core/my_games_sync.py、core/data_deletion.py)
META_DELETED_BEFORE = "deleted_before"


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
