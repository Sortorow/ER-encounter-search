"""設定画面(A4-2)。docs/PLAN.md 3章。

- 項目: config.AppConfig の定義(setting_items.py)を順に見て、入力欄を作る。項目を足すときに、
  ここを直すことはない(今までにない種類の値のときだけ、makeFormField に入力欄の作り方を足す)。
  1秒あたりのリクエスト数は、画面からは 0.1〜1(遅くする方向)だけを受け付ける。
- 設定ファイルに不正な項目があれば(既定値で動いている)、何を直したかを下に出す。保存すると直る。
- API の新しい項目: このアプリが知らないキーが API の応答に増えていたら、名前と型を出す(値は
  保存していない)。なければ欄も出さない。作った人に知らせてもらうためのもの
  (docs/PLAN_REFACTORING.md の R1-5)。
- APIキーは、見つかったかどうかと、どこから読んだかだけを出す。値は表示せず、入力欄も作らない。
- データの削除(A6): 「N 日より前の試合」か「すべての試合」を、確認してから消す。設定の保存とは
  別で、[削除...] を押して確認したときに、すぐ消す(core/data_deletion.py)。
- 保存先(docs/PLAN.md 13章「保存先を変える機能」): 設定ファイルと DB を置くフォルダ。
  [フォルダを開く] でエクスプローラーで開き、[変更...]、[exe と同じ場所]、[既定の場所] で変える。
  データの削除と同じく、設定の保存とは別で、確認したときにすぐ変える(移す処理は app.py と
  core/data_move.py)。変えた後は、入力欄を新しい保存先の設定で読み直す。
- 今の保存先のデータを開けないとき(data_dir_error)は、保存先の欄だけを出す。別のフォルダを選ぶと、
  そこにあるデータか、空の状態から始められる(今のデータには触らない)。変えたら閉じる。
- [ライセンス...] で、このツールと使っているソフトウェアのライセンスを出す(gui/license_dialog.py)。
"""

import os
import sqlite3
import tkinter as tk
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont
from typing import Protocol

from er_encounter_search.config import (
    AppConfig,
    ConfigError,
    getConfigPath,
    isSameDir,
    loadConfig,
    saveConfig,
)
from er_encounter_search.core.data_deletion import (
    DEFAULT_OLDER_THAN_DAYS,
    DeletionRange,
    DeletionRangeError,
    DeletionSummary,
    parseOlderThanDays,
)
from er_encounter_search.core.data_move import (
    DataDirChange,
    DataMoveError,
    describeChange,
    describeMoveConfirmation,
    describeStartNewConfirmation,
    describeUseExistingConfirmation,
    hasData,
)
from er_encounter_search.display import (
    describeDeletionConfirmation,
    describeDeletionResult,
    describeDeletionTarget,
)
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.gui.license_dialog import LicenseDialog
from er_encounter_search.gui.window_grab import GrabWhenVisible
from er_encounter_search.setting_items import (
    ChoicesItem,
    FlagItem,
    FormValue,
    NumberItem,
    SettingError,
    SettingItem,
    TextItem,
    iterSettings,
)
from er_encounter_search.store.sync_lock import SyncLockedError

# 説明の文を折り返す幅(全角の文字数)
NOTE_WIDTH_CHARS = 38
# 削除の範囲の選択肢
DELETION_OLDER = "older"
DELETION_ALL = "all"
DELETION_CONFIRM_TITLE = "データの削除"
DATA_DIR_CONFIRM_TITLE = "保存先の変更"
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
DATA_DIR_NOTE = "設定ファイル(config.json)、DB(encounters.db)、ログを置くフォルダです"
DATA_DIR_ONLY_NOTE = (
    "別のフォルダに変えると、そこにあるデータか、空の状態から始められます\n"
    "今の保存先のデータは、消さずに残します"
)
UNKNOWN_DATA_DIR_LABEL = "(分かりません)"

