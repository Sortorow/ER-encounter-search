"""フェーズ0-5: PyInstaller で exe 化できるかを確かめるための最小の tkinter アプリ。

本番アプリで使う標準ライブラリ(tkinter、sqlite3、ssl)と requests が、
exe の中でも読み込めるかを確かめる。ネットワーク通信はしない。

使い方:
  python scripts/exe_smoke_test.py
  python scripts/exe_smoke_test.py --auto-close 1500 --report report.json
"""

import argparse
import json
import sqlite3
import ssl
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import requests


def collectInfo() -> dict:
    """実行環境の情報を集める。"""
    # SQLite の日時関数が使えるか(本番で unixepoch() を使うため)
    with sqlite3.connect(":memory:") as conn:
        epoch = conn.execute("SELECT unixepoch('2026-12-10T21:34:56+09:00')").fetchone()[0]
    # 証明書ストアを読み込めるか(本番で HTTPS を使うため)
    ssl.create_default_context()
    return {
        "python": sys.version.split()[0],
        "frozen": bool(getattr(sys, "frozen", False)),
        "tk": tk.TkVersion,
        "sqlite": sqlite3.sqlite_version,
        "sqlite_unixepoch": epoch,
        "openssl": ssl.OPENSSL_VERSION,
        "requests": requests.__version__,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="exe 化の動作確認")
    parser.add_argument(
        "--auto-close", type=int, default=0, help="指定したミリ秒後にウィンドウを閉じる"
    )
    parser.add_argument(
        "--report", type=Path, default=None, help="実行環境の情報を書き出す JSON のパス"
    )
    args = parser.parse_args()

    info = collectInfo()

    root = tk.Tk()
    root.title("ER Encounter exe smoke test")
    text = "\n".join(f"{key}: {value}" for key, value in info.items())
    ttk.Label(root, text=text, justify="left").pack(padx=24, pady=24)
    if args.auto_close > 0:
        root.after(args.auto_close, root.destroy)
    root.mainloop()

    if args.report is not None:
        args.report.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
