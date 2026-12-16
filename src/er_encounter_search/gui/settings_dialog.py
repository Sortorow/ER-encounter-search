"""設定画面(A4-2)。docs/PLAN.md 3章。

- 項目: 自分のニックネーム、1秒あたりのリクエスト数、対象モード、bot を検索結果から除くか、
  APIキーの状態。
- APIキーは、見つかったかどうかと、どこから読んだかだけを出す。値は表示せず、入力欄も作らない。
- 1秒あたりのリクエスト数は、画面からは 0.1〜1.0(遅くする方向)だけを受け付ける。確認できている
  上限が毎秒1回のため。それより大きい値は CLI の config --rate-per-sec で設定し、画面ではその値を
  変えなければそのまま保存できる。
- 対象モードは Normal と Rank だけを選べる。Cobalt は、味方と敵の判定などを実データで確かめて
  いないため(2026-12-14 ユーザー決定)。設定ファイルにほかのモードがあれば、そのまま残す。
- データの削除(A6): 「N 日より前の試合」か「すべての試合」を、確認してから消す。設定の保存とは
  別で、[削除...] を押して確認したときに、すぐ消す(core/data_deletion.py)。
- [ライセンス...] で、このツールと使っているソフトウェアのライセンスを出す(gui/license_dialog.py)。
"""

import math
import sqlite3
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk

from er_encounter_search.config import AppConfig, saveConfig
from er_encounter_search.core.data_deletion import (
    DEFAULT_OLDER_THAN_DAYS,
    DeletionRange,
    DeletionRangeError,
    DeletionSummary,
    describeConfirmation,
    describeResult,
    describeTarget,
    parseOlderThanDays,
)
from er_encounter_search.display import API_HISTORY_DAYS, MODE_NAMES
from er_encounter_search.gui.license_dialog import LicenseDialog
from er_encounter_search.gui.window_grab import GrabWhenVisible
from er_encounter_search.store.sync_lock import SyncLockedError

RATE_MIN = 0.1
RATE_MAX = 1.0
SELECTABLE_MODES = (2, 3)
# 説明の文を折り返す幅(全角の文字数)
NOTE_WIDTH_CHARS = 38
# 削除の範囲の選択肢
DELETION_OLDER = "older"
DELETION_ALL = "all"
DELETION_CONFIRM_TITLE = "データの削除"

type PreviewDeletion = Callable[[DeletionRange], DeletionSummary]
type DeleteData = Callable[[DeletionRange], DeletionSummary]
# (題名, 本文) を受け取り、[はい] なら True を返す
type Confirm = Callable[[str, str], bool]


class SettingsError(Exception):
    """入力が不正。メッセージはそのまま画面に出す。"""


@dataclass(frozen=True)
class SettingsForm:
    """設定画面の入力。"""

    my_nickname: str
    rate_text: str
    selected_modes: frozenset[int]
    exclude_bots: bool


def formatRate(rate_per_sec: float) -> str:
    """入力欄に出すリクエスト数(1.0 は「1」、0.5 は「0.5」)。"""
    return f"{rate_per_sec:g}"


def applySettingsForm(base: AppConfig, form: SettingsForm) -> AppConfig:
    """入力を確かめて、base を元にした新しい設定を返す。不正なら SettingsError。

    画面にない項目(db_path、api_key_file、選べないモード)は base の値を残す。
    """
    nickname = form.my_nickname.strip()
    if not nickname:
        raise SettingsError("自分のニックネームを入力してください")

    try:
        rate = float(form.rate_text.strip())
    except ValueError:
        raise SettingsError("1秒あたりのリクエスト数は、数値で入力してください") from None
    if not math.isfinite(rate) or rate <= 0:
        raise SettingsError("1秒あたりのリクエスト数は、正の数で入力してください")
    # 設定ファイルにある値(CLI で 1 より大きくしたものを含む)は、変えなければそのまま保存できる
    if rate != base.rate_per_sec and not (RATE_MIN <= rate <= RATE_MAX):
        raise SettingsError(
            f"1秒あたりのリクエスト数は、{formatRate(RATE_MIN)}〜{formatRate(RATE_MAX)} "
            "で入力してください"
        )

    other_modes = [mode for mode in base.target_modes if mode not in SELECTABLE_MODES]
    modes = sorted(set(form.selected_modes) & set(SELECTABLE_MODES) | set(other_modes))
    if not modes:
        raise SettingsError("対象モードを1つ以上選んでください")

    return replace(
        base,
        my_nickname=nickname,
        rate_per_sec=rate,
        target_modes=modes,
        exclude_bots=form.exclude_bots,
    )