type PreviewDeletion = Callable[[DeletionRange], DeletionSummary]
type DeleteData = Callable[[DeletionRange], DeletionSummary]
# (題名, 本文) を受け取り、[はい] なら True を返す
type Confirm = Callable[[str, str], bool]
# 設定の画面の入力({項目の名前: 入力欄の値})
type SettingsForm = dict[str, FormValue]
# (新しい保存先, move=今のデータを移すか) を受け取り、保存先を変える
type ChangeDataDir = Callable[..., DataDirChange]
# 初めに開くフォルダを受け取り、選んだフォルダを返す(やめたら None)
type ChooseDir = Callable[[Path], Path | None]
type OpenFolder = Callable[[Path], None]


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


def chooseDirWithDialog(parent: tk.Misc, initial_dir: Path) -> Path | None:
    """フォルダを選ぶダイアログを出す。やめたら None。"""
    chosen = filedialog.askdirectory(
        parent=parent, initialdir=str(initial_dir), title="保存先のフォルダを選ぶ", mustexist=False
    )
    return Path(chosen) if chosen else None


def openFolderInExplorer(folder: Path) -> None:
    """フォルダを、エクスプローラー(Windows 以外では既定のファイルの画面)で開く。"""
    if hasattr(os, "startfile"):
        os.startfile(folder)
    else:
        webbrowser.open(folder.as_uri())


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


