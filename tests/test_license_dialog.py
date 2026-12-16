"""ライセンスの画面(gui/license_dialog.py)のテスト。ウィンドウは隠したまま動かす。

設定画面から開く流れは test_gui_app.py で確かめる。
Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import tkinter as tk

import pytest

from er_encounter_search.gui.license_dialog import LicenseDialog
from er_encounter_search.licenses import LICENSE_ENTRIES, LicenseEntry, loadLicenseText


@pytest.fixture
def tk_root():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass  # テストの中で閉じた


def openDialog(root: tk.Tk, **kwargs) -> LicenseDialog:
    dialog = LicenseDialog(root, **kwargs)
    dialog.window.withdraw()
    return dialog


def selectByClick(dialog: LicenseDialog, index: int) -> None:
    """一覧の行をクリックで選んだときと同じように、選んでから知らせる。

    隠したウィンドウには event_generate のイベントが届かないので、結び付けを確かめてから、
    結び付けた処理を直接呼ぶ。
    """
    assert "_onListSelect" in dialog.listbox.bind("<<ListboxSelect>>")
    dialog.listbox.selection_clear(0, "end")
    dialog.listbox.selection_set(index)
    dialog._onListSelect(None)


def testListsEveryEntryAndShowsThisToolFirst(tk_root):
    dialog = openDialog(tk_root)
    assert list(dialog.listbox.get(0, "end")) == [entry.name for entry in LICENSE_ENTRIES]
    assert dialog.listbox.curselection() == (0,)
    shown = dialog.shownText()
    assert shown.startswith("ER-encounter-search\nライセンス: MIT License\n")
    assert loadLicenseText(LICENSE_ENTRIES[0]) in shown


def testSelectingEntryShowsItsLicense(tk_root):
    dialog = openDialog(tk_root)
    index = next(i for i, entry in enumerate(LICENSE_ENTRIES) if entry.name == "requests")
    selectByClick(dialog, index)
    shown = dialog.shownText()
    assert shown.startswith("requests\nライセンス: Apache-2.0\n")
    assert "https://github.com/psf/requests" in shown
    assert loadLicenseText(LICENSE_ENTRIES[index]) in shown
    # 前に出していた文は残らない
    assert "ER-encounter-search" not in shown


def testTextCannotBeEditedButCanTakeFocusForCopy(tk_root):
    dialog = openDialog(tk_root)
    assert str(dialog.text.cget("state")) == "disabled"
    # 書き換えられない欄でも、クリックで入力の対象にして Ctrl+C を効かせる
    assert "_focusText" in dialog.text.bind("<Button-1>")
    dialog._focusText(None)


def testLoadFailureIsShownInsteadOfText(tk_root):
    entry = LicenseEntry(
        name="missing",
        license_name="MIT License",
        url="https://example.invalid/missing",
        usage="テスト",
        file_name="missing.txt",
    )

    def failToLoad(_entry: LicenseEntry) -> str:
        raise FileNotFoundError("missing.txt")

    dialog = openDialog(tk_root, entries=(entry,), load_text=failToLoad)
    shown = dialog.shownText()
    assert shown.startswith("missing\n")
    assert "ライセンス文を読めませんでした: missing.txt" in shown


def testCloseCallsOnClosedOnce(tk_root):
    closed: list[bool] = []
    dialog = openDialog(tk_root, on_closed=lambda: closed.append(True))
    dialog.close()
    dialog.close()
    assert dialog.closed
    assert closed == [True]
    assert not dialog.window.winfo_exists()


def testEscapeIsBoundToClose(tk_root):
    dialog = openDialog(tk_root)
    assert dialog.window.bind("<Escape>")
    assert dialog.window.protocol("WM_DELETE_WINDOW")
