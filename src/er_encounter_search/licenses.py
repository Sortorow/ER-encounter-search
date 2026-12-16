"""ライセンスの画面に出す、このツールと使っているソフトウェアのライセンス。

ライセンス文は license_texts/ のテキストファイルで持つ(exe にも同じファイルを入れる)。
実行時にパッケージの情報(dist-info)から読む形にしないのは、exe にはその情報が入らないため。
ファイルは scripts/collect_licenses.py で集め直す。元と同じかは、テストで確かめる。
"""

import sys
from dataclasses import dataclass
from importlib import resources

PACKAGE_NAME = "er_encounter_search"
LICENSE_TEXTS_DIR = "license_texts"
# 見出しとライセンス文の間の線
HEADER_RULE = "-" * 72


@dataclass(frozen=True)
class LicenseEntry:
    """ライセンスの画面の1項目。"""

    name: str
    license_name: str
    url: str
    usage: str
    # license_texts/ の中のファイル名
    file_name: str
    # 見出しに足す行(なければ空)
    notes: tuple[str, ...] = ()


def pythonLicenseUrl() -> str:
    """動いている Python の、組み込まれているソフトウェアの一覧と条件のページ。"""
    major, minor = sys.version_info[:2]
    return f"https://docs.python.org/{major}.{minor}/license.html"


LICENSE_ENTRIES: tuple[LicenseEntry, ...] = (
    LicenseEntry(
        name="ER-encounter-search",
        license_name="MIT License",
        url="https://github.com/Sortorow/ER-encounter-search",
        usage="このツール",
        file_name="er-encounter-search.txt",
    ),
    LicenseEntry(
        name="requests",
        license_name="Apache-2.0",
        url="https://github.com/psf/requests",
        usage="API の呼び出しと、言語データのダウンロード",
        file_name="requests.txt",
    ),
    LicenseEntry(
        name="urllib3",
        license_name="MIT License",
        url="https://github.com/urllib3/urllib3",
        usage="requests が使う(通信)",
        file_name="urllib3.txt",
    ),
    LicenseEntry(
        name="certifi",
        license_name="MPL-2.0",
        url="https://github.com/certifi/python-certifi",
        usage="requests が使う(https の証明書の確認)",
        file_name="certifi.txt",
        notes=("ソースは、上の入手先から手に入ります",),
    ),
    LicenseEntry(
        name="charset-normalizer",
        license_name="MIT License",
        url="https://github.com/jawah/charset_normalizer",
        usage="requests が使う(文字コードの判定)",
        file_name="charset-normalizer.txt",
    ),
    LicenseEntry(
        name="idna",
        license_name="BSD-3-Clause",
        url="https://github.com/kjd/idna",
        usage="requests が使う(国際化ドメイン名)",
        file_name="idna.txt",
    ),
    LicenseEntry(
        name="Python",
        license_name="PSF License(同梱の部品は、それぞれの条件)",
        url="https://www.python.org/",
        usage=(
            "このツールを動かす本体。exe には、Python と、Python に同梱の部品"
            "(画面の Tcl/Tk、https の OpenSSL、SQLite、libffi、zlib、VC ランタイムなど)が入る"
        ),
        file_name="python.txt",
        notes=(f"Python に組み込まれているソフトウェアの一覧と条件: {pythonLicenseUrl()}",),
    ),
    LicenseEntry(
        name="PyInstaller",
        license_name="GPL-2.0-or-later(ブートローダーの例外あり)",
        url="https://github.com/pyinstaller/pyinstaller",
        usage=(
            "exe 化。exe の起動の部分(ブートローダー)が exe に入る。ソースから動かすときは使わない"
        ),
        file_name="pyinstaller.txt",
    ),
)


def loadLicenseText(entry: LicenseEntry) -> str:
    """ライセンス文を読む。ファイルがなければ OSError(FileNotFoundError)。"""
    path = resources.files(PACKAGE_NAME).joinpath(LICENSE_TEXTS_DIR, entry.file_name)
    return path.read_text(encoding="utf-8")


def describeLicense(entry: LicenseEntry, text: str) -> str:
    """画面に出す文(名前、ライセンス名、入手先、用途の見出しと、ライセンス文)。"""
    lines = [
        entry.name,
        f"ライセンス: {entry.license_name}",
        f"入手先: {entry.url}",
        f"用途: {entry.usage}",
        *entry.notes,
        HEADER_RULE,
        "",
        text,
    ]
    return "\n".join(lines)
