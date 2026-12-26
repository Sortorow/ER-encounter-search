"""exe をビルドし、含めてはいけないファイルが入っていないかを検査する。docs/PLAN.md A5-1。

使い方(リポジトリのルートで):
  .venv\\Scripts\\python scripts/build_exe.py
      ビルドしてから検査する。出来上がるのは dist/ER-encounter-search/(フォルダごとコピーして使う)
      ライブラリの版が packaging/constraints-exe.txt と違えば、ビルドしない
  .venv\\Scripts\\python scripts/build_exe.py --check-only [--app-dir <フォルダ>]
      ビルドせずに検査だけする(既定は dist/ER-encounter-search/。コピーした先も検査できる)

検査はファイルとフォルダの名前だけで行い、中身は読まない(APIキーのファイルを読まないため)。
あわせて、ライセンスの画面に出す文が入っているかも、名前で確かめる。
API は呼ばない。
"""

import argparse
import subprocess
import sys
from importlib import metadata
from pathlib import Path

from er_encounter_search.licenses import LICENSE_ENTRIES, LICENSE_TEXTS_DIR, PACKAGE_NAME

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "packaging" / "er_encounter_search.spec"
# exe に入るライブラリと、exe を作る道具の版
CONSTRAINTS_PATH = REPO_ROOT / "packaging" / "constraints-exe.txt"
# exe とフォルダの名前(プロジェクトのフォルダ名に合わせる)。spec の APP_NAME と同じにする
APP_NAME = "ER-encounter-search"
DIST_DIR = REPO_ROOT / "dist"
WORK_DIR = REPO_ROOT / "build"
EXE_NAME = APP_NAME + (".exe" if sys.platform == "win32" else "")

# DB とその付属のファイル(同期のロックを含む)
DB_FILE_SUFFIXES = (".db", ".db-wal", ".db-shm", ".sync.lock", ".db.backup")
# exe のフォルダの中の、ライセンスの画面に出す文の置き場所(_internal は PyInstaller の既定)
LICENSE_TEXTS_IN_APP = Path("_internal") / PACKAGE_NAME / LICENSE_TEXTS_DIR


def describeForbidden(relative: Path) -> str | None:
    """exe のフォルダに含めてはいけないものなら、その理由を返す。

    名前は大文字と小文字を区別しない。
    """
    parts = [part.lower() for part in relative.parts]
    if not parts:
        return None
    name = parts[-1]
    for parent, child in zip(parts, parts[1:], strict=False):
        if parent == "data" and child == "private":
            return "data/private(APIキーの置き場所)"
    if name.startswith("my_x_api_key"):
        return "APIキーのファイル"
    if "samples" in parts:
        return "生の API のレスポンス(samples/)"
    if name.endswith(DB_FILE_SUFFIXES):
        return "DB のファイル(他プレイヤーのニックネームを含む)"
    if name in ("config.json", "config.json.broken"):
        return "設定ファイル"
    if name.startswith("er_encounter.log"):
        return "ログ"
    if name == ".env":
        return "環境変数のファイル"
    return None


def findForbiddenFiles(app_dir: Path) -> list[tuple[Path, str]]:
    """含めてはいけないファイルとフォルダを探す。(app_dir からの相対パス, 理由) の一覧を返す。

    名前だけを見て、ファイルは開かない。
    """
    found: list[tuple[Path, str]] = []
    for path in sorted(app_dir.rglob("*")):
        relative = path.relative_to(app_dir)
        reason = describeForbidden(relative)
        if reason is not None:
            found.append((relative, reason))
    return found


def findMissingLicenseTexts(app_dir: Path) -> list[Path]:
    """入っていないライセンス文の、app_dir からの相対パスの一覧を返す。名前だけを見る。"""
    paths = [LICENSE_TEXTS_IN_APP / entry.file_name for entry in LICENSE_ENTRIES]
    return [path for path in paths if not (app_dir / path).is_file()]


def readPinnedVersions(path: Path = CONSTRAINTS_PATH) -> dict[str, str]:
    """固定した版({ライブラリの名前: 版})を読む。"""
    pinned = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, version = line.split("==")
            pinned[name] = version
    return pinned


def findVersionMismatches(pinned: dict[str, str]) -> list[str]:
    """入っている版が、固定した版と違うライブラリの説明を返す。"""
    mismatches = []
    for name, version in pinned.items():
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed = "なし"
        if installed != version:
            mismatches.append(f"{name}: 入っている版 {installed}、固定した版 {version}")
    return mismatches


def build() -> None:
    """PyInstaller で exe をビルドする。失敗したら subprocess.CalledProcessError。"""
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(WORK_DIR),
        str(SPEC_PATH),
    ]
    subprocess.run(command, check=True, cwd=REPO_ROOT)


def checkAppDir(app_dir: Path) -> int:
    """出来上がったフォルダを検査して、結果を表示する。問題がなければ 0。"""
    exe_path = app_dir / EXE_NAME
    if not exe_path.is_file():
        print(f"exe が見つかりません: {exe_path}", file=sys.stderr)
        return 1
    found = findForbiddenFiles(app_dir)
    if found:
        header = "含めてはいけないものが入っています。このフォルダは使わないでください:"
        print(header, file=sys.stderr)
        for relative, reason in found:
            print(f"  {relative}({reason})", file=sys.stderr)
        return 1
    missing = findMissingLicenseTexts(app_dir)
    if missing:
        print("ライセンスの画面に出す文が入っていません:", file=sys.stderr)
        for relative in missing:
            print(f"  {relative}", file=sys.stderr)
        return 1
    files = [path for path in app_dir.rglob("*") if path.is_file()]
    total_mb = sum(path.stat().st_size for path in files) / 1024 / 1024
    print(f"検査に通りました: {app_dir}")
    print(f"  ファイル {len(files)} 個、合計 {total_mb:.1f}MB")
    print("  data/private、APIキーのファイル、DB、設定ファイル、ログ、samples は含まれていません")
    print(f"  ライセンスの画面に出す文 {len(LICENSE_ENTRIES)} 個が入っています")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="exe のビルドと検査")
    parser.add_argument("--check-only", action="store_true", help="ビルドせずに検査だけする")
    parser.add_argument(
        "--app-dir",
        type=Path,
        default=DIST_DIR / APP_NAME,
        help=f"検査するフォルダ(既定: dist/{APP_NAME})",
    )
    args = parser.parse_args(argv)

    if not args.check_only:
        mismatches = findVersionMismatches(readPinnedVersions())
        if mismatches:
            print("ライブラリの版が、固定した版と違うので、ビルドしません:", file=sys.stderr)
            for mismatch in mismatches:
                print(f"  {mismatch}", file=sys.stderr)
            print(
                '  python -m pip install -e ".[dev]" -c packaging/constraints-dev.txt で揃えます',
                file=sys.stderr,
            )
            return 1
        # PyInstaller の出力より先に出るように、すぐ書き出す
        print("PyInstaller で exe をビルドします", flush=True)
        try:
            build()
        except subprocess.CalledProcessError as error:
            print(f"ビルドに失敗しました(終了コード {error.returncode})", file=sys.stderr)
            return 1
    result = checkAppDir(args.app_dir)
    if result == 0 and not args.check_only:
        print(f"フォルダごと好きな場所にコピーし、中の {EXE_NAME} を起動してください")
    return result


if __name__ == "__main__":
    sys.exit(main())
