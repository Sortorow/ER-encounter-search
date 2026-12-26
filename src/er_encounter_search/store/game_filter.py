"""自分の試合を絞り込む条件。docs/PLAN.md 2.2節。

試合の履歴、ビルド、成績、データの削除は、どれもこの型で絞り込む。SQL の条件は、ここだけで作る。
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class GameFilter:
    """自分の試合を絞り込む条件。None は、その条件で絞り込まないこと。

    日時は、オフセット付きの ISO 8601。始まりは含み、終わりは含まない(シーズンのように、
    終わりが次の始まりと同じ日時でも、試合が両方に入らないようにするため)。
    """

    account_id: int | None  # このアカウントの試合だけ。渡し忘れないように、既定値は付けない
    modes: Collection[int] | None = None  # このモードの試合だけ。空なら、どの試合も当てはまらない
    since: str | None = None  # この日時以降に始まった試合だけ
    until: str | None = None  # この日時より前に始まった試合だけ
    character_num: int | None = None  # 自分がこのキャラを使った試合だけ
    max_rank: int | None = None  # 自分の順位がこの順位以内の試合だけ。順位がない試合は除く
    excluded_modes: Collection[int] = ()  # このモードの試合を除く(modes にあっても除く)

    def toSql(self) -> tuple[list[str], dict[str, object]]:
        """games(別名 g)と account_games(別名 a)の条件の式と、その値(名前付き)。

        日時は、文字列ではなく unixepoch() で比べる(オフセットの違う値が混ざっても正しくなる)。
        """
        conditions: list[str] = []
        params: dict[str, object] = {}
        if self.account_id is not None:
            conditions.append("a.account_id = :account_id")
            params["account_id"] = self.account_id
        if self.modes is not None:
            conditions.append(f"g.matching_mode IN ({_placeholders('mode', self.modes, params)})")
        if self.excluded_modes:
            names = _placeholders("excluded_mode", self.excluded_modes, params)
            conditions.append(f"g.matching_mode NOT IN ({names})")
        if self.since is not None:
            conditions.append("unixepoch(g.start_dtm) >= unixepoch(:since)")
            params["since"] = self.since
        if self.until is not None:
            conditions.append("unixepoch(g.start_dtm) < unixepoch(:until)")
            params["until"] = self.until
        if self.character_num is not None:
            conditions.append("a.character_num = :my_character_num")
            params["my_character_num"] = self.character_num
        if self.max_rank is not None:
            conditions.append("a.game_rank <= :max_rank")
            params["max_rank"] = self.max_rank
        return conditions, params


def _placeholders(prefix: str, numbers: Collection[int], params: dict[str, object]) -> str:
    """IN の中に並べる名前(「:mode0, :mode1」)を作り、値を params に足す。"""
    names = []
    for index, number in enumerate(sorted(set(numbers))):
        params[f"{prefix}{index}"] = number
        names.append(f":{prefix}{index}")
    return ", ".join(names)


def whereClause(conditions: Sequence[str]) -> str:
    """条件をすべて満たす WHERE 句。条件がなければ空の文字列。"""
    return f"WHERE {' AND '.join(conditions)}" if conditions else ""
