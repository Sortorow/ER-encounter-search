"""設定のウィンドウの「アカウント」の欄。自分のアカウントの一覧と、追加、名前の変更、削除。

どれも設定の保存とは別で、すぐに DB に書く(core/accounts.py)。名前は、小さいウィンドウ(NameDialog)で
入れる。名前が正しいかは、次の同期で分かる(ここでは API を呼ばない)。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from tkinter import ttk

from er_encounter_search.core.accounts import AccountError, AccountInfo, AccountRemoval
from er_encounter_search.display import (
    describeAccountRemoval,
    describeAccountRemoved,
    formatAccountName,
    formatLastSync,
)
from er_encounter_search.gui.settings_layout import (
    ERROR_STYLE,
    Confirm,
    SettingsLayout,
    showText,
)
from er_encounter_search.gui.widgets import ColumnSpec, makeTree
from er_encounter_search.gui.window_grab import GrabWhenVisible
from er_encounter_search.store.sync_lock import SyncLockedError

ACCOUNT_COLUMNS: tuple[ColumnSpec, ...] = (
    ("nickname", "ニックネーム", "ＷＷＷＷＷＷＷＷＷＷＷＷ", "w"),
    ("games", "試合", "99999", "e"),
    ("last_sync", "最終同期", "2026-12-14 21:03", "w"),
)
ACCOUNT_ROWS = 5
ACCOUNTS_NOTE = "同期は、一覧のすべてのアカウントを順番に行います"
ACTIONS_NOTE = (
    "「追加...」: 別のアカウントを足します\n"
    "「名前を変える...」: ゲーム内で名前を変えたときに使います\n"
    "    今までの試合は、同じアカウントのものとして残ります\n"
    "「削除...」: 選んだアカウントを、試合と成績も含めて消します\n"
    "どれも「保存」を押さなくても、すぐに反映します"
)
NAME_NOTE = "ゲーム内の今の名前を、大文字と小文字も含めて正確に入力してください"
ADD_NOTE = f"{NAME_NOTE}\n試合は、次の「同期」か「最新の情報を取得」で取得します"
REMOVAL_CONFIRM_TITLE = "アカウントの削除"
NAME_ENTRY_WIDTH = 30


@dataclass(frozen=True)
class AccountActions:
    """アカウントの一覧と操作。名前が使えなければ AccountError、同期中なら SyncLockedError。"""

    load: Callable[[], Sequence[AccountInfo]]
    add: Callable[[str], None]
    rename: Callable[[int, str], None]
    preview_removal: Callable[[int], AccountRemoval]
    remove: Callable[[int], AccountRemoval]


class NameDialog:
    """名前を入れる小さいウィンドウ。

    submit は、入れた名前を受け取って DB に書く関数。AccountError なら、その文を出して開いたままに
    する。閉じたら on_closed を呼ぶ。
    """

    def __init__(
        self,
        parent: tk.Toplevel,
        *,
        title: str,
        label: str,
        note: str,
        button: str,
        intro: str = "",
        initial: str = "",
        submit: Callable[[str], None],
        on_closed: Callable[[], None],
    ):
        self._submit = submit
        self._on_closed = on_closed
        self.closed = False
        self.window = window = tk.Toplevel(parent)
        window.title(title)
        window.transient(parent)
        window.resizable(False, False)
        window.geometry(f"+{parent.winfo_rootx() + 40}+{parent.winfo_rooty() + 80}")
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())
        window.bind("<Return>", lambda _event: self.submit())

        frame = ttk.Frame(window, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        layout = SettingsLayout(frame)
        if intro:
            layout.addText(intro, whole_row=True, pady=(0, 6))
        layout.addLabel(label)
        self.name_var = tk.StringVar(window, value=initial)
        self.entry = ttk.Entry(frame, textvariable=self.name_var, width=NAME_ENTRY_WIDTH)
        layout.addWidget(self.entry, pady=2)
        layout.addNote(note)
        self.error_var = tk.StringVar(window)
        layout.addText(self.error_var, style=ERROR_STYLE)
        buttons = ttk.Frame(frame)
        layout.addWidget(buttons, whole_row=True, sticky="e", pady=(4, 0))
        ttk.Button(buttons, text=button, command=self.submit).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(buttons, text="キャンセル", command=self.close).grid(row=0, column=1)
        self.entry.select_range(0, "end")
        self.entry.focus_set()
        self._grab = GrabWhenVisible(window)
        self._grab.start()

    def submit(self) -> None:
        try:
            self._submit(self.name_var.get())
        except AccountError as error:
            self.error_var.set(str(error))
            return
        except sqlite3.Error as error:
            self.error_var.set(f"保存できませんでした: {error}")
            return
        self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._grab.cancel()
        self.window.grab_release()
        self.window.destroy()
        on_closed = self._on_closed
        # 持ち合いを外し、閉じたらすぐ消えるようにする(settings_dialog.py)
        del self._submit, self._on_closed
        on_closed()


class AccountSection:
    """「アカウント」の欄。on_name_closed は、名前のウィンドウを閉じた後に呼ぶ。"""

    def __init__(
        self,
        layout: SettingsLayout,
        *,
        actions: AccountActions,
        confirm: Confirm,
        on_name_closed: Callable[[], None],
    ):
        frame = layout.frame
        window = frame.winfo_toplevel()
        assert isinstance(window, tk.Toplevel)
        self._window = window
        self._actions = actions
        self._confirm = confirm
        self._on_name_closed = on_name_closed
        self._infos: list[AccountInfo] = []
        self.name_dialog: NameDialog | None = None
        self.message_var = tk.StringVar()

        layout.addNote(ACCOUNTS_NOTE, whole_row=True)
        table = ttk.Frame(frame)
        layout.addWidget(table, whole_row=True, sticky="ew", pady=(2, 4))
        self.tree = makeTree(
            table, ACCOUNT_COLUMNS, row=0, stretch={"nickname"}, height=ACCOUNT_ROWS
        )
        self.tree.bind("<<TreeviewSelect>>", self._onSelect)
        buttons = ttk.Frame(frame)
        layout.addWidget(buttons, whole_row=True)
        self.add_button = ttk.Button(buttons, text="追加...", command=self.openAdd)
        self.rename_button = ttk.Button(buttons, text="名前を変える...", command=self.openRename)
        self.remove_button = ttk.Button(buttons, text="削除...", command=self.removeSelected)
        for column, button in enumerate((self.add_button, self.rename_button, self.remove_button)):
            button.grid(row=0, column=column, padx=(0, 6))
        self.message_label = layout.addText(self.message_var, whole_row=True, pady=(2, 0))
        layout.addNote(ACTIONS_NOTE, whole_row=True, pady=(2, 0))
        self.refresh()

    def close(self) -> None:
        """ウィンドウを閉じるときに呼ぶ。この欄がすぐ消えるように、参照を外す(settings_dialog.py)。"""
        if self.name_dialog is not None:
            self.name_dialog.close()
        del self._confirm, self._on_name_closed, self._actions

    # ---- 一覧 ----

    def refresh(self) -> None:
        """一覧を読み直す。選んでいたアカウントが残っていれば、選んだままにする。"""
        selected = self.selected()
        self._infos = list(self._actions.load())
        self.tree.delete(*self.tree.get_children())
        for info in self._infos:
            self.tree.insert(
                "",
                "end",
                iid=str(info.account.account_id),
                values=(
                    formatAccountName(info.account.nickname),
                    info.game_count,
                    formatLastSync(info.account.last_sync_at),
                ),
            )
        if selected is not None:
            self.select(selected.account.account_id)
        self._updateButtons()

    def select(self, account_id: int) -> None:
        if self.tree.exists(str(account_id)):
            self.tree.selection_set(str(account_id))
            self._updateButtons()

    def selected(self) -> AccountInfo | None:
        selection = self.tree.selection()
        for info in self._infos:
            if selection and str(info.account.account_id) == selection[0]:
                return info
        return None

    def _onSelect(self, _event: object) -> None:
        self._updateButtons()

    def _updateButtons(self) -> None:
        """選んでいるアカウントがなければ、それに対する操作は押せなくする。"""
        state = "disabled" if self.selected() is None else "normal"
        self.rename_button.configure(state=state)
        self.remove_button.configure(state=state)

    def _showMessage(self, text: str, *, error: bool = False) -> None:
        showText(self.message_var, self.message_label, text, error=error)

    # ---- 操作 ----

    def openAdd(self) -> None:
        """[追加...]"""
        if self.name_dialog is None:
            self.name_dialog = NameDialog(
                self._window,
                title="アカウントの追加",
                label="ニックネーム:",
                note=ADD_NOTE,
                button="追加",
                submit=self._add,
                on_closed=self._onNameClosed,
            )

    def openRename(self) -> None:
        """[名前を変える...]"""
        info = self.selected()
        if info is None or self.name_dialog is not None:
            return
        account_id = info.account.account_id

        def rename(text: str) -> None:
            self._actions.rename(account_id, text)
            self._showMessage(f"名前を「{text.strip()}」に変えました")
            self.refresh()

        self.name_dialog = NameDialog(
            self._window,
            title="名前を変える",
            intro=(
                f"「{formatAccountName(info.account.nickname)}」がゲーム内で名前を変えたときに使います"
                "\n別のアカウントを足すときは、「追加...」を使ってください"
            ),
            label="新しい名前:",
            note=NAME_NOTE,
            button="変える",
            initial=info.account.nickname or "",
            submit=rename,
            on_closed=self._onNameClosed,
        )

    def _add(self, text: str) -> None:
        self._actions.add(text)
        self._showMessage(f"「{text.strip()}」を追加しました")
        self.refresh()

    def _onNameClosed(self) -> None:
        self.name_dialog = None
        self._on_name_closed()

    def removeSelected(self) -> None:
        """[削除...]: 対象を数え、確認してから消す。"""
        info = self.selected()
        if info is None:
            return
        account_id = info.account.account_id
        try:
            removal = self._actions.preview_removal(account_id)
            if not self._confirm(REMOVAL_CONFIRM_TITLE, describeAccountRemoval(removal)):
                return
            self._showMessage("削除しています…")
            # 詰め直し(VACUUM)の間は画面が止まるので、先に表示を描く
            self._window.update_idletasks()
            removal = self._actions.remove(account_id)
        except SyncLockedError as error:
            self._showMessage(str(error), error=True)
            return
        except (sqlite3.Error, OSError) as error:
            self._showMessage(f"削除できませんでした: {error}", error=True)
            return
        self._showMessage(describeAccountRemoved(removal))
        self.refresh()
