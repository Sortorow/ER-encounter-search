"""キャラの欄の候補と絞り込み(core/character_match.py)のテスト。名前はすべて偽のもの。"""

import pytest

from er_encounter_search.core.character_match import (
    CharacterChoice,
    normalizeCharacterText,
    resolveCharacterFilter,
    sortChoices,
    suggestCharacters,
)

# 名前の順に並べた候補(「ジャン」は「ジャンボ」の名前に含まれる)
CHOICES = [
    CharacterChoice(1, "アカネ"),
    CharacterChoice(2, "ジャン"),
    CharacterChoice(3, "ジャンボ"),
    CharacterChoice(4, "ミジャナ"),
    CharacterChoice(5, "ラン・リー"),
]


def labels(choices) -> list[str]:
    return [choice.label for choice in choices]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("じゃんぼ", "ジャンボ"),  # ひらがなはカタカナにする
        ("ｼﾞｬﾝﾎﾞ", "ジャンボ"),  # 半角カナ
        ("ゝゞ", "ヽヾ"),
        ("ラン・リー", "ランリー"),  # 「・」は無視する
        ("ﾗﾝ･ﾘｰ", "ランリー"),  # 半角の「･」も
        ("  ラン　リー ", "ランリー"),  # 半角と全角の空白も
        ("ＡＢｃ", "abc"),  # 全角の英字と大文字
    ],
)
def testNormalizeCharacterText(text, expected):
    assert normalizeCharacterText(text) == expected


def testSuggestPutsPrefixMatchesFirst():
    # 先頭が合う「ジャン」「ジャンボ」を先に、途中に含む「ミジャナ」を後に
    assert labels(suggestCharacters(CHOICES, "じゃ")) == ["ジャン", "ジャンボ", "ミジャナ"]
    assert labels(suggestCharacters(CHOICES, "ランリ")) == ["ラン・リー"]
    assert suggestCharacters(CHOICES, "ン") == [CHOICES[1], CHOICES[2], CHOICES[4]]


@pytest.mark.parametrize("text", ["", "  ", "・"])
def testSuggestWithBlankTextReturnsAll(text):
    assert suggestCharacters(CHOICES, text) == CHOICES


def testSuggestNoMatch():
    assert suggestCharacters(CHOICES, "ゾ") == []


def testResolveBlankIsAllCharacters():
    assert resolveCharacterFilter(CHOICES, "") is None
    assert resolveCharacterFilter(CHOICES, " ") is None


def testResolveExactNameOnlyThatCharacter():
    # 「ジャン」は「ジャンボ」にも含まれるが、名前と完全に合うので「ジャン」だけ
    assert resolveCharacterFilter(CHOICES, "ジャン") == (2,)
    assert resolveCharacterFilter(CHOICES, "じゃん") == (2,)


def testResolvePartialTextAllMatchingCharacters():
    assert resolveCharacterFilter(CHOICES, "じゃ") == (2, 3, 4)


def testResolveNoMatchIsEmpty():
    assert resolveCharacterFilter(CHOICES, "ゾ") == ()


def testSortChoicesByNameThenUnnamedByNumber():
    choices = [
        CharacterChoice(9, "9"),
        CharacterChoice(3, "ミジャナ"),
        CharacterChoice(7, "7"),
        CharacterChoice(1, "あかね"),  # ひらがなでも、カタカナと同じ位置に並ぶ
        CharacterChoice(2, "カズマ"),
    ]
    result = sortChoices(choices, named={1, 2, 3})
    assert [choice.character_num for choice in result] == [1, 2, 3, 7, 9]
