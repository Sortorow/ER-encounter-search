"""プレイヤー検索のタブ。docs/PLAN.md 4.4節、docs/PLAN_STATS.md 2章。

- 入力欄に文字を打つたびに、200ms 待ってから検索する(API は呼ばない)。
- 入力欄は、ニックネームとキャラの2つ。キャラの欄は、文字を入れると候補を出す(PLAN.md 4.4節)。
  絞り込みの決め方は core/character_match.py。キャラだけでも検索できる。
- 左に見つかった人、右にその人と同じだった試合を出す。
- 左の表は、見出しをクリックすると並べ替える。並べ替えは検索のクエリの中で行う(上限の200人で
  切る前に並べるため)。完全一致の名前は、並べ替えても先頭に残す(PLAN.md 4.3節)。
- 右の試合をダブルクリックするか Enter を押すと、「試合の履歴」のタブでその試合を開く
  (docs/PLAN_STATS.md 3.1節)。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from er_encounter_search.config import AppConfig
from er_encounter_search.core.character_match import (
    CharacterChoice,
    resolveCharacterFilter,
    suggestCharacters,
)
from er_encounter_search.core.normalize import normalizeNickname
from er_encounter_search.core.search_local import (
    DEFAULT_SORT,
    listEncounterCharacters,
    searchPlayers,
)
from er_encounter_search.display import (
    ENCOUNTER_LEGEND_LINES,
    formatCharacter,
    formatDtm,
    formatMode,
    formatParty,
    formatRank,
    formatRelation,
)
from er_encounter_search.gui.widgets import ColumnSpec, HeadingSorter, SuggestEntry, makeTree
from er_encounter_search.store import name_repo, participant_repo
from er_encounter_search.store.db import readDataVersion
from er_encounter_search.store.participant_repo import (
    SORT_ALLY,
    SORT_ENEMY,
    SORT_LAST_MET,
    SORT_NICKNAME,
    PlayerSummary,
)

TAB_TITLE = "プレイヤー検索"
SEARCH_DEBOUNCE_MS = 200
# 検索結果に出す人数の上限(PLAN.md 4.3節)
SEARCH_LIMIT = 200
# 入力欄の幅(「0」の文字の数)。キャラの欄は、長めの名前(全角9文字ほど)が収まる幅
NICKNAME_ENTRY_WIDTH = 24
CHARACTER_ENTRY_WIDTH = 14

# 列の名前は、検索の並べ替えの列(participant_repo.py の SORT_*)と同じにする
SUMMARY_COLUMNS: tuple[ColumnSpec, ...] = (
    (SORT_NICKNAME, "ニックネーム", "ＷＷＷＷＷＷＷＷＷＷＷＷ", "w"),
    (SORT_ALLY, "味方", "9999", "e"),
    (SORT_ENEMY, "敵", "9999", "e"),
    (SORT_LAST_MET, "最後に会った日時", "2026-12-14 21:03", "w"),
)
# 初めてクリックしたときに大きい順にする列(新しい順、多い順)。ニックネームは名前の順から
SUMMARY_FIRST_DESCENDING = (SORT_ALLY, SORT_ENEMY, SORT_LAST_MET)
DETAIL_COLUMNS: tuple[ColumnSpec, ...] = (
    ("dtm", "日時", "2026-12-14 21:03", "w"),
    ("mode", "モード", "Normal", "w"),
    ("relation", "関係", "味方", "w"),
    ("character", "キャラ", "アアアアアア", "w"),
    ("rank", "順位", "#10", "w"),
    ("my_rank", "自分の順位", "#10", "w"),
    ("party", "参加形態", "3人組", "w"),
)

NO_DATA_MESSAGE = "参加者のデータがありません。「同期」を押してください"
EMPTY_QUERY_MESSAGE = (
    "「ニックネーム」か「キャラ」の一部を入れてください(全角と半角などは区別しません)"
)
NO_CHARACTER_MESSAGE = "「キャラ」の欄に合うキャラがいません"
NO_SELECTION_MESSAGE = "左の一覧で人を選ぶと、その人と同じだった試合を表示します"
OPEN_GAME_HINT = (
    "右の試合をダブルクリック(または Enter)すると、「試合の履歴」で参加者全員を表示します"
)
NAMES_MISSING_MESSAGE = (
    "キャラクター名をまだ取得していないので、番号で表示しています。「同期」を押すと名前を取得します"
)


class SearchTab:
    """プレイヤー検索のタブ。Notebook に置く枠(frame)と、その中の部品を持つ。

    DB の接続と設定は、画面(app.py)が持っているものを関数で受け取る。
    設定の保存などで、あとから入れ替わるため。
    """

    def __init__(
        self,
        parent: ttk.Notebook,
        *,
        get_conn: Callable[[], sqlite3.Connection | None],
        get_config: Callable[[], AppConfig],
        on_open_game: Callable[[int], None] | None = None,
    ):
        self._get_conn = get_conn
        self._get_config = get_config
        # 試合を開く操作で呼ぶ関数(引数は game_id)。None なら何もしない
        self._on_open_game = on_open_game
        self._search_after_id: str | None = None
        self._summaries: list[PlayerSummary] = []
        # キャラの欄の候補(参加者が使っていたキャラ)と、候補を作ったときの DB の版と bot の設定
        self._characters: list[CharacterChoice] = []
        self._characters_key: tuple[int, bool] | None = None
        self._selected_nickname: str | None = None
        self.frame = ttk.Frame(parent, padding=(8, 8, 8, 4))
        self._buildWidgets()

    def _buildWidgets(self) -> None:
        frame = self.frame
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        # 上: 検索欄。右の空いたところに、試合を開く操作の案内(行を増やさないように、ここに置く)
        query_row = ttk.Frame(frame)
        query_row.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        query_row.columnconfigure(4, weight=1)
        ttk.Label(query_row, text="ニックネーム:").grid(row=0, column=0, padx=(0, 4))
        self.query_var = tk.StringVar()
        self.query_entry = ttk.Entry(
            query_row, textvariable=self.query_var, width=NICKNAME_ENTRY_WIDTH
        )
        self.query_entry.grid(row=0, column=1)
        self.query_var.trace_add("write", self.onQueryChanged)
        ttk.Label(query_row, text="キャラ:").grid(row=0, column=2, padx=(12, 4))
        # 候補は、タブの枠の中で、下の表に重ねて出す
        self.character_input = SuggestEntry(
            query_row,
            frame,
            width=CHARACTER_ENTRY_WIDTH,
            get_suggestions=self.characterSuggestions,
        )
        self.character_input.entry.grid(row=0, column=3)
        self.character_var = self.character_input.variable
        self.character_var.trace_add("write", self.onQueryChanged)
        ttk.Label(query_row, text=OPEN_GAME_HINT).grid(row=0, column=4, sticky="e", padx=(12, 0))

        # 下: 左に見つかった人、右にその人と同じだった試合
        paned = ttk.Panedwindow(frame, orient="horizontal")
        paned.grid(row=1, column=0, sticky="nsew")
        left = ttk.Frame(paned, padding=(0, 0, 6, 0))
        right = ttk.Frame(paned, padding=(6, 0, 0, 0))
        paned.add(left, weight=2)
        paned.add(right, weight=3)

        self.result_var = tk.StringVar()
        ttk.Label(left, textvariable=self.result_var).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )
        self.summary_tree = makeTree(left, SUMMARY_COLUMNS, row=1, stretch={SORT_NICKNAME})
        self.summary_tree.bind("<<TreeviewSelect>>", self.onSummarySelect)
        width_before = self._summaryWidth()
        self.summary_sorter = HeadingSorter(
            self.summary_tree,
            SUMMARY_COLUMNS,
            on_change=self.runSearch,
            first_descending=SUMMARY_FIRST_DESCENDING,
        )
        self.summary_sorter.setOrder(*DEFAULT_SORT)
        # 見出しの印の分だけ広がった幅を、ニックネームの列から引く(表と、ウィンドウの幅を、
        # 並べ替えを足す前と同じにする。ニックネームの列は、空いた幅に合わせて広がる)
        added = self._summaryWidth() - width_before
        if added > 0:
            nickname_width = self.summary_tree.column(SORT_NICKNAME, "width")
            self.summary_tree.column(SORT_NICKNAME, width=nickname_width - added)

        self.detail_title_var = tk.StringVar(value=NO_SELECTION_MESSAGE)
        ttk.Label(right, textvariable=self.detail_title_var).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )
        self.detail_tree = makeTree(
            right, DETAIL_COLUMNS, row=1, stretch={name for name, *_ in DETAIL_COLUMNS}
        )
        self.detail_tree.bind("<Double-1>", self.onDetailActivate)
        self.detail_tree.bind("<Return>", self.onDetailActivate)
        ttk.Label(right, text="\n".join(ENCOUNTER_LEGEND_LINES), justify="left").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )
        self.names_hint_var = tk.StringVar()
        ttk.Label(right, textvariable=self.names_hint_var, style="Error.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w"
        )

    # ---- 画面(app.py)から呼ぶもの ----

    def refresh(self) -> None:
        """検索結果とキャラクター名の案内を、DB の今の内容で表示し直す。"""
        self._characters_key = None
        self.runSearch()
        self.refreshNamesHint()

    def refreshNamesHint(self) -> None:
        conn = self._get_conn()
        missing = conn is not None and name_repo.countCharacterNames(conn) == 0
        self.names_hint_var.set(NAMES_MISSING_MESSAGE if missing else "")

    def setEnabled(self, enabled: bool) -> None:
        """DB を開けない間は、入力できないようにする。"""
        self.query_entry.configure(state="normal" if enabled else "disabled")
        self.character_input.setEnabled(enabled)

    def cancelPending(self) -> None:
        """待っている検索を取り消す(ウィンドウを閉じる前に呼ぶ)。"""
        if self._search_after_id is not None:
            self.frame.after_cancel(self._search_after_id)
            self._search_after_id = None

    # ---- 検索 ----

    def onQueryChanged(self, *_args: object) -> None:
        """文字を打つたびに呼ばれる。最後の入力から200ms たったら検索する。"""
        if self._search_after_id is not None:
            self.frame.after_cancel(self._search_after_id)
        self._search_after_id = self.frame.after(SEARCH_DEBOUNCE_MS, self.runSearch)

    def characterSuggestions(self, text: str) -> list[str]:
        """キャラの欄の候補(入力が空なら全部)。"""
        return [choice.label for choice in suggestCharacters(self._characters, text)]

    def _refreshCharacters(self, conn: sqlite3.Connection, *, exclude_bots: bool) -> None:
        """キャラの欄の候補を、DB の中身か bot の設定が変わったときだけ作り直す。

        文字を打つたびに作り直すと、試合が増えるほど検索が遅くなるため。この画面の接続が DB を
        書き換えた後(データの削除など)と、接続を開き直した後は、refresh が作り直させる。
        """
        key = (readDataVersion(conn), exclude_bots)
        if key != self._characters_key:
            self._characters = listEncounterCharacters(conn, exclude_bots=exclude_bots)
            self._characters_key = key

    def runSearch(self) -> None:
        self._search_after_id = None
        conn = self._get_conn()
        if conn is None:
            return
        exclude_bots = self._get_config().exclude_bots
        self._refreshCharacters(conn, exclude_bots=exclude_bots)
        query = self.query_var.get()
        if participant_repo.countEncounters(conn) == 0:
            self.result_var.set(NO_DATA_MESSAGE)
            self._showSummaries([])
            return
        character_nums = resolveCharacterFilter(self._characters, self.character_var.get())
        has_nickname = bool(normalizeNickname(query))
        if character_nums is None and not has_nickname:
            self.result_var.set(EMPTY_QUERY_MESSAGE)
            self._showSummaries([])
            return
        if character_nums == ():
            self.result_var.set(NO_CHARACTER_MESSAGE)
            self._showSummaries([])
            return
        # 続きがあるかを知るため、1人多く取得する
        found = searchPlayers(
            conn,
            query,
            exclude_bots=exclude_bots,
            limit=SEARCH_LIMIT + 1,
            character_nums=character_nums,
            sort=self._summarySort(),
        )
        summaries = found[:SEARCH_LIMIT]
        bot_note = "bot を除く" if exclude_bots else "bot を含む"
        if not summaries:
            self.result_var.set(f"見つかりませんでした({bot_note})")
        elif len(found) > SEARCH_LIMIT:
            self.result_var.set(
                f"上位 {SEARCH_LIMIT} 人を表示しています({bot_note})。文字を足すと絞り込めます"
            )
        else:
            notes = [bot_note, "完全一致の名前が先頭" if has_nickname else "最後に会った順"]
            if character_nums is not None:
                # 左の回数は、そのキャラの試合だけ。右には、その人とのすべての試合を出す
                notes.append("回数はそのキャラの試合")
            self.result_var.set(f"{len(summaries)} 人({'。'.join(notes)})")
        self._showSummaries(summaries)

    def _summaryWidth(self) -> int:
        """左の表の列の幅の合計。"""
        tree = self.summary_tree
        return sum(int(tree.column(name, "width")) for name, *_ in SUMMARY_COLUMNS)

    def _summarySort(self) -> tuple[str, bool]:
        column = self.summary_sorter.column
        if column is None:
            return DEFAULT_SORT
        return (column, self.summary_sorter.descending)

    def _showSummaries(self, summaries: list[PlayerSummary]) -> None:
        """見つかった人の表を入れ替える。選んでいた人がまだいれば、選んだままにする。"""
        self._summaries = summaries
        tree = self.summary_tree
        tree.delete(*tree.get_children())
        for index, summary in enumerate(summaries):
            tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    summary.nickname,
                    summary.ally_count,
                    summary.enemy_count,
                    formatDtm(summary.last_met),
                ),
            )
        nicknames = [summary.nickname for summary in summaries]
        if self._selected_nickname in nicknames:
            target = self._selected_nickname
        elif len(nicknames) == 1:
            # 1人だけ見つかったときは、その人を選ぶ(CLI と同じ)
            target = nicknames[0]
        else:
            self._clearDetails()
            return
        iid = str(nicknames.index(target))
        tree.selection_set(iid)
        tree.see(iid)
        self._showDetails(target)

    def onSummarySelect(self, _event: object = None) -> None:
        selection = self.summary_tree.selection()
        if not selection:
            return
        try:
            nickname = self._summaries[int(selection[0])].nickname
        except ValueError, IndexError:
            return
        if nickname != self._selected_nickname:
            self._showDetails(nickname)

    def _showDetails(self, nickname: str) -> None:
        conn = self._get_conn()
        if conn is None:
            return
        self._selected_nickname = nickname
        details = participant_repo.listEncounters(
            conn, nickname, exclude_bots=self._get_config().exclude_bots
        )
        tree = self.detail_tree
        tree.delete(*tree.get_children())
        for detail in details:
            # 同じ人と同じ試合は1件だけなので、game_id を行の名前にする(試合を開くときに使う)
            tree.insert(
                "",
                "end",
                iid=str(detail.game_id),
                values=(
                    formatDtm(detail.start_dtm),
                    formatMode(detail.matching_mode),
                    formatRelation(detail.relation),
                    formatCharacter(detail.character_name, detail.character_num),
                    formatRank(detail.game_rank),
                    formatRank(detail.my_game_rank),
                    formatParty(detail.pre_made),
                ),
            )
        self.detail_title_var.set(f"{nickname} と同じだった試合({len(details)} 件、新しい順)")

    def onDetailActivate(self, event: tk.Event | None = None) -> str | None:
        """右の試合をダブルクリックしたか、Enter を押したときに、その試合を開く。

        見出しや空いたところをダブルクリックしたときは、何もしない(前に選んだ行を開かないように)。
        """
        tree = self.detail_tree
        if event is not None and event.type == tk.EventType.ButtonPress:
            if tree.identify_region(event.x, event.y) not in ("cell", "tree"):
                return None
        selection = tree.selection()
        if not selection or self._on_open_game is None:
            return None
        try:
            game_id = int(selection[0])
        except ValueError:
            return None
        self._on_open_game(game_id)
        return "break"

    def _clearDetails(self) -> None:
        self._selected_nickname = None
        self.detail_tree.delete(*self.detail_tree.get_children())
        self.detail_title_var.set(NO_SELECTION_MESSAGE)
