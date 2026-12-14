import pytest

from er_encounter_search.text_table import displayWidth, formatTable


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("abc", 3),
        ("日本語", 6),
        ("한국어", 6),
        ("ﾌﾟﾚｲﾔｰ", 6),  # 半角カタカナは1文字分
        ("ＡＢ", 4),  # 全角の英字は2文字分
        ("é", 1),  # 結合文字は幅0
        ("", 0),
    ],
)
def testDisplayWidth(text, expected):
    assert displayWidth(text) == expected


def testFormatTableRejectsRowWithWrongColumnCount():
    with pytest.raises(ValueError):
        formatTable(["a", "b"], [["1"]])


def testFormatTableAlignsWideCharacters():
    lines = formatTable(["名前", "数"], [["日本", "1"], ["ab", "10"]], right_aligned={1})
    assert lines == [
        "名前  数",
        "----  --",
        "日本   1",
        "ab    10",
    ]
