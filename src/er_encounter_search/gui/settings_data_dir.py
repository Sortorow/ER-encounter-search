"""設定のウィンドウの「保存先」の欄。設定ファイルと DB を置くフォルダを見せて、変える。

docs/PLAN.md 13章「保存先を変える機能」。
- [フォルダを開く] でエクスプローラーで開き、[変更...]、[exe と同じ場所]、[既定の場所] で変える。
- 設定の保存とは別で、確認したときにすぐ変える(移す処理は app.py と core/data_move.py)。
- 今の保存先のデータを開けないときも、この欄だけは出す(settings_dialog.py)。別のフォルダを選ぶと、
  そこにあるデータか、空の状態から始められる(今のデータには触らない)。
"""

import os
import sqlite3
import tkinter as tk
import webbrowser
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, ttk

from er_encounter_search.config import isSameDir
from er_encounter_search.core.data_move import (
    DataDirChange,
    DataMoveError,
    describeChange,
    describeMoveConfirmation,
    describeStartNewConfirmation,
    describeUseExistingConfirmation,
    hasData,
)
from er_encounter_search.gui.settings_layout import Confirm, SettingsLayout, showText
from er_encounter_search.store.sync_lock import SyncLockedError

DATA_DIR_CONFIRM_TITLE = "保存先の変更"
DATA_DIR_NOTE = "設定ファイル(config.json)、DB(encounters.db)、ログを置くフォルダです"
UNKNOWN_DATA_DIR_LABEL = "(分かりません)"

# (新しい保存先, move=今のデータを移すか) を受け取り、保存先を変える
type ChangeDataDir = Callable[..., DataDirChange]
# 初めに開くフォルダを受け取り、選んだフォルダを返す(やめたら None)
type ChooseDir = Callable[[Path], Path | None]
type OpenFolder = Callable[[Path], None]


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


