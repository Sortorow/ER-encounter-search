"""方式A: ローカル検索。docs/PLAN.md 4.3節。

- 入力を normalizeNickname で正規化し、部分一致で探す(問い合わせは store/participant_repo.py)。
- exclude_bots が True なら、bot の行(mlbot か isMLBot が true)を除く。
- キャラで絞り込むときは、その人がそのキャラを使っていた試合だけで数える(PLAN.md 4.4節)。
- 並べ替えは、クエリの中で行う(上限の人数で切る前に並べるため。PLAN.md 4.3節)。
"""

import sqlite3
from collections.abc import Collection

from er_encounter_search.core.character_match import CharacterChoice, sortChoices
from er_encounter_search.normalize import normalizeNickname
from er_encounter_search.store import participant_repo
from er_encounter_search.store.participant_repo import PlayerSummary

DEFAULT_LIMIT = 200
# 既定の並べ方: 最後に会った日時の新しい順
DEFAULT_SORT = (participant_repo.SORT_LAST_MET, True)


def searchPlayers(
    conn: sqlite3.Connection,
    query: str,
    *,
    account_id: int | None,
    exclude_bots: bool,
    limit: int = DEFAULT_LIMIT,
    character_nums: Collection[int] | None = None,
    sort: tuple[str, bool] = DEFAULT_SORT,
) -> list[PlayerSummary]:
    """ニックネームの一部とキャラで検索し、ニックネーム単位の要約を返す。

    account_id は、自分のこのアカウントの試合だけを数えるとき(None なら、すべてのアカウント)。
    character_nums を渡すと、その人がそのキャラのどれかを使っていた試合だけを数える
    (味方と敵の回数、最後に会った日時も、その試合だけのもの)。空なら何も返さない。
    並び順は、入力と完全に一致する名前(正規化後)を先頭にし、残りは sort(列, 大きい順か)の順。
    値が同じ人は、最後に会った日時の新しい順、名前の順。並べてから limit 人で切る。
    ニックネームの入力が空(正規化後)なら、キャラだけで探す。キャラも渡さなければ、何も返さない。
    """
    normalized = normalizeNickname(query)
    if not normalized and not character_nums:
        return []
    return participant_repo.findPlayers(
        conn,
        normalized,
        account_id=account_id,
        exclude_bots=exclude_bots,
        limit=limit,
        character_nums=character_nums,
        sort=sort,
    )


def listEncounterCharacters(
    conn: sqlite3.Connection, *, account_id: int | None, exclude_bots: bool
) -> list[CharacterChoice]:
    """参加者が使っていたキャラ(キャラの欄の候補)を、名前の順に返す。

    名前を取得していないキャラは、番号を名前の代わりにして、最後に並べる。
    """
    names = participant_repo.loadUsedCharacters(
        conn, account_id=account_id, exclude_bots=exclude_bots
    )
    choices = [CharacterChoice(number, name or str(number)) for number, name in names.items()]
    return sortChoices(choices, named={number for number, name in names.items() if name})
