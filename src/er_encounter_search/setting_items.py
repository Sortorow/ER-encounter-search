"""設定の1項目を定義するための部品。docs/PLAN.md 2.3節。

config.AppConfig の各フィールドに、settingField() で「既定値、確かめ方、画面の文、CLI の引数」を
まとめて書く。次のところは、その定義を順に見て動くので、項目を足すときに直すのは AppConfig だけで
済む。
- 設定ファイルの読み込みと保存(config.py)
- 設定の画面(gui/settings_dialog.py)
- CLI の config コマンド(__main__.py)
- ログに出す設定の一覧(config.describeForLog)

今までにない種類の値(日付など)の項目を足すときだけ、ここに SettingItem の派生クラスを足し、
設定の画面に、その入力欄の作り方を足す。
"""

import copy
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, fields
from typing import Any

# dataclass のフィールドの metadata に、項目の定義を入れるときの名前
_ITEM_KEY = "setting_item"
NOT_SET_LABEL = "(未設定)"

# 画面の入力欄の値(文字の欄は str、チェックは bool、複数から選ぶ欄は選んだ番号の集まり)
type FormValue = str | bool | frozenset[int]


class SettingError(Exception):
    """設定の値が不正。メッセージは、項目の名前に続けて読める文(「正の数にしてください」など)か、
    画面にそのまま出せる文(fromForm のとき)。値そのものは入れない。"""


def formatNumber(value: float) -> str:
    """数を短く書く(1.0 は「1」、0.5 は「0.5」)。"""
    return f"{value:g}"


@dataclass(frozen=True, kw_only=True)
class SettingItem:
    """設定の1項目。値の種類ごとに派生クラスを作る。

    label: 画面の見出し。
    note: 画面で、入力欄の下に出す説明。
    in_form: 設定の画面に出すか。
    cli_help: CLI の config コマンドの引数の説明。None なら引数を作らない。
    is_private: 値に、名前やパスなどの個人の情報が入るか。True なら、値をログに書かない。
    """

    label: str
    note: str = ""
    in_form: bool = True
    cli_help: str | None = None
    is_private: bool = False

    def read(self, raw: object) -> Any:
        """設定ファイルの値を確かめて返す。不正なら SettingError。"""
        raise NotImplementedError

    def toForm(self, value: Any) -> FormValue:
        """画面の入力欄に出す値。"""
        raise NotImplementedError

    def fromForm(self, form_value: FormValue, current: Any) -> Any:
        """画面の入力を確かめて返す。不正なら SettingError。current は、今の設定の値。"""
        raise NotImplementedError

    def fromCli(self, text: str) -> Any:
        """CLI の引数を確かめて返す。不正なら SettingError。"""
        raise NotImplementedError

    def cliChoices(self) -> tuple[str, ...] | None:
        """CLI の引数で選べる値。None なら自由に書ける。"""
        return None

    def describe(self, value: Any) -> str:
        """値を、端末やログに出す文にする。"""
        return str(value)

    def noteFor(self, value: Any) -> str:
        """今の値に合わせた、画面の説明。"""
        return self.note


@dataclass(frozen=True, kw_only=True)
class TextItem(SettingItem):
    """文字列。前後の空白は取り除く。空なら None(未設定)。"""

    width: int = 32
    # 画面で空にできないとき、空なら出す文
    required_message: str | None = None

    def read(self, raw: object) -> str | None:
        if raw is None:
            return None
        if not isinstance(raw, str):
            raise SettingError("文字列にしてください")
        return raw.strip() or None

    def toForm(self, value: str | None) -> str:
        return value or ""

    def fromForm(self, form_value: FormValue, current: str | None) -> str | None:
        text = self.read(form_value)
        if text is None and self.required_message is not None:
            raise SettingError(self.required_message)
        return text

    def fromCli(self, text: str) -> str | None:
        return self.read(text)

    def describe(self, value: str | None) -> str:
        return value or NOT_SET_LABEL


