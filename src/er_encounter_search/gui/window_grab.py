"""開いている間は元の画面を操作できないようにする(grab)ための部品。設定画面とライセンスの画面で使う。"""

import tkinter as tk

# 表示されるまで grab を試し直す間隔と回数
GRAB_RETRY_MS = 50
GRAB_MAX_TRIES = 40


class GrabWhenVisible:
    """ウィンドウが表示されたら grab する。表示される前は失敗するので、少し待って試し直す。"""

    def __init__(self, window: tk.Toplevel):
        self._window = window
        self._after_id: str | None = None

    def start(self) -> None:
        """grab を掛ける(掛け直す)。"""
        self.cancel()
        self._tryGrab(0)

    def cancel(self) -> None:
        """試し直しの予定を取り消す。ウィンドウを閉じる前に呼ぶ。"""
        if self._after_id is not None:
            self._window.after_cancel(self._after_id)
            self._after_id = None

    def _tryGrab(self, tries: int) -> None:
        self._after_id = None
        try:
            self._window.grab_set()
        except tk.TclError:
            if tries < GRAB_MAX_TRIES:
                self._after_id = self._window.after(GRAB_RETRY_MS, lambda: self._tryGrab(tries + 1))
