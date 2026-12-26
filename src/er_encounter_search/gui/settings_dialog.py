"""設定のウィンドウ(A4-2)。docs/PLAN.md 3章。

欄ごとに部品を分けてある。ここでは、欄をタブに置き、設定の保存とウィンドウの開け閉めを受け持つ。
1つの列に並べると、拡大率150%の画面に収まらないので、タブに分ける。
- 「アカウント」: 自分のアカウントの一覧と操作(settings_accounts.py)
- 「基本」: 設定の項目、APIキー、API の新しい項目(settings_basic.py)
- 「データ」: 保存先(settings_data_dir.py)と、データの削除(settings_deletion.py)

- 設定ファイルに不正な項目があれば(既定値で動いている)、何を直したかを下に出す。保存すると直る。
- アカウントの操作、保存先の変更、データの削除は、設定の保存とは別で、確認したときにすぐ行う。
  保存先を変えた後は、入力欄を新しい保存先の設定で読み直す。
- 今の保存先のデータを開けないとき(data_dir_error)は、タブを使わず、保存先の欄だけを出す。
  変えたら閉じる。
- [ライセンス...] で、このツールと使っているソフトウェアのライセンスを出す(gui/license_dialog.py)。
"""

import tkinter as tk
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from tkinter import messagebox, ttk

from er_encounter_search.config import (
    AppConfig,
    ConfigError,
    getConfigPath,
    loadConfig,
    saveConfig,
)
from er_encounter_search.core.data_deletion import DeletionRange, DeletionSummary
from er_encounter_search.gui.license_dialog import LicenseDialog
from er_encounter_search.gui.settings_accounts import AccountActions, AccountSection
from er_encounter_search.gui.settings_basic import (
    MAX_UNKNOWN_FIELDS_SHOWN as MAX_UNKNOWN_FIELDS_SHOWN,
)
from er_encounter_search.gui.settings_basic import (
    BasicSection,
    FormField,
    SettingsForm,
    applySettingsForm,
    formOf,
)
from er_encounter_search.gui.settings_basic import (
    describeUnknownFields as describeUnknownFields,
)
from er_encounter_search.gui.settings_data_dir import (
    ChangeDataDir,
    ChooseDir,
    DataDirSection,
    OpenFolder,
)
from er_encounter_search.gui.settings_deletion import (
    DeleteData,
    DeletionSection,
    PreviewDeletion,
)
from er_encounter_search.gui.settings_layout import ERROR_STYLE, Confirm, SettingsLayout
from er_encounter_search.gui.window_grab import GrabWhenVisible
from er_encounter_search.setting_items import SettingError

ACCOUNTS_PAGE_TITLE = "アカウント"
BASIC_PAGE_TITLE = "基本"
DATA_PAGE_TITLE = "データ"
DATA_DIR_ONLY_NOTE = (
    "別のフォルダに変えると、そこにあるデータか、空の状態から始められます\n"
    "今の保存先のデータは、消さずに残します"
)


