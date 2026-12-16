"""ライセンスの画面に出す文(licenses.py と scripts/collect_licenses.py)のテスト。

入れてある文が元(リポジトリの LICENSE、.venv の各パッケージのライセンスのファイル、
Python の LICENSE.txt)と同じかも確かめる。ライブラリや Python を更新して文が変わったら、
scripts/collect_licenses.py を実行して集め直す。
"""

import importlib.util
import sys
from pathlib import Path

import pytest

from er_encounter_search.licenses import (
    HEADER_RULE,
    LICENSE_ENTRIES,
    LicenseEntry,
    describeLicense,
    loadLicenseText,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "collect_licenses.py"


def loadScript():
    spec = importlib.util.spec_from_file_location("collect_licenses", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


collect_licenses = loadScript()


def entryByName(name: str) -> LicenseEntry:
    return next(entry for entry in LICENSE_ENTRIES if entry.name == name)


def testEveryEntryHasLicenseText():
    for entry in LICENSE_ENTRIES:
        assert loadLicenseText(entry).strip(), entry.name


def testEntriesAndFilesCorrespondOneToOne():
    file_names = [entry.file_name for entry in LICENSE_ENTRIES]
    assert len(set(file_names)) == len(file_names)
    names = [entry.name for entry in LICENSE_ENTRIES]
    assert len(set(names)) == len(names)
    # 画面に出さないファイルを置いたままにしない
    on_disk = {path.name for path in collect_licenses.OUT_DIR.glob("*")}
    assert on_disk == set(file_names)


def testLicenseTextsAreSameAsSources():
    texts = collect_licenses.buildLicenseTexts()
    differences = collect_licenses.findDifferences(texts, collect_licenses.OUT_DIR)
    assert differences == [], "scripts/collect_licenses.py を実行して集め直してください"


def testThisToolComesFirstWithItsOwnLicense():
    entry = LICENSE_ENTRIES[0]
    assert entry.name == "ER-encounter-search"
    assert entry.license_name == "MIT License"
    repository_license = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert loadLicenseText(entry).rstrip("\n") == repository_license.rstrip("\n")


def testRequestsTextIncludesNotice():
    # Apache-2.0 では、NOTICE も一緒に示す
    assert "\n----- NOTICE -----\n" in loadLicenseText(entryByName("requests"))


def testPythonEntryLinksToDocsOfRunningVersion():
    major, minor = sys.version_info[:2]
    notes = entryByName("Python").notes
    assert any(f"https://docs.python.org/{major}.{minor}/license.html" in note for note in notes)


def testDescribeLicensePutsHeaderBeforeText():
    entry = LicenseEntry(
        name="example",
        license_name="MIT License",
        url="https://example.invalid/example",
        usage="テスト",
        file_name="example.txt",
        notes=("補足",),
    )
    assert describeLicense(entry, "BODY\n") == "\n".join(
        [
            "example",
            "ライセンス: MIT License",
            "入手先: https://example.invalid/example",
            "用途: テスト",
            "補足",
            HEADER_RULE,
            "",
            "BODY\n",
        ]
    )


def testJoinSourcesLabelsSecondFileOnward():
    joined = collect_licenses.joinSources([("LICENSE", "A\n\n\n"), ("NOTICE", "B")])
    assert joined == "A\n\n----- NOTICE -----\n\nB\n"


def testFindDifferencesReportsMissingChangedAndExtraFiles(tmp_path):
    texts = {"a.txt": "A\n", "b.txt": "B\n", "c.txt": "C\n"}
    (tmp_path / "a.txt").write_text("A\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("old\n", encoding="utf-8")
    (tmp_path / "extra.txt").write_text("X\n", encoding="utf-8")
    assert collect_licenses.findDifferences(texts, tmp_path) == [
        "b.txt: 中身が違います",
        "c.txt: ありません",
        "extra.txt: 余分です",
    ]


def testWriteLicenseTextsWritesLfAndRemovesExtraFiles(tmp_path):
    out_dir = tmp_path / "license_texts"
    out_dir.mkdir()
    (out_dir / "extra.txt").write_text("X\n", encoding="utf-8")
    texts = {"a.txt": "line1\nline2\n"}
    collect_licenses.writeLicenseTexts(texts, out_dir)
    assert sorted(path.name for path in out_dir.iterdir()) == ["a.txt"]
    assert (out_dir / "a.txt").read_bytes() == b"line1\nline2\n"
    assert collect_licenses.findDifferences(texts, out_dir) == []


def testMissingPackageIsReported():
    with pytest.raises(collect_licenses.SourceNotFoundError, match="入っていません"):
        collect_licenses.readPackageFile("no-such-package-for-er-test", "licenses/LICENSE")