class SettingsDialog:
    """設定のウィンドウ。開いている間は、元の画面を操作できない。

    保存に成功したら on_saved(新しい設定) を呼んで閉じる。
    preview_deletion と delete_data を渡すと、データの削除の欄を出す。delete_data は、
    同期中なら SyncLockedError を、DB の操作に失敗したら sqlite3.Error か OSError を送出すること。
    confirm は、テストで確認のダイアログを出さずに答えるためのもの。
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        config: AppConfig,
        config_path: Path,
        db_path: Path | None,
        api_key_status: str,
        on_saved: Callable[[AppConfig], None],
        on_closed: Callable[[], None] | None = None,
        preview_deletion: PreviewDeletion | None = None,
        delete_data: DeleteData | None = None,
        confirm: Confirm | None = None,
    ):
        self._config = config
        self._config_path = config_path
        self._on_saved = on_saved
        self._on_closed = on_closed
        self._preview_deletion = preview_deletion
        self._delete_data = delete_data
        self._confirm = confirm if confirm is not None else self._askYesNo
        self.closed = False
        self.license_dialog: LicenseDialog | None = None

        window = tk.Toplevel(parent)
        self.window = window
        window.title("設定")
        window.transient(parent)
        window.resizable(False, False)
        window.geometry(f"+{parent.winfo_rootx() + 60}+{parent.winfo_rooty() + 60}")
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())
        window.bind("<Return>", lambda _event: self.save())

        self.nickname_var = tk.StringVar(value=config.my_nickname or "")
        self.rate_var = tk.StringVar(value=formatRate(config.rate_per_sec))
        self.mode_vars = {
            mode: tk.BooleanVar(value=mode in config.target_modes) for mode in SELECTABLE_MODES
        }
        self.exclude_bots_var = tk.BooleanVar(value=config.exclude_bots)
        self.error_var = tk.StringVar()
        self.deletion_mode_var = tk.StringVar(value=DELETION_OLDER)
        self.deletion_days_var = tk.StringVar(value=str(DEFAULT_OLDER_THAN_DAYS))
        self.deletion_target_var = tk.StringVar()
        self.deletion_message_var = tk.StringVar()
        self.delete_button: ttk.Button | None = None
        self._buildWidgets(config, config_path, db_path, api_key_status)
        if self.delete_button is not None:
            self.refreshDeletionPreview()
            for var in (self.deletion_mode_var, self.deletion_days_var):
                var.trace_add("write", self._onDeletionRangeChanged)
        self.nickname_entry.focus_set()
        self._grab = GrabWhenVisible(window)
        self._grab.start()

    def _buildWidgets(
        self, config: AppConfig, config_path: Path, db_path: Path | None, api_key_status: str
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

        label("自分のニックネーム:")
        self.nickname_entry = ttk.Entry(frame, textvariable=self.nickname_var, width=32)
        self.nickname_entry.grid(row=row, column=1, sticky="w", pady=2)
        row += 1
        note("ゲーム内の今の名前を、大文字と小文字も含めて正確に入力してください")
        row += 1

        label("1秒あたりのリクエスト数:")
        ttk.Entry(frame, textvariable=self.rate_var, width=8).grid(
            row=row, column=1, sticky="w", pady=2
        )
        row += 1
        note(
            f"{formatRate(RATE_MIN)}〜{formatRate(RATE_MAX)}。API の上限は毎秒1回です。"
            "次の同期から使います"
        )
        row += 1

        label("対象モード:")
        modes_frame = ttk.Frame(frame)
        modes_frame.grid(row=row, column=1, sticky="w", pady=2)
        for column, mode in enumerate(SELECTABLE_MODES):
            ttk.Checkbutton(modes_frame, text=MODE_NAMES[mode], variable=self.mode_vars[mode]).grid(
                row=0, column=column, padx=(0, 12)
            )
        row += 1
        other_modes = [mode for mode in config.target_modes if mode not in SELECTABLE_MODES]
        # 文の途中で折り返さないように、文ごとに改行する
        mode_note = (
            "選んだモードの試合だけ、参加者を取得します\n外しても、取得済みの人は検索できます"
        )
        if other_modes:
            names = "、".join(MODE_NAMES.get(mode, str(mode)) for mode in other_modes)
            mode_note += f"\n設定ファイルで指定した {names} は、そのまま残します"
        note(mode_note)
        row += 1

        ttk.Checkbutton(frame, text="検索結果から bot を除く", variable=self.exclude_bots_var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(2, 8)
        )
        row += 1

        ttk.Separator(frame).grid(row=row, column=0, columnspan=2, sticky="ew", pady=6)
        row += 1
        # 以下は表示だけ(APIキーは見つかった場所だけで、値は出さない)
        for title, value in (
            ("APIキー:", api_key_status),
            ("設定ファイル:", str(config_path)),
            ("DB:", "" if db_path is None else str(db_path)),
        ):
            label(title)
            ttk.Label(frame, text=value, wraplength=wrap, justify="left").grid(
                row=row, column=1, sticky="w", pady=2
            )
            row += 1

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
                "参加者ごと消し、DB のファイルも小さくします。キャラクター名と設定は残します\n"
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
            f"対象: {describeTarget(summary)}", can_delete=summary.game_count > 0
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
        if not self._confirm(DELETION_CONFIRM_TITLE, describeConfirmation(summary)):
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
        self._showDeletionMessage(describeResult(result))

    def _askYesNo(self, title: str, message: str) -> bool:
        # 取り消せない操作なので、既定のボタンは [いいえ] にする
        return messagebox.askyesno(
            title, message, parent=self.window, icon=messagebox.WARNING, default=messagebox.NO
        )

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
        return SettingsForm(
            my_nickname=self.nickname_var.get(),
            rate_text=self.rate_var.get(),
            selected_modes=frozenset(mode for mode, var in self.mode_vars.items() if var.get()),
            exclude_bots=self.exclude_bots_var.get(),
        )

    def save(self) -> None:
        try:
            new_config = applySettingsForm(self._config, self.form())
        except SettingsError as error:
            self.error_var.set(str(error))
            return
        try:
            saveConfig(new_config, self._config_path)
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
