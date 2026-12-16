"""ライセンスの画面に出す文を集めて、src/er_encounter_search/license_texts/ に書く。

使い方(リポジトリのルートで、開発用の依存を入れた .venv で):
  .venv\\Scripts\\python scripts/collect_licenses.py
      集め直して書き込む
  .venv\\Scripts\\python scripts/collect_licenses.py --check
      書き込まずに、今のファイルが元と同じかだけを確かめる(違えば終了コード 1)

元にするもの:
  - リポジトリの LICENSE(このツール)
  - .venv に入っている各パッケージのライセンスのファイル(dist-info の licenses/)
  - Python のインストール先の LICENSE.txt(Tcl/Tk・OpenSSL など、同梱の部品の条件も入っている)

ライブラリや Python を更新して文が変わると、テスト(tests/test_licenses.py)が失敗する。
そのときは、これを実行して集め直す。API は呼ばない。
"""

import argparse
import sys
from importlib import metadata
from pathlib import Path

from er_encounter_search.licenses import LICENSE_ENTRIES, LICENSE_TEXTS_DIR

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = REPO_ROOT / "src" / "er_encounter_search" / LICENSE_TEXTS_DIR
APP_LICENSE_PATH = REPO_ROOT / "LICENSE"
APP_FILE_NAME = "er-encounter-search.txt"
PYTHON_FILE_NAME = "python.txt"
# ファイル名 → (パッケージの名前, dist-info の中のファイル)。2つ以上なら、つなげて1つにする
PACKAGE_SOURCES: dict[str, tuple[str, tuple[str, ...]]] = {
    "requests.txt": ("requests", ("licenses/LICENSE", "licenses/NOTICE")),
    "urllib3.txt": ("urllib3", ("licenses/LICENSE.txt",)),
    "certifi.txt": ("certifi", ("licenses/LICENSE",)),
    "charset-normalizer.txt": ("charset-normalizer", ("licenses/LICENSE",)),
    "idna.txt": ("idna", ("licenses/LICENSE.md",)),
    "pyinstaller.txt": ("pyinstaller", ("licenses/COPYING.txt",)),
}


class SourceNotFoundError(Exception):
    """元のファイルが見つからない。"""


def normalizeText(text: str) -> str:
    """末尾の改行を1つにそろえる(中身は変えない)。"""
    return text.rstrip("\n") + "\n"


def joinSources(parts: list[tuple[str, str]]) -> str:
    """(ファイル名, 中身) をつなげる。2つ目からは、どのファイルかの見出しを付ける。"""
    texts = [normalizeText(parts[0][1])]
    for file_name, text in parts[1:]:
        texts.append(f"\n----- {file_name} -----\n\n{normalizeText(text)}")
    return "".join(texts)


def readPackageFile(package: str, relative: str) -> str:
    try:
        distribution = metadata.distribution(package)
    except metadata.PackageNotFoundError:
        raise SourceNotFoundError(f"パッケージ {package} が入っていません") from None
    text = distribution.read_text(relative)
    if text is None:
        raise SourceNotFoundError(f"{package} の {relative} が見つかりません")
    return text


def readFile(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise SourceNotFoundError(f"{path} が見つかりません") from None


def buildLicenseTexts() -> dict[str, str]:
    """ファイル名 → 書く中身。元が見つからなければ SourceNotFoundError。"""
    texts = {
        APP_FILE_NAME: normalizeText(readFile(APP_LICENSE_PATH)),
        PYTHON_FILE_NAME: normalizeText(readFile(Path(sys.base_prefix) / "LICENSE.txt")),
    }
    for file_name, (package, relatives) in PACKAGE_SOURCES.items():
        parts = [
            (Path(relative).name, readPackageFile(package, relative)) for relative in relatives
        ]
        texts[file_name] = joinSources(parts)
    expected = {entry.file_name for entry in LICENSE_ENTRIES}
    if set(texts) != expected:
        # 画面の項目(licenses.py)と、ここで集めるものを食い違わせない
        raise ValueError(f"集めるファイルが画面の項目と違います: {sorted(set(texts) ^ expected)}")
    return texts


def findDifferences(texts: dict[str, str], out_dir: Path) -> list[str]:
    """今のファイルと違うもの(足りない、中身が違う、余分)の説明を返す。同じなら空。"""
    differences = []
    for file_name, text in sorted(texts.items()):
        path = out_dir / file_name
        if not path.is_file():
            differences.append(f"{file_name}: ありません")
        elif path.read_text(encoding="utf-8") != text:
            differences.append(f"{file_name}: 中身が違います")
    if out_dir.is_dir():
        for path in sorted(out_dir.glob("*.txt")):
            if path.name not in texts:
                differences.append(f"{path.name}: 余分です")
    return differences


def writeLicenseTexts(texts: dict[str, str], out_dir: Path) -> None:
    """ファイルを書く。余分な .txt は消す。改行は LF で書く。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    for path in out_dir.glob("*.txt"):
        if path.name not in texts:
            path.unlink()
    for file_name, text in texts.items():
        (out_dir / file_name).write_text(text, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ライセンスの画面に出す文を集める")
    parser.add_argument(
        "--check", action="store_true", help="書き込まずに、元と同じかだけを確かめる"
    )
    args = parser.parse_args(argv)

    try:
        texts = buildLicenseTexts()
    except SourceNotFoundError as error:
        print(f"集められませんでした: {error}", file=sys.stderr)
        return 1
    differences = findDifferences(texts, OUT_DIR)
    if args.check:
        if differences:
            print("ライセンス文が元と違います。scripts/collect_licenses.py を実行してください:")
            for line in differences:
                print(f"  {line}")
            return 1
        print("ライセンス文は元と同じです")
        return 0
    writeLicenseTexts(texts, OUT_DIR)
    if differences:
        for line in differences:
            print(f"  {line}")
        print(f"書き直しました: {OUT_DIR}")
    else:
        print("変更はありません")
    return 0


if __name__ == "__main__":
    sys.exit(main())
