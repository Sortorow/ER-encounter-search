"""プレイヤー検索のタブの、キャラの欄のテスト(gui/search_tab.py)。

ウィンドウは隠したまま動かす。データは DB に直接入れる(同期はしない。実際の API は呼ばない)。
名前はすべて偽のもの。Tk を起動できない環境(画面のない CI など)では、スキップする。
"""

import time
import tkinter as tk
from dataclasses import replace

import pytest

from er_encounter_search import config as config_module
from er_encounter_search.config import getDbPath
from er_encounter_search.gui import search_tab
from er_encounter_search.gui.app import EncounterApp
from er_encounter_search.gui.search_tab import (
    EMPTY_QUERY_MESSAGE,
    NO_CHARACTER_MESSAGE,
    NO_SELECTION_MESSAGE,
)
from er_encounter_search.store import db, name_repo
from game_data import addGame, player

# 「ジャン」は「ジャンボ」の名前に含まれる
CHARACTERS = {20: "ジャン", 21: "ジャンボ", 22: "ミジャナ", 23: "アカネ", 24: "カズマ"}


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


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """設定の保存先とアプリのルートを一時フォルダに差し替える(本物のキーのファイルに触れない)。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(config_module, "getAppRoot", lambda: tmp_path / "app")
    monkeypatch.delenv("ER_API_KEY", raising=False)
    return tmp_path


@pytest.fixture
def app(isolated, tk_root):
    application = EncounterApp(tk_root)
    conn = application.conn
    with db.transaction(conn):
        name_repo.replaceGameNames(conn, {name_repo.KIND_CHARACTER: CHARACTERS}, "/l10n/x.txt")
    # Ann は ジャン と ジャンボ、Bob は ミジャナ、Cat は アカネ を使った(カズマ は誰も使っていない)
    addGame(
        conn,
        1,
        "2026-12-10T21:00:00+09:00",
        participants=[
            player("Ann", "ally", 2, team=1, character_num=20),
            player("Bob", "enemy", 1, team=2, character_num=22),
        ],
    )
    addGame(
        conn,
        2,
        "2026-12-11T21:00:00+09:00",
        participants=[
            player("Ann", "enemy", 3, team=2, character_num=21),
            player("Cat", "enemy", 1, team=3, character_num=23),
        ],
    )
    application.refreshAll()
    tk_root.update()
    return application


def typeCharacter(app, text: str) -> None:
    app.search_tab.character_var.set(text)
    # 入力の200ms 後に走る検索を、待たずに実行する
    app.search_tab.runSearch()


def summaryRows(app) -> list[tuple[str, ...]]:
    tree = app.search_tab.summary_tree
    return [tuple(str(v) for v in tree.item(iid, "values"))[:3] for iid in tree.get_children()]


def testSuggestionsAreCharactersParticipantsUsed(app):
    suggest = app.search_tab.character_input
    suggest.onDown()
    # 参加者が使ったキャラだけ、名前の順(カズマ は出ない)
    assert suggest.suggestions() == ["アカネ", "ジャン", "ジャンボ", "ミジャナ"]
    suggest.onEscape()

    # ひらがなでも、先頭が合うキャラを先に出す
    suggest.variable.set("じゃ")
    assert suggest.suggestions() == ["ジャン", "ジャンボ", "ミジャナ"]


def testPickingSuggestionFiltersByThatCharacterOnly(app):
    suggest = app.search_tab.character_input
    suggest.variable.set("じゃ")
    suggest.onDown()
    assert suggest.onReturn() == "break"
    app.search_tab.runSearch()

    # 「ジャン」は「ジャンボ」にも含まれるが、名前と完全に合うので「ジャン」だけで絞り込む
    assert suggest.variable.get() == "ジャン"
    assert summaryRows(app) == [("Ann", "1", "0")]
    assert app.search_tab.result_var.get() == (
        "1 人(bot を除く。最後に会った順。回数はそのキャラの試合)"
    )
    # 右には、その人と同じだった試合を、キャラによらずすべて出す
    assert app.search_tab.detail_title_var.get() == "Ann と同じだった試合(2 件、新しい順)"


def testPartialTextFiltersAllMatchingCharacters(app):
    typeCharacter(app, "じゃ")
    # ジャン、ジャンボ、ミジャナ を使った人。最後に会った日時の新しい順
    assert summaryRows(app) == [("Ann", "1", "1"), ("Bob", "0", "1")]


def testNoMatchingCharacter(app):
    typeCharacter(app, "ゾ")
    assert app.search_tab.result_var.get() == NO_CHARACTER_MESSAGE
    assert summaryRows(app) == []
    assert app.search_tab.detail_title_var.get() == NO_SELECTION_MESSAGE

    # 名前はあっても、誰も使っていないキャラも同じ
    typeCharacter(app, "カズマ")
    assert app.search_tab.result_var.get() == NO_CHARACTER_MESSAGE


def testNicknameAndCharacterTogether(app):
    app.search_tab.query_var.set("ann")
    typeCharacter(app, "ジャンボ")
    assert summaryRows(app) == [("Ann", "0", "1")]
    assert app.search_tab.result_var.get() == (
        "1 人(bot を除く。完全一致の名前が先頭。回数はそのキャラの試合)"
    )

    app.search_tab.query_var.set("bob")
    app.search_tab.runSearch()
    assert summaryRows(app) == []
    assert app.search_tab.result_var.get() == "見つかりませんでした(bot を除く)"


def testClearingBothShowsGuidance(app):
    typeCharacter(app, "アカネ")
    assert summaryRows(app) == [("Cat", "0", "1")]
    typeCharacter(app, "")
    assert app.search_tab.result_var.get() == EMPTY_QUERY_MESSAGE
    assert summaryRows(app) == []


def testNicknameOnlyMessageIsUnchanged(app):
    app.search_tab.query_var.set("ann")
    app.search_tab.runSearch()
    assert app.search_tab.result_var.get() == "1 人(bot を除く。完全一致の名前が先頭)"


def testCharacterTypingWaitsUntilTypingPauses(app, tk_root):
    calls: list[str] = []
    tab = app.search_tab
    tab.runSearch = lambda: calls.append(tab.character_var.get())
    for text in ("ジ", "ジャ", "ジャン"):
        tab.character_var.set(text)
    started = time.monotonic()
    while time.monotonic() - started < 0.5:
        tk_root.update()
        time.sleep(0.01)
    # ニックネームの欄と同じく、続けて打った3文字に対して、検索は最後の1回だけ
    assert calls == ["ジャン"]


def testSetEnabledAlsoAppliesToCharacterInput(app):
    entry = app.search_tab.character_input.entry
    app.search_tab.setEnabled(False)
    assert str(entry.cget("state")) == "disabled"
    app.search_tab.setEnabled(True)
    assert str(entry.cget("state")) == "normal"


def testCandidatesAreRebuiltOnlyWhenTheDbChanges(app, isolated, monkeypatch):
    """文字を打つたびには作り直さない。DB か bot の設定が変われば、次の検索で作り直す。"""
    rebuilt: list[bool] = []
    original = search_tab.listEncounterCharacters

    def count(conn, *, account_id, exclude_bots):
        rebuilt.append(exclude_bots)
        return original(conn, account_id=account_id, exclude_bots=exclude_bots)

    monkeypatch.setattr(search_tab, "listEncounterCharacters", count)
    for text in ("ジ", "ジャ", "ジャン"):
        typeCharacter(app, text)
    assert rebuilt == []

    # 同期(別の接続)で、新しいキャラの参加者が増えた。画面全体の更新を待たずに、次の検索で使える
    other = db.openDb(getDbPath())
    try:
        addGame(other, 3, participants=[player("Dan", "enemy", 1, team=2, character_num=24)])
    finally:
        other.close()
    typeCharacter(app, "カズマ")
    assert rebuilt == [True]
    assert summaryRows(app) == [("Dan", "0", "1")]

    app.config = replace(app.config, exclude_bots=False)
    typeCharacter(app, "カズマ")
    assert rebuilt == [True, False]

    # この画面の接続での変更(データの削除など)の後は、画面の更新で作り直す
    app.refreshAll()
    assert rebuilt == [True, False, False]
