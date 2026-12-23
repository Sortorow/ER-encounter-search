"""ライセンスの画面。設定画面の [ライセンス...] から開く。

- 左の一覧で選んだもののライセンス文を、右に出す(licenses.py)。
- 文は書き換えられないが、選んでコピー(Ctrl+C)はできる。
- 開いている間は、設定画面を操作できない。閉じたら on_closed を呼ぶ(設定画面に操作を戻す)。
"""

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from er_encounter_search.gui.window_grab import GrabWhenVisible
from er_encounter_search.licenses import (
    LICENSE_ENTRIES,
    LicenseEntry,
    describeLicense,
    loadLicenseText,
)

# 一覧の幅(文字数)と、ライセンス文の欄の大きさ(文字数と行数)
LIST_WIDTH_CHARS = 22
TEXT_WIDTH_CHARS = 82
TEXT_HEIGHT_LINES = 30

type LoadText = Callable[[LicenseEntry], str]


class LicenseDialog:
    """ライセンスのウィンドウ。load_text は、テストで読み込みの失敗を起こすためのもの。"""

    def __init__(
        self,
        parent: tk.Tk | tk.Toplevel,
        *,
        entries: tuple[LicenseEntry, ...] = LICENSE_ENTRIES,
        load_text: LoadText = loadLicenseText,
        on_closed: Callable[[], None] | None = None,
    ):
        self._entries = entries
        self._load_text = load_text
        self._on_closed = on_closed
        self.closed = False

        window = tk.Toplevel(parent)
        self.window = window
        window.title("ライセンス")
        window.transient(parent)
        window.geometry(f"+{parent.winfo_rootx() + 40}+{parent.winfo_rooty() + 40}")
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        self._buildWidgets()
        self.select(0)
        self.listbox.focus_set()
        self._grab = GrabWhenVisible(window)
        self._grab.start()

    def _buildWidgets(self) -> None:
        frame = ttk.Frame(self.window, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)

        # 選んだ行は、ほかの欄で文を選んでも消えないようにする(exportselection=False)
        self.listbox = tk.Listbox(
            frame, width=LIST_WIDTH_CHARS, exportselection=False, activestyle="none"
        )
        for entry in self._entries:
            self.listbox.insert("end", entry.name)
        self.listbox.grid(row=0, column=0, sticky="ns", padx=(0, 8))
        self.listbox.bind("<<ListboxSelect>>", self._onListSelect)

        text_frame = ttk.Frame(frame)
        text_frame.grid(row=0, column=1, sticky="nsew")
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        # ライセンス文は桁をそろえて書かれているので、等幅の文字にする
        self.text = tk.Text(
            text_frame,
            width=TEXT_WIDTH_CHARS,
            height=TEXT_HEIGHT_LINES,
            wrap="word",
            font="TkFixedFont",
            padx=6,
            pady=4,
            state="disabled",
        )
        scrollbar = ttk.Scrollbar(text_frame, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        # 書き換えられない(disabled)欄は、クリックしても入力の対象にならず、Ctrl+C が効かない。
        # クリックで入力の対象にして、選んだ文をコピーできるようにする
        self.text.bind("<Button-1>", self._focusText, add="+")

        ttk.Button(frame, text="閉じる", command=self.close).grid(
            row=1, column=0, columnspan=2, sticky="e", pady=(8, 0)
        )

    def _focusText(self, _event: object) -> None:
        self.text.focus_set()

    def _onListSelect(self, _event: object) -> None:
        selection = self.listbox.curselection()
        if selection:
            self._showEntry(selection[0])

    def select(self, index: int) -> None:
        """一覧の index 番目を選び、そのライセンス文を出す。"""
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.activate(index)
        self.listbox.see(index)
        self._showEntry(index)

    def _showEntry(self, index: int) -> None:
        entry = self._entries[index]
        try:
            text = self._load_text(entry)
        except OSError as error:
            text = f"ライセンス文を読めませんでした: {error}"
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", describeLicense(entry, text))
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)

    def shownText(self) -> str:
        """右の欄に出している文(テスト用)。"""
        return self.text.get("1.0", "end-1c")

    def focus(self) -> None:
        """前に出す(もう開いているときに、もう一度開こうとしたら)。"""
        self.window.lift()
        self.listbox.focus_set()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._grab.cancel()
        self.window.grab_release()
        self.window.destroy()
        if self._on_closed is not None:
            self._on_closed()
