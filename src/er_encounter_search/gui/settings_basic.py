"""設定のウィンドウの「基本」の欄。設定の項目の入力欄と、APIキー、API の新しい項目。

- 項目: config.AppConfig の定義(setting_items.py)を順に見て、入力欄を作る。項目を足すときに、
  ここを直すことはない(今までにない種類の値のときだけ、makeFormField に入力欄の作り方を足す)。
- API の新しい項目: このアプリが知らないキーが API の応答に増えていたら、名前と型を出す(値は
  保存していない)。なければ欄も出さない。作った人に知らせてもらうためのもの
  (docs/PLAN_REFACTORING.md の R1-5)。
- APIキーは、見つかったかどうかと、どこから読んだかだけを出す。値は表示せず、入力欄も作らない。
"""

import tkinter as tk
from collections.abc import Mapping
from dataclasses import replace
from tkinter import ttk
from typing import Protocol

from er_encounter_search.config import AppConfig
from er_encounter_search.gui.settings_layout import SettingsLayout
from er_encounter_search.setting_items import (
    ChoicesItem,
    FlagItem,
    FormValue,
    NumberItem,
    SettingItem,
    TextItem,
    iterSettings,
)

# API の新しい項目を、名前で出す数。これより多ければ、残りは数だけを出す
MAX_UNKNOWN_FIELDS_SHOWN = 20
FIELD_TYPE_LABELS = {
    "int": "整数",
    "float": "小数",
    "bool": "真偽値",
    "str": "文字列",
    "list": "配列",
    "dict": "辞書",
    "null": "値なし",
}

# 設定の画面の入力({項目の名前: 入力欄の値})
type SettingsForm = dict[str, FormValue]


class FormField(Protocol):
    """設定の1項目の入力欄。"""

    widget: tk.Widget

    def get(self) -> FormValue: ...

    def set(self, value: FormValue) -> None: ...


class EntryField:
    """文字や数を入れる欄。"""

    def __init__(self, parent: tk.Misc, width: int):
        self._var = tk.StringVar(parent)
        self.widget: tk.Widget = ttk.Entry(parent, textvariable=self._var, width=width)

    def get(self) -> FormValue:
        return self._var.get()

    def set(self, value: FormValue) -> None:
        self._var.set(str(value))


class FlagField:
    """1つのチェック。見出しは、チェックの右に出す。"""

    def __init__(self, parent: tk.Misc, label: str):
        self._var = tk.BooleanVar(parent)
        self.widget: tk.Widget = ttk.Checkbutton(parent, text=label, variable=self._var)

    def get(self) -> FormValue:
        return self._var.get()

    def set(self, value: FormValue) -> None:
        self._var.set(bool(value))


class ChoicesField:
    """いくつか選ぶチェック。横に並べる。"""

    def __init__(self, parent: tk.Misc, item: ChoicesItem):
        self.widget: tk.Widget = ttk.Frame(parent)
        self._vars = {number: tk.BooleanVar(parent) for number in item.choices}
        for column, (number, var) in enumerate(self._vars.items()):
            ttk.Checkbutton(
                self.widget, text=item.names.get(number, str(number)), variable=var
            ).grid(row=0, column=column, padx=(0, 12))

    def get(self) -> FormValue:
        return frozenset(number for number, var in self._vars.items() if var.get())

    def set(self, value: FormValue) -> None:
        selected = value if isinstance(value, frozenset) else frozenset[int]()
        for number, var in self._vars.items():
            var.set(number in selected)


def makeFormField(parent: tk.Misc, item: SettingItem) -> FormField:
    """項目の種類に合わせて、入力欄を作る。"""
    match item:
        case TextItem() | NumberItem():
            return EntryField(parent, item.width)
        case FlagItem():
            return FlagField(parent, item.label)
        case ChoicesItem():
            return ChoicesField(parent, item)
    raise TypeError(f"入力欄の作り方が決まっていない種類です: {type(item).__name__}")


def describeUnknownFields(fields: Mapping[str, str]) -> str:
    """API の新しい項目の一覧(「2 件: fooCount(整数)、barList(配列)」など)。"""
    names = [
        f"{key}({FIELD_TYPE_LABELS.get(type_name, type_name)})"
        for key, type_name in sorted(fields.items())
    ]
    shown = "、".join(names[:MAX_UNKNOWN_FIELDS_SHOWN])
    rest = len(names) - MAX_UNKNOWN_FIELDS_SHOWN
    return f"{len(names)} 件: {shown}" + (f"、ほか {rest} 件" if rest > 0 else "")


def formOf(config: AppConfig) -> SettingsForm:
    """その設定を画面に出したときの入力(保存していない変更があるかを比べるため)。"""
    return {
        name: item.toForm(getattr(config, name))
        for name, item in iterSettings(config)
        if item.in_form
    }


def applySettingsForm(base: AppConfig, form: SettingsForm) -> AppConfig:
    """入力を確かめて、base を元にした新しい設定を返す。不正なら SettingError。

    画面にない項目(api_key_file、選べないモード、このアプリが知らない項目)は base の値を残す。
    """
    values = {
        name: item.fromForm(form[name], getattr(base, name))
        for name, item in iterSettings(base)
        if name in form
    }
    # 保存すると、不正だった項目も正しい値で書き直される
    return replace(base, **values, problems=())


class BasicSection:
    """「基本」の欄。fields は、項目の名前ごとの入力欄。"""

    def __init__(
        self,
        layout: SettingsLayout,
        *,
        config: AppConfig,
        api_key_status: str,
        unknown_fields: Mapping[str, str],
    ):
        self.fields: dict[str, FormField] = {}
        self.unknown_fields_label: ttk.Label | None = None
        for name, item in iterSettings(config):
            if item.in_form:
                self._addField(layout, name, item, getattr(config, name))
        layout.addSeparator()
        # APIキーは表示だけ(見つかった場所だけで、値は出さない)
        layout.addLabel("APIキー:")
        layout.addText(api_key_status)
        if unknown_fields:
            layout.addLabel("API の新しい項目:")
            self.unknown_fields_label = layout.addText(describeUnknownFields(unknown_fields))
            layout.addNote("このアプリがまだ知らない項目です。値は保存していません")

    def _addField(
        self, layout: SettingsLayout, name: str, item: SettingItem, value: object
    ) -> None:
        field = makeFormField(layout.frame, item)
        field.set(item.toForm(value))
        self.fields[name] = field
        # チェックは、見出しをチェックの右に出すので、見出しの列から置く
        is_flag = isinstance(item, FlagItem)
        if not is_flag:
            layout.addLabel(f"{item.label}:")
        layout.addWidget(field.widget, whole_row=is_flag, pady=2)
        note = item.noteFor(value)
        if note and is_flag:
            # チェックの文字の始まりに合わせて、字下げする
            layout.addNote(note, whole_row=True, padx=(20, 0))
        elif note:
            layout.addNote(note)

    def focusFirst(self) -> None:
        """初めの入力欄に、カーソルを置く。"""
        first_field = next(iter(self.fields.values()), None)
        if first_field is not None:
            first_field.widget.focus_set()

    def form(self) -> SettingsForm:
        return {name: field.get() for name, field in self.fields.items()}

    def show(self, config: AppConfig) -> None:
        """入力欄を、その設定の値にする。"""
        for name, value in formOf(config).items():
            self.fields[name].set(value)