class SettingsDialog:
    """設定のウィンドウ。開いている間は、元の画面を操作できない。

    保存に成功したら on_saved(新しい設定) を呼んで閉じる。設定は data_dir(今の保存先)に保存する。
    preview_deletion と delete_data を渡すと、データの削除の欄を出す。delete_data は、
    同期中なら SyncLockedError を、DB の操作に失敗したら sqlite3.Error か OSError を送出すること。
    change_data_dir を渡すと、保存先を変えるボタンを出す。change_data_dir(新しい保存先,
    move=今のデータを移すか) は、同期中なら SyncLockedError を、変えられなければ DataMoveError を
    送出すること。
    data_dir_error を渡すと、今の保存先のデータを開けない理由と、保存先の欄だけを出す。
    data_dir は、今の保存先が分からなければ None。
    confirm、choose_dir、open_folder は、テストで確認やフォルダのダイアログを出さずに
    答えるためのもの。
    """

    def __init__(
        self,
        parent: tk.Tk | tk.Toplevel,
        *,
        config: AppConfig,
        data_dir: Path | None,
        default_data_dir: Path,
        app_dir: Path,
        api_key_status: str = "",
        data_dir_error: str | None = None,
        unknown_fields: Mapping[str, str] | None = None,
        on_saved: Callable[[AppConfig], None],
        on_closed: Callable[[], None] | None = None,
        preview_deletion: PreviewDeletion | None = None,
        delete_data: DeleteData | None = None,
        change_data_dir: ChangeDataDir | None = None,
        confirm: Confirm | None = None,
        choose_dir: ChooseDir | None = None,
        open_folder: OpenFolder | None = None,
    ):
        self.window = window = tk.Toplevel(parent)
        self._config = config
        self._data_dir = data_dir
        self._data_dir_error = data_dir_error
        self._default_data_dir = default_data_dir
        self._app_dir = app_dir
        self._change_data_dir = change_data_dir
        self._choose_dir = (
            choose_dir
            if choose_dir is not None
            else lambda initial: chooseDirWithDialog(self.window, initial)
        )
        self._open_folder = open_folder if open_folder is not None else openFolderInExplorer
        self._on_saved = on_saved
        self._on_closed = on_closed
        self._preview_deletion = preview_deletion
        self._delete_data = delete_data
        self._confirm = confirm if confirm is not None else self._askYesNo
        self.closed = False
        self.unknown_fields_label: ttk.Label | None = None
        self.license_dialog: LicenseDialog | None = None

        window.title("設定")
        window.transient(parent)
        window.resizable(False, False)
        window.geometry(f"+{parent.winfo_rootx() + 60}+{parent.winfo_rooty() + 60}")
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())
        if data_dir_error is None:
            window.bind("<Return>", lambda _event: self.save())

        # 項目の名前ごとの入力欄
        self.fields: dict[str, FormField] = {}
        # 設定ファイルに不正な項目があれば、直したことを初めから出す
        self.error_var = tk.StringVar(value="\n".join(config.problems))
        self.deletion_mode_var = tk.StringVar(value=DELETION_OLDER)
        self.deletion_days_var = tk.StringVar(value=str(DEFAULT_OLDER_THAN_DAYS))
        self.deletion_target_var = tk.StringVar()
        self.deletion_message_var = tk.StringVar()
        self.delete_button: ttk.Button | None = None
        self.data_dir_var = tk.StringVar(
            value=str(data_dir) if data_dir is not None else UNKNOWN_DATA_DIR_LABEL
        )
        self.data_dir_message_var = tk.StringVar()
        self._buildWidgets(config, api_key_status, unknown_fields or {})
        if self.delete_button is not None:
            self.refreshDeletionPreview()
            for var in (self.deletion_mode_var, self.deletion_days_var):
                var.trace_add("write", self._onDeletionRangeChanged)
        first_field = next(iter(self.fields.values()), None)
        if first_field is not None:
            first_field.widget.focus_set()
        self._grab = GrabWhenVisible(window)
        self._grab.start()

    def _buildWidgets(
        self, config: AppConfig, api_key_status: str, unknown_fields: Mapping[str, str]
    ) -> None:
        frame = ttk.Frame(self.window, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        note_style = "Note.TLabel"
        ttk.Style(self.window).configure(note_style, foreground="#555555")
        # 折り返しの幅は文字の大きさから決める(ピクセルの固定値だと、高 DPI の画面で狭くなる)
        wrap = tkfont.nametofont("TkDefaultFont").measure("あ") * NOTE_WIDTH_CHARS
        row = 0

        def label(text: str) -> None:
            ttk.Label(frame, text=text).grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=2)

        def note(text: str) -> None:
            ttk.Label(frame, text=text, style=note_style, wraplength=wrap, justify="left").grid(
                row=row, column=1, sticky="w", pady=(0, 6)
            )

        if self._data_dir_error is not None:
            self._buildDataDirOnly(frame, wrap, note_style)
            return

        for name, item in iterSettings(config):
            if not item.in_form:
                continue
            value = getattr(config, name)
            field = makeFormField(frame, item)
            field.set(item.toForm(value))
            self.fields[name] = field
            is_flag = isinstance(item, FlagItem)
            if is_flag:
                field.widget.grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
            else:
                label(f"{item.label}:")
                field.widget.grid(row=row, column=1, sticky="w", pady=2)
            row += 1
            note_text = item.noteFor(value)
            if note_text and is_flag:
                # チェックの文字の始まりに合わせて、字下げする
                ttk.Label(
                    frame, text=note_text, style=note_style, wraplength=wrap, justify="left"
                ).grid(row=row, column=0, columnspan=2, sticky="w", padx=(20, 0), pady=(0, 6))
            elif note_text:
                note(note_text)
            row += 1

        ttk.Separator(frame).grid(row=row, column=0, columnspan=2, sticky="ew", pady=6)
        row += 1
        # APIキーは表示だけ(見つかった場所だけで、値は出さない)
        label("APIキー:")
        ttk.Label(frame, text=api_key_status, wraplength=wrap, justify="left").grid(
            row=row, column=1, sticky="w", pady=2
        )
        row += 1
        if unknown_fields:
            label("API の新しい項目:")
            self.unknown_fields_label = ttk.Label(
                frame, text=describeUnknownFields(unknown_fields), wraplength=wrap, justify="left"
            )
            self.unknown_fields_label.grid(row=row, column=1, sticky="w", pady=2)
            row += 1
            note("このアプリがまだ知らない項目です。値は保存していません")
            row += 1
        row = self._buildDataDirWidgets(frame, row, wrap, note_style)

        if self._preview_deletion is not None and self._delete_data is not None:
            ttk.Separator(frame).grid(row=row, column=0, columnspan=2, sticky="ew", pady=6)
            row += 1
            row = self._buildDeletionWidgets(frame, row, wrap, note_style)

        ttk.Label(frame, textvariable=self.error_var, style="Error.TLabel", wraplength=wrap).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )
        row += 1

        # 左下に [ライセンス...]、右下に [保存] [キャンセル]
        buttons = ttk.Frame(frame)
        buttons.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        buttons.columnconfigure(1, weight=1)
        ttk.Button(buttons, text="ライセンス...", command=self.openLicenses).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Button(buttons, text="保存", command=self.save).grid(row=0, column=2, padx=(0, 8))
        ttk.Button(buttons, text="キャンセル", command=self.close).grid(row=0, column=3)

    def _buildDataDirOnly(self, frame: ttk.Frame, wrap: int, note_style: str) -> None:
        """今の保存先のデータを開けないときの画面。理由と、保存先の欄だけを出す。"""
        ttk.Label(
            frame,
            text=f"今の保存先のデータを開けません。\n{self._data_dir_error}",
            style="Error.TLabel",
            wraplength=wrap,
            justify="left",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Label(
            frame, text=DATA_DIR_ONLY_NOTE, style=note_style, wraplength=wrap, justify="left"
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
        row = self._buildDataDirWidgets(frame, 2, wrap, note_style)
        ttk.Button(frame, text="閉じる", command=self.close).grid(
            row=row, column=0, columnspan=2, sticky="e", pady=(8, 0)
        )

    def _buildDataDirWidgets(self, frame: ttk.Frame, row: int, wrap: int, note_style: str) -> int:
        """保存先の欄を置く。次に使う行の番号を返す。"""
        ttk.Label(frame, text="保存先:").grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=2)
        ttk.Label(frame, textvariable=self.data_dir_var, wraplength=wrap, justify="left").grid(
            row=row, column=1, sticky="w", pady=2
        )
        row += 1
        buttons = ttk.Frame(frame)
        buttons.grid(row=row, column=1, sticky="w", pady=(2, 0))
        self.open_folder_button = ttk.Button(
            buttons, text="フォルダを開く", command=self.openDataDir
        )
        self.open_folder_button.grid(row=0, column=0, padx=(0, 6))
        if self._data_dir is None or not self._data_dir.is_dir():
            self.open_folder_button.configure(state="disabled")
        self.data_dir_buttons: list[ttk.Button] = []
        if self._change_data_dir is not None:
            for column, (text, command) in enumerate(
                (
                    ("変更...", self.chooseDataDir),
                    ("exe と同じ場所", self.useAppDir),
                    ("既定の場所", self.useDefaultDir),
                ),
                start=1,
            ):
                button = ttk.Button(buttons, text=text, command=command)
                button.grid(row=0, column=column, padx=(0, 6))
                self.data_dir_buttons.append(button)
            self.change_dir_button, self.app_dir_button, self.default_dir_button = (
                self.data_dir_buttons
            )
            self._updateDataDirButtons()
        row += 1
        self.data_dir_message_label = ttk.Label(
            frame, textvariable=self.data_dir_message_var, wraplength=wrap, justify="left"
        )
        self.data_dir_message_label.grid(row=row, column=1, sticky="w", pady=(2, 0))
        row += 1
        ttk.Label(
            frame, text=DATA_DIR_NOTE, style=note_style, wraplength=wrap, justify="left"
        ).grid(row=row, column=1, sticky="w", pady=(2, 6))
        return row + 1

    def _buildDeletionWidgets(self, frame: ttk.Frame, row: int, wrap: int, note_style: str) -> int:
        """データの削除の欄を置く。次に使う行の番号を返す。"""
        ttk.Label(frame, text="データの削除:").grid(row=row, column=0, sticky="nw", padx=(0, 8))
        range_frame = ttk.Frame(frame)
        range_frame.grid(row=row, column=1, sticky="w")
        ttk.Radiobutton(range_frame, variable=self.deletion_mode_var, value=DELETION_OLDER).grid(
            row=0, column=0, sticky="w"
        )
        self.deletion_days_entry = ttk.Entry(
            range_frame, textvariable=self.deletion_days_var, width=6
        )
        self.deletion_days_entry.grid(row=0, column=1)
        self.deletion_days_entry.bind("<FocusIn>", self._onDaysFocused)
        # 日数の欄の Enter は、対象を数え直すだけにする(ウィンドウの Enter の「保存」を止める)
        self.deletion_days_entry.bind("<Return>", self._onDaysReturn)
        ttk.Label(range_frame, text="日より前の試合").grid(row=0, column=2, padx=(4, 0))
        ttk.Radiobutton(
            range_frame, text="すべての試合", variable=self.deletion_mode_var, value=DELETION_ALL
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 0))
        row += 1

        self.deletion_target_label = ttk.Label(
            frame, textvariable=self.deletion_target_var, wraplength=wrap, justify="left"
        )
        self.deletion_target_label.grid(row=row, column=1, sticky="w", pady=(4, 0))
        row += 1
        self.delete_button = ttk.Button(frame, text="削除...", command=self.deleteSelected)
        self.delete_button.grid(row=row, column=1, sticky="w", pady=(4, 0))
        row += 1
        self.deletion_message_label = ttk.Label(
            frame, textvariable=self.deletion_message_var, wraplength=wrap, justify="left"
        )
        self.deletion_message_label.grid(row=row, column=1, sticky="w", pady=(2, 0))
        row += 1
        ttk.Label(
            frame,
            text=(
                "参加者と自分の成績も一緒に消し、DB も小さくします。設定は残します\n"
                "消した試合は「最新の情報を取得」では取り直しません\n"
                f"「同期」を押すと、直近{API_HISTORY_DAYS}日分は取り直します"
                "(それより前の試合は戻りません)"
            ),
            style=note_style,
            wraplength=wrap,
            justify="left",
        ).grid(row=row, column=1, sticky="w", pady=(2, 6))
        return row + 1

    def _onDaysFocused(self, _event: object) -> None:
        # 日数を入力し始めたら、「N 日より前」を選ぶ(選び直しで、前の結果を消さないように比べる)
        if self.deletion_mode_var.get() != DELETION_OLDER:
            self.deletion_mode_var.set(DELETION_OLDER)

    def _onDaysReturn(self, _event: object) -> str:
        self.refreshDeletionPreview()
        return "break"

    def _onDeletionRangeChanged(self, *_args: object) -> None:
        # 前の削除の結果は、範囲を変えたら消す
        self.deletion_message_var.set("")
        self.refreshDeletionPreview()

    def _currentDeletionRange(self) -> DeletionRange:
        if self.deletion_mode_var.get() == DELETION_ALL:
            return DeletionRange(None)
        return parseOlderThanDays(self.deletion_days_var.get())

    def _setDeletionTarget(self, text: str, *, can_delete: bool, error: bool = False) -> None:
        self.deletion_target_var.set(text)
        self.deletion_target_label.configure(style="Error.TLabel" if error else "TLabel")
        if self.delete_button is not None:
            self.delete_button.configure(state="normal" if can_delete else "disabled")

    def _showDeletionMessage(self, text: str, *, error: bool = False) -> None:
        self.deletion_message_var.set(text)
        self.deletion_message_label.configure(style="Error.TLabel" if error else "TLabel")

    def refreshDeletionPreview(self) -> None:
        """選んでいる範囲の対象を数えて表示する。0件か、入力が不正なら [削除...] を押せなくする。"""
        if self._preview_deletion is None:
            return
        try:
            summary = self._preview_deletion(self._currentDeletionRange())
        except DeletionRangeError as error:
            self._setDeletionTarget(str(error), can_delete=False, error=True)
            return
        except sqlite3.Error as error:
            self._setDeletionTarget(
                f"対象を数えられませんでした: {error}", can_delete=False, error=True
            )
            return
        self._setDeletionTarget(
            f"対象: {describeDeletionTarget(summary)}", can_delete=summary.game_count > 0
        )

    def deleteSelected(self) -> None:
        """[削除...]: 対象を数え直し、確認してから消す。"""
        if self._preview_deletion is None or self._delete_data is None:
            return
        try:
            deletion_range = self._currentDeletionRange()
            summary = self._preview_deletion(deletion_range)
        except DeletionRangeError as error:
            self._showDeletionMessage(str(error), error=True)
            return
        except sqlite3.Error as error:
            self._showDeletionMessage(f"対象を数えられませんでした: {error}", error=True)
            return
        if summary.game_count == 0:
            self._showDeletionMessage("削除する試合はありません")
            self.refreshDeletionPreview()
            return
        if not self._confirm(DELETION_CONFIRM_TITLE, describeDeletionConfirmation(summary)):
            return

        self._showDeletionMessage("削除しています…")
        # 詰め直し(VACUUM)の間は画面が止まるので、先に表示を描く
        self.window.update_idletasks()
        try:
            result = self._delete_data(deletion_range)
        except SyncLockedError as error:
            self._showDeletionMessage(str(error), error=True)
            return
        except (sqlite3.Error, OSError) as error:
            self._showDeletionMessage(f"削除できませんでした: {error}", error=True)
            return
        finally:
            self.refreshDeletionPreview()
        self._showDeletionMessage(describeDeletionResult(result))

    def _askYesNo(self, title: str, message: str) -> bool:
        # 取り消せない操作なので、既定のボタンは [いいえ] にする
        return messagebox.askyesno(
            title, message, parent=self.window, icon=messagebox.WARNING, default=messagebox.NO
        )

    # ---- 保存先 ----

    def _isCurrentDataDir(self, folder: Path) -> bool:
        return self._data_dir is not None and isSameDir(folder, self._data_dir)

    def _updateDataDirButtons(self) -> None:
        """今の保存先と同じ場所のボタンは、押せなくする。"""
        if self._change_data_dir is None:
            return
        for button, target in (
            (self.app_dir_button, self._app_dir),
            (self.default_dir_button, self._default_data_dir),
        ):
            button.configure(state="disabled" if self._isCurrentDataDir(target) else "normal")

    def _showDataDirMessage(self, text: str, *, error: bool = False) -> None:
        self.data_dir_message_var.set(text)
        self.data_dir_message_label.configure(style="Error.TLabel" if error else "TLabel")

    def openDataDir(self) -> None:
        """[フォルダを開く]: 今の保存先をエクスプローラーで開く。"""
        if self._data_dir is None:
            return
        try:
            self._open_folder(self._data_dir)
        except OSError as error:
            self._showDataDirMessage(f"フォルダを開けませんでした: {error}", error=True)

    def chooseDataDir(self) -> None:
        """[変更...]: フォルダを選んで、そこを保存先にする。"""
        initial = self._data_dir if self._data_dir is not None else self._default_data_dir
        chosen = self._choose_dir(initial)
        if chosen is not None:
            self.requestDataDir(chosen)

    def useAppDir(self) -> None:
        """[exe と同じ場所]"""
        self.requestDataDir(self._app_dir)

    def useDefaultDir(self) -> None:
        """[既定の場所]"""
        self.requestDataDir(self._default_data_dir)

    def requestDataDir(self, new_dir: Path) -> None:
        """確認してから、保存先を new_dir に変える。

        new_dir に設定ファイルか DB があれば、上書きせず、そのデータを使うかを聞く。
        今の保存先のデータを開けないときは、データを移さない。
        """
        if self._change_data_dir is None:
            return
        if not new_dir.is_absolute():
            self._showDataDirMessage(
                f"フォルダは、ドライブから指定してください: {new_dir}", error=True
            )
            return
        if self._isCurrentDataDir(new_dir):
            self._showDataDirMessage("今の保存先と同じフォルダです")
            return
        move = False
        if self._data_dir is None or self._data_dir_error is not None:
            if hasData(new_dir):
                message = describeUseExistingConfirmation(new_dir, unsaved=False)
            else:
                message = describeStartNewConfirmation(new_dir)
        else:
            unsaved = self.form() != formOf(self._config)
            move = not hasData(new_dir)
            if move:
                message = describeMoveConfirmation(
                    self._data_dir, new_dir, app_dir=self._app_dir, unsaved=unsaved
                )
            else:
                message = describeUseExistingConfirmation(new_dir, unsaved=unsaved)
        if not self._confirm(DATA_DIR_CONFIRM_TITLE, message):
            return
        self._showDataDirMessage("データを移しています…" if move else "保存先を変えています…")
        # DB を写す間は画面が止まるので、先に表示を描く
        self.window.update_idletasks()
        try:
            change = self._change_data_dir(new_dir, move=move)
        except (SyncLockedError, DataMoveError) as error:
            self._showDataDirMessage(str(error), error=True)
            return
        except (sqlite3.Error, OSError) as error:
            self._showDataDirMessage(f"保存先を変えられませんでした: {error}", error=True)
            return
        if self._data_dir_error is not None:
            # ふつうに使えるようになった。結果は、元の画面の状態の欄に出ている
            self.close()
            return
        self._data_dir = change.new_dir
        self.data_dir_var.set(str(change.new_dir))
        self._updateDataDirButtons()
        self._reloadFields()
        self.refreshDeletionPreview()
        self._showDataDirMessage(
            describeChange(change, include_dir=False), error=bool(change.remaining)
        )

    def _reloadFields(self) -> None:
        """入力欄を、今の保存先の設定で読み直す(保存先を変えた後)。"""
        try:
            config = loadConfig(getConfigPath(self._data_dir))
        except ConfigError as error:
            self.error_var.set(str(error))
            return
        self._config = config
        for name, value in formOf(config).items():
            self.fields[name].set(value)
        self.error_var.set("\n".join(config.problems))

    def openLicenses(self) -> None:
        """[ライセンス...]: ライセンスの画面を開く。もう開いていれば、前に出す。"""
        if self.license_dialog is not None:
            self.license_dialog.focus()
            return
        self.license_dialog = LicenseDialog(self.window, on_closed=self._onLicensesClosed)

    def _onLicensesClosed(self) -> None:
        self.license_dialog = None
        # ライセンスの画面が持っていた grab を、設定画面に戻す
        if not self.closed:
            self._grab.start()

    def form(self) -> SettingsForm:
        return {name: field.get() for name, field in self.fields.items()}

    def save(self) -> None:
        try:
            new_config = applySettingsForm(self._config, self.form())
        except SettingError as error:
            self.error_var.set(str(error))
            return
        try:
            saveConfig(new_config, getConfigPath(self._data_dir))
        except OSError as error:
            self.error_var.set(f"設定を保存できませんでした: {error}")
            return
        self.close()
        self._on_saved(new_config)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.license_dialog is not None:
            self.license_dialog.close()
        self._grab.cancel()
        self.window.grab_release()
        self.window.destroy()
        if self._on_closed is not None:
            self._on_closed()
