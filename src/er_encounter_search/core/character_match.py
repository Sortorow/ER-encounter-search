"""プレイヤー検索のキャラの欄: 候補と絞り込み。docs/PLAN.md 4.3節、4.4節。

- 文字の違い: 全角と半角、大文字と小文字、ひらがなとカタカナを区別しない。空白と「・」は無視する。
- 候補(suggestCharacters): 名前の先頭が合うキャラを先に、途中に含むキャラを後に。
  それぞれの中では、渡した順(名前の順)のまま。
- 絞り込み(resolveCharacterFilter): 入力が名前と完全に合えば、そのキャラだけ。
  そうでなければ、名前の一部に合うキャラ全部(ある名前が別のキャラの名前に含まれるときに、
  候補で選んだキャラ以外が混ざらないように、完全に合う名前を優先する)。
"""

import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# ひらがな(ぁ〜ゖ、ゝ、ゞ)を、カタカナ(ァ〜ヶ、ヽ、ヾ)にする表
_HIRAGANA_TO_KATAKANA = {code: code + 0x60 for code in range(0x3041, 0x3097)} | {
    0x309D: 0x30FD,
    0x309E: 0x30FE,
}
# 比べるときに無視する文字(NFKC の後なので、全角の空白と半角の「･」は、ここに含まれる形になる)
_IGNORED = str.maketrans("", "", " ・")


@dataclass(frozen=True)
class CharacterChoice:
    """キャラの欄の候補。label は画面に出す名前(名前を取得していなければ番号)。"""

    character_num: int
    label: str


def normalizeCharacterText(text: str) -> str:
    """キャラの名前と入力を比べるための形にする。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return normalized.translate(_HIRAGANA_TO_KATAKANA).translate(_IGNORED).strip()


def sortChoices(choices: Iterable[CharacterChoice], *, named: set[int]) -> list[CharacterChoice]:
    """名前の順(おおむね五十音順)に並べる。

    名前を取得していないキャラ(named にない)は、最後に番号の順で並べる。
    """
    return sorted(
        choices,
        key=lambda choice: (
            choice.character_num not in named,
            normalizeCharacterText(choice.label) if choice.character_num in named else "",
            choice.character_num,
        ),
    )


def suggestCharacters(choices: Sequence[CharacterChoice], text: str) -> list[CharacterChoice]:
    """入力に合う候補。入力が空なら、全部を渡した順のまま返す。"""
    key = normalizeCharacterText(text)
    if not key:
        return list(choices)
    prefix: list[CharacterChoice] = []
    inside: list[CharacterChoice] = []
    for choice in choices:
        name = normalizeCharacterText(choice.label)
        if name.startswith(key):
            prefix.append(choice)
        elif key in name:
            inside.append(choice)
    return prefix + inside


def resolveCharacterFilter(choices: Sequence[CharacterChoice], text: str) -> tuple[int, ...] | None:
    """キャラの欄の入力から、絞り込むキャラの番号を決める。

    入力が空なら None(すべてのキャラ)。合うキャラがなければ、空のタプル(誰も出さない)。
    """
    key = normalizeCharacterText(text)
    if not key:
        return None
    exact = tuple(
        choice.character_num for choice in choices if normalizeCharacterText(choice.label) == key
    )
    if exact:
        return exact
    return tuple(choice.character_num for choice in suggestCharacters(choices, text))
