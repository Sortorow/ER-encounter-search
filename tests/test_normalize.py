import pytest

from er_encounter_search.core.normalize import normalizeNickname


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Player01", "player01"),
        ("ＰＬＡＹＥＲ０１", "player01"),  # 全角の英数字
        ("  Player01 ", "player01"),  # 前後の空白
        ("ﾌﾟﾚｲﾔｰ", "プレイヤー"),  # 半角カタカナ
        ("ひらがなカタカナ漢字", "ひらがなカタカナ漢字"),
        ("한국어닉네임", "한국어닉네임"),  # 韓国語
        ("Straße", "strasse"),  # casefold は lower より広く大文字と小文字をそろえる
        ("a_b%c", "a_b%c"),  # 記号はそのまま(LIKE のエスケープは検索側で行う)
    ],
)
def testNormalizeNickname(raw, expected):
    assert normalizeNickname(raw) == expected