class SettingsDialog:
    """設定のウィンドウ。開いている間は、元の画面を操作できない。

    保存に成功したら on_saved(新しい設定) を呼んで閉じる。設定は data_dir(今の保存先)に保存する。
    accounts を渡すと、アカウントのタブを出す。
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
        accounts: AccountActions | None = None,
        preview_deletion: PreviewDeletion | None = None,
        delete_data: DeleteData | None = None,
        change_data_dir: ChangeDataDir | None = None,
        confirm: Confirm | None = None,
        choose_dir: ChooseDir | None = None,
        open_folder: OpenFolder | None = None,
    ):
        self.window = window = tk.Toplevel(parent)
        self._config = config
        self._on_saved = on_saved
        self._on_closed = on_closed
        confirm = confirm if confirm is not None else self._askYesNo
        self.closed = False
        self.license_dialog: LicenseDialog | None = None

        window.title("設定")
        window.transient(parent)
        window.resizable(False, False)
        window.geometry(f"+{parent.winfo_rootx() + 60}+{parent.winfo_rooty() + 60}")
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())

        # 設定ファイルに不正な項目があれば、直したことを初めから出す
        self.error_var = tk.StringVar(value="\n".join(config.problems))
        # 項目の名前ごとの入力欄
        self.fields: dict[str, FormField] = {}
        self.unknown_fields_label: ttk.Label | None = None
        self.delete_button: ttk.Button | None = None
        self.accounts: AccountSection | None = None
        self._basic: BasicSection | None = None
        self._deletion: DeletionSection | None = None

        frame = ttk.Frame(window, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        layout = SettingsLayout(frame)
        self.notebook: ttk.Notebook | None = None

        def addDataDir(layout: SettingsLayout) -> DataDirSection:
            return DataDirSection(
                layout,
                data_dir=data_dir,
                default_data_dir=default_data_dir,
                app_dir=app_dir,
                recovering=data_dir_error is not None,
                change_data_dir=change_data_dir,
                confirm=confirm,
                choose_dir=choose_dir,
                open_folder=open_folder,
                has_unsaved=self._hasUnsaved,
                on_changed=self.close if data_dir_error is not None else self._onDataDirChanged,
            )

        if data_dir_error is not None:
            layout.addText(
                f"今の保存先のデータを開けません。\n{data_dir_error}",
                style=ERROR_STYLE,
                whole_row=True,
                pady=(0, 4),
            )
            layout.addNote(DATA_DIR_ONLY_NOTE, whole_row=True, pady=(0, 8))
            self._data_dir = addDataDir(layout)
            close_button = ttk.Button(frame, text="閉じる", command=self.close)
            layout.addWidget(close_button, whole_row=True, sticky="e", pady=(8, 0))
        else:
            window.bind("<Return>", lambda _event: self.save())
            self.notebook = notebook = ttk.Notebook(frame)
            layout.addWidget(notebook, whole_row=True, sticky="nsew")

            def addPage(title: str) -> SettingsLayout:
                page = ttk.Frame(notebook, padding=12)
                notebook.add(page, text=title)
                return SettingsLayout(page)

            if accounts is not None:
                self.accounts = AccountSection(
                    addPage(ACCOUNTS_PAGE_TITLE),
                    actions=accounts,
                    confirm=confirm,
                    on_name_closed=self._takeGrabBack,
                )
            self._basic = BasicSection(
                addPage(BASIC_PAGE_TITLE),
                config=config,
                api_key_status=api_key_status,
                unknown_fields=unknown_fields or {},
            )
            data_layout = addPage(DATA_PAGE_TITLE)
            self._data_dir = addDataDir(data_layout)
            if preview_deletion is not None and delete_data is not None:
                data_layout.addSeparator()
                self._deletion = DeletionSection(
                    data_layout,
                    preview_deletion=preview_deletion,
                    delete_data=partial(self._deleteDataAndRefresh, delete_data),
                    confirm=confirm,
                )
            layout.addText(self.error_var, style=ERROR_STYLE, whole_row=True, pady=(8, 0))
            layout.addWidget(self._makeButtons(frame), whole_row=True, sticky="ew", pady=(8, 0))
            notebook.focus_set()
        self._exposeSections()
        self._grab = GrabWhenVisible(window)
        self._grab.start()

    def _exposeSections(self) -> None:
        """欄の中の部品と操作を、このウィンドウのものとしても使えるようにする。

        どの欄に入っているかを、使う側(テスト)が知らなくて済むように。
        """
        if self._basic is not None:
            self.fields = self._basic.fields
            self.unknown_fields_label = self._basic.unknown_fields_label

        data_dir = self._data_dir
        self.data_dir_var = data_dir.data_dir_var
        self.data_dir_message_var = data_dir.message_var
        self.open_folder_button = data_dir.open_folder_button
        self.app_dir_button = data_dir.app_dir_button
        self.default_dir_button = data_dir.default_dir_button
        self.openDataDir = data_dir.openDataDir
        self.chooseDataDir = data_dir.chooseDataDir
        self.useAppDir = data_dir.useAppDir
        self.useDefaultDir = data_dir.useDefaultDir

        deletion = self._deletion
        if deletion is not None:
            self.delete_button = deletion.delete_button
            self.deletion_mode_var = deletion.mode_var
            self.deletion_days_var = deletion.days_var
            self.deletion_days_entry = deletion.days_entry
            self.deletion_target_var = deletion.target_var
            self.deletion_target_label = deletion.target_label
            self.deletion_message_var = deletion.message_var
            self.deletion_message_label = deletion.message_label
            self.deleteSelected = deletion.deleteSelected
            self._onDaysReturn = deletion._onDaysReturn

    def _makeButtons(self, frame: ttk.Frame) -> ttk.Frame:
        """左下に [ライセンス...]、右下に [保存] [キャンセル]。"""
        buttons = ttk.Frame(frame)
        buttons.columnconfigure(1, weight=1)
        ttk.Button(buttons, text="ライセンス...", command=self.openLicenses).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Button(buttons, text="保存", command=self.save).grid(row=0, column=2, padx=(0, 8))
        ttk.Button(buttons, text="キャンセル", command=self.close).grid(row=0, column=3)
        return buttons

    def _askYesNo(self, title: str, message: str) -> bool:
        # 取り消せない操作なので、既定のボタンは [いいえ] にする
        return messagebox.askyesno(
            title, message, parent=self.window, icon=messagebox.WARNING, default=messagebox.NO
        )

    def _hasUnsaved(self) -> bool:
        """入力欄に、保存していない変更があるか。"""
        return self.form() != formOf(self._config)

    def _onDataDirChanged(self) -> None:
        """保存先を変えた後。アカウント、入力欄、削除の対象を、新しい保存先の内容にする。"""
        self._reloadFields()
        if self.accounts is not None:
            self.accounts.refresh()
        if self._deletion is not None:
            self._deletion.refreshPreview()

    def _deleteDataAndRefresh(
        self, delete_data: DeleteData, deletion_range: DeletionRange
    ) -> DeletionSummary:
        """データを削除し、アカウントの一覧の試合の数も読み直す。"""
        summary = delete_data(deletion_range)
        if self.accounts is not None:
            self.accounts.refresh()
        return summary

    def _reloadFields(self) -> None:
        """入力欄を、今の保存先の設定で読み直す(保存先を変えた後)。"""
        try:
            config = loadConfig(getConfigPath(self._data_dir.data_dir))
        except ConfigError as error:
            self.error_var.set(str(error))
            return
        self._config = config
        if self._basic is not None:
            self._basic.show(config)
        self.error_var.set("\n".join(config.problems))

    def openLicenses(self) -> None:
        """[ライセンス...]: ライセンスの画面を開く。もう開いていれば、前に出す。"""
        if self.license_dialog is not None:
            self.license_dialog.focus()
            return
        self.license_dialog = LicenseDialog(self.window, on_closed=self._onLicensesClosed)

    def _onLicensesClosed(self) -> None:
        self.license_dialog = None
        self._takeGrabBack()

    def _takeGrabBack(self) -> None:
        """上に開いたウィンドウ(ライセンス、名前の入力)が持っていた grab を、設定画面に戻す。"""
        if not self.closed:
            self._grab.start()

    def form(self) -> SettingsForm:
        return self._basic.form() if self._basic is not None else {}

    def save(self) -> None:
        try:
            new_config = applySettingsForm(self._config, self.form())
        except SettingError as error:
            self.error_var.set(str(error))
            return
        try:
            saveConfig(new_config, getConfigPath(self._data_dir.data_dir))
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
        # 欄は、このウィンドウの関数を持っている。持ち合ったままだと、閉じてもすぐには消えず、
        # 後で Python がまとめて片付ける。それが同期のスレッドで起きると、Tk の変数の片付けが
        # 画面のスレッドを待ち、同期が止まることがある。ここで外して、画面のスレッドで消す
        self._data_dir.close()
        if self.accounts is not None:
            self.accounts.close()
        if self._deletion is not None:
            self._deletion.close()
        self._grab.cancel()
        self.window.grab_release()
        self.window.destroy()
        if self._on_closed is not None:
            self._on_closed()
