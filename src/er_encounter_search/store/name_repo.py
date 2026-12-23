"""名前の辞書(game_names)の読み書き。"""

import sqlite3
from collections.abc import Mapping

from er_encounter_search.store import meta_repo

# 名前の種類
KIND_CHARACTER = "character"
KIND_ITEM = "item"
KIND_TRAIT = "trait"
KIND_SKILL = "skill"
KIND_MASTERY = "mastery"  # 熟練度(武器など)
KIND_TACTICAL = "tactical"  # 戦術スキル(番号は tacticalSkillGroup)


def joinCharacterName(column: str) -> str:
    """キャラの番号の列に、名前(cn.name)を付ける JOIN。名前を取得していない番号では NULL になる。"""
    return f"LEFT JOIN game_names cn ON cn.kind = '{KIND_CHARACTER}' AND cn.code = {column}"


def replaceGameNames(
    conn: sqlite3.Connection, names_by_kind: Mapping[str, Mapping[int, str]], l10n_path: str
) -> None:
    """名前をすべての種類で入れ替え、取り出し元の URL を記録する。

    names_by_kind にない種類の名前は消える。
    トランザクションは呼び出し側で張る(名前と URL が食い違わないようにするため)。
    """
    conn.execute("DELETE FROM game_names")
    conn.executemany(
        "INSERT INTO game_names(kind, code, name) VALUES (?, ?, ?)",
        [
            (kind, code, name)
            for kind, names in sorted(names_by_kind.items())
            for code, name in sorted(names.items())
        ],
    )
    meta_repo.setMeta(conn, meta_repo.META_L10N_PATH, l10n_path)


def replaceGameNamesOfKind(conn: sqlite3.Connection, kind: str, names: Mapping[int, str]) -> None:
    """1つの種類の名前だけを入れ替える。ほかの種類と、取り出し元の URL は変えない。"""
    conn.execute("DELETE FROM game_names WHERE kind = ?", (kind,))
    conn.executemany(
        "INSERT INTO game_names(kind, code, name) VALUES (?, ?, ?)",
        [(kind, code, name) for code, name in sorted(names.items())],
    )


def loadGameNames(conn: sqlite3.Connection, kind: str) -> dict[int, str]:
    rows = conn.execute("SELECT code, name FROM game_names WHERE kind = ?", (kind,)).fetchall()
    return {row["code"]: row["name"] for row in rows}


def countGameNames(conn: sqlite3.Connection, kind: str) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM game_names WHERE kind = ?", (kind,)).fetchone()[
        "n"
    ]


def loadCharacterNames(conn: sqlite3.Connection) -> dict[int, str]:
    return loadGameNames(conn, KIND_CHARACTER)


def countCharacterNames(conn: sqlite3.Connection) -> int:
    return countGameNames(conn, KIND_CHARACTER)
