"""設定のウィンドウの「データの削除」の欄(A6)。

「N 日より前の試合」か「すべての試合」を、確認してから消す。設定の保存とは別で、[削除...] を押して
確認したときに、すぐ消す(core/data_deletion.py)。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from er_encounter_search.core.data_deletion import (
    DEFAULT_OLDER_THAN_DAYS,
    DeletionRange,
    DeletionRangeError,
    DeletionSummary,
    parseOlderThanDays,
)
from er_encounter_search.display import (
    describeDeletionConfirmation,
    describeDeletionResult,
    describeDeletionTarget,
)
from er_encounter_search.domain import API_HISTORY_DAYS
from er_encounter_search.gui.settings_layout import Confirm, SettingsLayout, showText
from er_encounter_search.store.sync_lock import SyncLockedError

# 削除の範囲の選択肢
DELETION_OLDER = "older"
DELETION_ALL = "all"
DELETION_CONFIRM_TITLE = "データの削除"
DELETION_NOTE = (
    "すべてのアカウントの試合が対象です。1つのアカウントだけを消すときは、\n"
    "「アカウント」の「削除...」を使ってください\n"
    "参加者と自分の成績も一緒に消し、DB も小さくします。設定は残します\n"
    "消した試合は「最新の情報を取得」では取り直しません\n"
    f"「同期」を押すと、直近{API_HISTORY_DAYS}日分は取り直します"
    "(それより前の試合は戻りません)"
)

type PreviewDeletion = Callable[[DeletionRange], DeletionSummary]
type DeleteData = Callable[[DeletionRange], DeletionSummary]


class DeletionSection:
    """「データの削除」の欄。

    preview_deletion は対象を数える関数、delete_data は消す関数。
    """

    def __init__(
        self,
        layout: SettingsLayout,
        *,
        preview_deletion: PreviewDeletion,
        delete_data: DeleteData,
        confirm: Confirm,
    ):
        self._window = layout.frame.winfo_toplevel()
        self._preview_deletion = preview_deletion
        self._delete_data = delete_data
        self._confirm = confirm
        self.mode_var = tk.StringVar(value=DELETION_OLDER)
        self.days_var = tk.StringVar(value=str(DEFAULT_OLDER_THAN_DAYS))
        self.target_var = tk.StringVar()
        self.message_var = tk.StringVar()

        layout.addLabel("データの削除:", pady=0)
        layout.addWidget(self._makeRangeFrame(layout.frame))
        self.target_label = layout.addText(self.target_var, pady=(4, 0))
        self.delete_button = ttk.Button(layout.frame, text="削除...", command=self.deleteSelected)
        layout.addWidget(self.delete_button, pady=(4, 0))
        self.message_label = layout.addText(self.message_var, pady=(2, 0))
        layout.addNote(DELETION_NOTE, pady=(2, 6))

        self.refreshPreview()
        self._traces = [
            (var, var.trace_add("write", self._onRangeChanged))
            for var in (self.mode_var, self.days_var)
        ]

    def close(self) -> None:
        """ウィンドウを閉じるときに呼ぶ。この欄がすぐ消えるように、参照を外す(settings_dialog.py)。"""
        for var, trace_name in self._traces:
            var.trace_remove("write", trace_name)
        del self._confirm, self._delete_data

    def _makeRangeFrame(self, parent: ttk.Frame) -> ttk.Frame:
        """消す範囲を選ぶところ。"""
        range_frame = ttk.Frame(parent)
        ttk.Radiobutton(range_frame, variable=self.mode_var, value=DELETION_OLDER).grid(
            row=0, column=0, sticky="w"
        )
        days_entry = ttk.Entry(range_frame, textvariable=self.days_var, width=6)
        days_entry.grid(row=0, column=1)
        days_entry.bind("<FocusIn>", self._onDaysFocused)
        # 日数の欄の Enter は、対象を数え直すだけにする(ウィンドウの Enter の「保存」を止める)
        days_entry.bind("<Return>", self._onDaysReturn)
        self.days_entry = days_entry
        ttk.Label(range_frame, text="日より前の試合").grid(row=0, column=2, padx=(4, 0))
        ttk.Radiobutton(
            range_frame, text="すべての試合", variable=self.mode_var, value=DELETION_ALL
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 0))
        return range_frame

    def _onDaysFocused(self, _event: object) -> None:
        # 日数を入力し始めたら、「N 日より前」を選ぶ(選び直しで、前の結果を消さないように比べる)
        if self.mode_var.get() != DELETION_OLDER:
            self.mode_var.set(DELETION_OLDER)

    def _onDaysReturn(self, _event: object) -> str:
        self.refreshPreview()
        return "break"

    def _onRangeChanged(self, *_args: object) -> None:
        # 前の削除の結果は、範囲を変えたら消す
        self.message_var.set("")
        self.refreshPreview()

    def _currentRange(self) -> DeletionRange:
        if self.mode_var.get() == DELETION_ALL:
            return DeletionRange(None)
        return parseOlderThanDays(self.days_var.get())

    def _showTarget(self, text: str, *, can_delete: bool, error: bool = False) -> None:
        showText(self.target_var, self.target_label, text, error=error)
        self.delete_button.configure(state="normal" if can_delete else "disabled")

    def _showMessage(self, text: str, *, error: bool = False) -> None:
        showText(self.message_var, self.message_label, text, error=error)

    def refreshPreview(self) -> None:
        """選んでいる範囲の対象を数えて表示する。0件か、入力が不正なら [削除...] を押せなくする。"""
        try:
            summary = self._preview_deletion(self._currentRange())
        except DeletionRangeError as error:
            self._showTarget(str(error), can_delete=False, error=True)
            return
        except sqlite3.Error as error:
            self._showTarget(f"対象を数えられませんでした: {error}", can_delete=False, error=True)
            return
        self._showTarget(
            f"対象: {describeDeletionTarget(summary)}", can_delete=summary.game_count > 0
        )

    def deleteSelected(self) -> None:
        """[削除...]: 対象を数え直し、確認してから消す。"""
        try:
            deletion_range = self._currentRange()
            summary = self._preview_deletion(deletion_range)
        except DeletionRangeError as error:
            self._showMessage(str(error), error=True)
            return
        except sqlite3.Error as error:
            self._showMessage(f"対象を数えられませんでした: {error}", error=True)
            return
        if summary.game_count == 0:
            self._showMessage("削除する試合はありません")
            self.refreshPreview()
            return
        if not self._confirm(DELETION_CONFIRM_TITLE, describeDeletionConfirmation(summary)):
            return

        self._showMessage("削除しています…")
        # 詰め直し(VACUUM)の間は画面が止まるので、先に表示を描く
        self._window.update_idletasks()
        try:
            result = self._delete_data(deletion_range)
        except SyncLockedError as error:
            self._showMessage(str(error), error=True)
            return
        except (sqlite3.Error, OSError) as error:
            self._showMessage(f"削除できませんでした: {error}", error=True)
            return
        finally:
            self.refreshPreview()
        self._showMessage(describeDeletionResult(result))