@dataclass(frozen=True, kw_only=True)
class NumberItem(SettingItem):
    """正の数。

    form_min、form_max: 画面から入れられる範囲。設定ファイルや CLI では、これより外も使える。
    画面でも、今の値を変えなければ、そのまま保存できる。
    """

    form_min: float
    form_max: float
    width: int = 8

    def read(self, raw: object) -> float:
        # bool は int の派生クラスなので除く。NaN と無限大(json は読める)も除く
        if (
            isinstance(raw, bool)
            or not isinstance(raw, (int, float))
            or not math.isfinite(raw)
            or raw <= 0
        ):
            raise SettingError("正の数にしてください")
        return float(raw)

    def toForm(self, value: float) -> str:
        return formatNumber(value)

    def fromForm(self, form_value: FormValue, current: float) -> float:
        try:
            value = float(str(form_value).strip())
        except ValueError:
            raise SettingError(f"「{self.label}」は、数値で入力してください") from None
        if not math.isfinite(value) or value <= 0:
            raise SettingError(f"「{self.label}」は、正の数で入力してください")
        if value != current and not self.form_min <= value <= self.form_max:
            raise SettingError(
                f"「{self.label}」は、{formatNumber(self.form_min)}〜{formatNumber(self.form_max)} "
                "で入力してください"
            )
        return value

    def fromCli(self, text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            raise SettingError("正の数にしてください") from None
        return self.read(value)

    def describe(self, value: float) -> str:
        return formatNumber(value)


@dataclass(frozen=True, kw_only=True)
class FlagItem(SettingItem):
    """する/しない。"""

    def read(self, raw: object) -> bool:
        if not isinstance(raw, bool):
            raise SettingError("true か false にしてください")
        return raw

    def toForm(self, value: bool) -> bool:
        return value

    def fromForm(self, form_value: FormValue, current: bool) -> bool:
        return self.read(form_value)

    def fromCli(self, text: str) -> bool:
        return text == "on"

    def cliChoices(self) -> tuple[str, ...]:
        return ("on", "off")

    def describe(self, value: bool) -> str:
        return "on" if value else "off"


@dataclass(frozen=True, kw_only=True)
class ChoicesItem(SettingItem):
    """番号の一覧から、いくつか選ぶ。

    choices: 画面で選べる番号。設定ファイルにほかの番号があれば、画面で保存しても残す。
    names: 番号の名前。
    """

    choices: tuple[int, ...]
    names: Mapping[int, str]

    def read(self, raw: object) -> list[int]:
        if not isinstance(raw, list) or not all(
            isinstance(value, int) and not isinstance(value, bool) for value in raw
        ):
            raise SettingError("整数の配列にしてください")
        return list(raw)

    def _others(self, value: list[int]) -> list[int]:
        return [number for number in value if number not in self.choices]

    def toForm(self, value: list[int]) -> frozenset[int]:
        return frozenset(number for number in self.choices if number in value)

    def fromForm(self, form_value: FormValue, current: list[int]) -> list[int]:
        selected = form_value if isinstance(form_value, frozenset) else frozenset[int]()
        numbers = sorted(selected & set(self.choices) | set(self._others(current)))
        if not numbers:
            raise SettingError(f"「{self.label}」を1つ以上選んでください")
        return numbers

    def describe(self, value: list[int]) -> str:
        return "、".join(self.names.get(number, str(number)) for number in value) or "(なし)"

    def noteFor(self, value: list[int]) -> str:
        others = self._others(value)
        if not others:
            return self.note
        return f"{self.note}\n設定ファイルで指定した {self.describe(others)} は、そのまま残します"


def settingField(default: Any, item: SettingItem) -> Any:
    """dataclass のフィールドを、項目の定義を付けて作る。"""
    # 配列の既定値を、設定ごとに別のものにするため、写して使う
    return field(default_factory=lambda: copy.copy(default), metadata={_ITEM_KEY: item})


def iterSettings(config: Any) -> Iterator[tuple[str, SettingItem]]:
    """設定(dataclass か、その値)の、(名前, 項目の定義) を順に返す。"""
    for config_field in fields(config):
        item = config_field.metadata.get(_ITEM_KEY)
        if item is not None:
            yield config_field.name, item
