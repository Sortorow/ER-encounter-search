"""設定画面の入力のチェック(gui/settings_dialog.py の applySettingsForm)のテスト。画面は使わない。

画面を開いて保存する流れは test_gui_app.py で確かめる。
"""

import pytest

from er_encounter_search.config import AppConfig
from er_encounter_search.gui.settings_dialog import (
    MAX_UNKNOWN_FIELDS_SHOWN,
    SettingsForm,
    applySettingsForm,
    describeUnknownFields,
    formOf,
)
from er_encounter_search.setting_items import SettingError, formatNumber

BASE = AppConfig(
    my_nickname="Old",
    rate_per_sec=1.0,
    target_modes=[2, 3],
    api_key_file="D:/keys/key.txt",
    exclude_bots=True,
)


def form(**overrides) -> SettingsForm:
    values = {
        "my_nickname": "MyPlayer",
        "rate_per_sec": "1",
        "target_modes": frozenset({2, 3}),
        "exclude_bots": True,
        "write_log": True,
    }
    return {**values, **overrides}


def testValidFormUpdatesOnlyEditableItems():
    config = applySettingsForm(
        BASE,
        form(my_nickname="  MyPlayer ", rate_per_sec=" 0.5 ", exclude_bots=False),
    )
    # 前後の空白だけを取り除く(API は完全一致で、大文字と小文字を区別する)
    assert config.my_nickname == "MyPlayer"
    assert config.rate_per_sec == 0.5
    assert config.target_modes == [2, 3]
    assert config.exclude_bots is False
    # 画面にない項目はそのまま
    assert config.api_key_file == BASE.api_key_file
    # 元の設定は変えない
    assert BASE.my_nickname == "Old"


@pytest.mark.parametrize("nickname", ["", "   ", "　\t"])
def testEmptyNicknameIsRejected(nickname):
    with pytest.raises(SettingError, match="「自分のニックネーム」を入力"):
        applySettingsForm(BASE, form(my_nickname=nickname))


@pytest.mark.parametrize("rate_text", ["", "abc", "1,0"])
def testRateMustBeNumber(rate_text):
    with pytest.raises(SettingError, match="数値で入力"):
        applySettingsForm(BASE, form(rate_per_sec=rate_text))


@pytest.mark.parametrize("rate_text", ["0", "-1", "nan", "inf"])
def testRateMustBePositiveAndFinite(rate_text):
    with pytest.raises(SettingError, match="正の数"):
        applySettingsForm(BASE, form(rate_per_sec=rate_text))


@pytest.mark.parametrize("rate_text", ["0.05", "1.01", "10"])
def testRateOutsideGuiRangeIsRejected(rate_text):
    # 画面からは 0.1〜1.0(遅くする方向)だけ。打ち間違いで上限を超えないように
    with pytest.raises(SettingError, match="0.1〜1 で入力"):
        applySettingsForm(BASE, form(rate_per_sec=rate_text))


@pytest.mark.parametrize("rate_text", ["0.1", "1", "1.0"])
def testRateBoundariesAreAccepted(rate_text):
    assert applySettingsForm(BASE, form(rate_per_sec=rate_text)).rate_per_sec == float(rate_text)


def testRateAboveGuiRangeSetByCliIsKeptWhenUnchanged():
    # CLI で 2 にした値は、画面でそのまま保存できる(変えると範囲のチェックがかかる)
    base = AppConfig(my_nickname="Me", rate_per_sec=2.0)
    assert applySettingsForm(base, form(rate_per_sec=formatNumber(2.0))).rate_per_sec == 2.0
    with pytest.raises(SettingError):
        applySettingsForm(base, form(rate_per_sec="3"))


def testAtLeastOneModeIsRequired():
    with pytest.raises(SettingError, match="1つ以上"):
        applySettingsForm(BASE, form(target_modes=frozenset()))


def testModesAreSortedAndOtherModesInConfigAreKept():
    # 画面で選べない Cobalt(6)が設定ファイルにあれば、そのまま残す
    base = AppConfig(my_nickname="Me", target_modes=[6, 2, 3])
    config = applySettingsForm(base, form(target_modes=frozenset({3})))
    assert config.target_modes == [3, 6]


def testUnselectableModesFromFormAreIgnored():
    config = applySettingsForm(BASE, form(target_modes=frozenset({2, 6})))
    assert config.target_modes == [2]


@pytest.mark.parametrize(("rate", "expected"), [(1.0, "1"), (0.5, "0.5"), (2.0, "2")])
def testFormatNumber(rate, expected):
    assert formatNumber(rate) == expected


def testFormOfMatchesUnchangedDialog():
    # 画面を開いたまま何も変えなければ、保存していない変更はない
    assert formOf(BASE) == form(my_nickname="Old")
    assert formOf(AppConfig(target_modes=[3, 6]))["target_modes"] == frozenset({3})
    assert formOf(AppConfig())["my_nickname"] == ""


def testSavingKeepsUnknownItemsAndClearsProblems():
    base = AppConfig(my_nickname="Me", extras={"future_option": 1}, problems=("直したこと",))
    config = applySettingsForm(base, form())
    assert config.extras == {"future_option": 1}
    assert config.problems == ()


def testDescribeUnknownFieldsLimitsTheNames():
    assert describeUnknownFields({"b": "list", "a": "int"}) == "2 件: a(整数)、b(配列)"
    many = {f"key{index:02d}": "newtype" for index in range(MAX_UNKNOWN_FIELDS_SHOWN + 3)}
    text = describeUnknownFields(many)
    assert text.startswith(f"{len(many)} 件: key00(newtype)、")
    assert text.endswith("、ほか 3 件")