class DataDirSection:
    """「保存先」の欄。data_dir は今の保存先(分からなければ None)。変えると、新しい場所になる。

    change_data_dir を渡さなければ、保存先を変えるボタンを出さない。
    recovering は、今の保存先のデータを開けないとき。今のデータは移さない。
    has_unsaved は、保存していない入力があるかを返す関数。
    on_changed は、保存先を変えた後に呼ぶ。recovering なら、この中でウィンドウを閉じてよい。
    """

    def __init__(
        self,
        layout: SettingsLayout,
        *,
        data_dir: Path | None,
        default_data_dir: Path,
        app_dir: Path,
        recovering: bool,
        change_data_dir: ChangeDataDir | None,
        confirm: Confirm,
        choose_dir: ChooseDir | None,
        open_folder: OpenFolder | None,
        has_unsaved: Callable[[], bool],
        on_changed: Callable[[], None],
    ):
        self._window = window = layout.frame.winfo_toplevel()
        self.data_dir = data_dir
        self._default_data_dir = default_data_dir
        self._app_dir = app_dir
        self._recovering = recovering
        self._change_data_dir = change_data_dir
        self._confirm = confirm
        self._choose_dir = (
            choose_dir
            if choose_dir is not None
            else lambda initial: chooseDirWithDialog(window, initial)
        )
        self._open_folder = open_folder if open_folder is not None else openFolderInExplorer
        self._has_unsaved = has_unsaved
        self._on_changed = on_changed
        self.data_dir_var = tk.StringVar(
            value=str(data_dir) if data_dir is not None else UNKNOWN_DATA_DIR_LABEL
        )
        self.message_var = tk.StringVar()

        layout.addLabel("保存先:")
        layout.addText(self.data_dir_var)
        buttons = ttk.Frame(layout.frame)
        layout.addWidget(buttons, pady=(2, 0))
        self.open_folder_button = self._addButton(buttons, "フォルダを開く", self.openDataDir)
        if data_dir is None or not data_dir.is_dir():
            self.open_folder_button.configure(state="disabled")
        self.app_dir_button: ttk.Button | None = None
        self.default_dir_button: ttk.Button | None = None
        if change_data_dir is not None:
            self._addButton(buttons, "変更...", self.chooseDataDir)
            self.app_dir_button = self._addButton(buttons, "exe と同じ場所", self.useAppDir)
            self.default_dir_button = self._addButton(buttons, "既定の場所", self.useDefaultDir)
            self._updateButtons()
        self.message_label = layout.addText(self.message_var, pady=(2, 0))
        layout.addNote(DATA_DIR_NOTE, pady=(2, 6))

    def close(self) -> None:
        """ウィンドウを閉じるときに呼ぶ。この欄がすぐ消えるように、参照を外す(settings_dialog.py)。"""
        del self._confirm, self._has_unsaved, self._on_changed

    def _addButton(self, buttons: ttk.Frame, text: str, command: Callable[[], None]) -> ttk.Button:
        """ボタンを、並びの右端に足す。"""
        column = len(buttons.winfo_children())
        button = ttk.Button(buttons, text=text, command=command)
        button.grid(row=0, column=column, padx=(0, 6))
        return button

    def _isCurrentDataDir(self, folder: Path) -> bool:
        return self.data_dir is not None and isSameDir(folder, self.data_dir)

    def _updateButtons(self) -> None:
        """今の保存先と同じ場所のボタンは、押せなくする。"""
        for button, target in (
            (self.app_dir_button, self._app_dir),
            (self.default_dir_button, self._default_data_dir),
        ):
            if button is not None:
                button.configure(state="disabled" if self._isCurrentDataDir(target) else "normal")

    def _showMessage(self, text: str, *, error: bool = False) -> None:
        showText(self.message_var, self.message_label, text, error=error)

    def openDataDir(self) -> None:
        """[フォルダを開く]: 今の保存先をエクスプローラーで開く。"""
        if self.data_dir is None:
            return
        try:
            self._open_folder(self.data_dir)
        except OSError as error:
            self._showMessage(f"フォルダを開けませんでした: {error}", error=True)

    def chooseDataDir(self) -> None:
        """[変更...]: フォルダを選んで、そこを保存先にする。"""
        initial = self.data_dir if self.data_dir is not None else self._default_data_dir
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
            self._showMessage(f"フォルダは、ドライブから指定してください: {new_dir}", error=True)
            return
        if self._isCurrentDataDir(new_dir):
            self._showMessage("今の保存先と同じフォルダです")
            return
        move = False
        if self.data_dir is None or self._recovering:
            if hasData(new_dir):
                message = describeUseExistingConfirmation(new_dir, unsaved=False)
            else:
                message = describeStartNewConfirmation(new_dir)
        else:
            unsaved = self._has_unsaved()
            move = not hasData(new_dir)
            if move:
                message = describeMoveConfirmation(
                    self.data_dir, new_dir, app_dir=self._app_dir, unsaved=unsaved
                )
            else:
                message = describeUseExistingConfirmation(new_dir, unsaved=unsaved)
        if not self._confirm(DATA_DIR_CONFIRM_TITLE, message):
            return
        self._showMessage("データを移しています…" if move else "保存先を変えています…")
        # DB を写す間は画面が止まるので、先に表示を描く
        self._window.update_idletasks()
        try:
            change = self._change_data_dir(new_dir, move=move)
        except (SyncLockedError, DataMoveError) as error:
            self._showMessage(str(error), error=True)
            return
        except (sqlite3.Error, OSError) as error:
            self._showMessage(f"保存先を変えられませんでした: {error}", error=True)
            return
        self.data_dir = change.new_dir
        if self._recovering:
            # ふつうに使えるようになった。結果は、元の画面の状態の欄に出ている
            self._on_changed()
            return
        self.data_dir_var.set(str(change.new_dir))
        self._updateButtons()
        self._on_changed()
        self._showMessage(describeChange(change, include_dir=False), error=bool(change.remaining))
