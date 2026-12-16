# PyInstaller の設定。docs/PLAN.md A5-1。
# ビルドは scripts/build_exe.py から行う(ビルドの後で、含めてはいけないファイルがないかを検査する)。
#
# - onedir 形式(フォルダ一式)。onefile 形式は起動のたびに一時フォルダへ展開するので遅い
# - 端末のウィンドウは出さない(console=False)。ダブルクリックで画面だけが開く
# - data/ 配下(APIキーのファイルを含む)、samples/、DB、設定ファイルは含めない。
#   datas に入れるのは、ライセンスの画面に出す文(リポジトリの src の中のテキストファイル)だけ
# - UPX は使わない(ウイルス対策ソフトの誤検知を減らすため)
from pathlib import Path

ROOT = Path(SPECPATH).parent  # SPECPATH(この spec のフォルダ)は PyInstaller が用意する
# exe とフォルダの名前は、プロジェクトのフォルダ名に合わせる(ユーザーの決定。PLAN.md 13章)。
# scripts/build_exe.py の APP_NAME と同じにする
APP_NAME = "ER-encounter-search"
# ライセンスの画面に出す文(licenses.py が、パッケージの中から読む)
LICENSE_TEXTS = ROOT / "src" / "er_encounter_search" / "license_texts"

a = Analysis(
    [str(ROOT / "packaging" / "gui_entry.py")],
    # 編集可能インストールの読み込みの仕組みに頼らず、ソースのフォルダから直接探す
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[(str(LICENSE_TEXTS), "er_encounter_search/license_texts")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # urllib3 の、Python 3.13 以前の向けの読み込み(backports.zstd)を、PyInstaller が
    # setuptools の中の同梱版に結び付けて、setuptools 一式を入れてしまう。
    # 3.14 以降の urllib3 は標準ライブラリの compression.zstd を使うので、setuptools は要らない。
    # (backports を除くと PyInstaller の hook とぶつかってビルドが止まるので、除かない)
    excludes=["setuptools", "_distutils_hack", "pkg_resources"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
