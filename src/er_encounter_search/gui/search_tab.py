"""プレイヤー検索のタブ。docs/PLAN.md 4.4節、docs/PLAN_STATS.md 2章。

- 入力欄に文字を打つたびに、200ms 待ってから検索する(API は呼ばない)。
- 入力欄は、ニックネームとキャラの2つ。キャラの欄は、文字を入れると候補を出す(PLAN.md 4.4節)。
  絞り込みの決め方は core/character_match.py。キャラだけでも検索できる。
- 左に見つかった人、右にその人と同じだった試合を出す。
- 左の表は、見出しをクリックすると並べ替える。並べ替えは検索のクエリの中で行う(上限の200人で
  切る前に並べるため)。完全一致の名前は、並べ替えても先頭に残す(PLAN.md 4.3節)。
- アカウントが2つ以上あれば、すべてのアカウントの試合から探し、右の表に「アカウント」の列を出す。
  「表示中のアカウントだけ」を付けると、上の段で選んだアカウントの試合だけから探す。
- 右の試合をダブルクリックするか Enter を押すと、「試合の履歴」のタブでその試合を開く
  (docs/PLAN_STATS.md 3.1節)。別のアカウントの試合なら、表示中のアカウントもそちらに切り替わる。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from tkinter import font as tkfont
from tkinter import ttk

from er_encounter_search.config import AppConfig
from er_encounter_search.core.character_match import (
    CharacterChoice,
    resolveCharacterFilter,
    suggestCharacters,
)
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
from er_encounter_search.normalize import normalizeNickname
from er_encounter_search.store import name_repo, participant_repo
from er_encounter_search.store.db import readDataVersion
from er_encounter_search.store.participant_repo import (
    SORT_ALLY,
    SORT_ENEMY,
    SORT_LAST_MET,
    SORT_NICKNAME,
    EncounterDetail,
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
    # アカウントが2つ以上あるときだけ、いちばん左に出す
    ("account", "アカウント", "MyPlayer00", "w"),
)
DETAIL_ORDER = tuple(name for name, *_ in DETAIL_COLUMNS if name != "account")
# アカウントの列を出したときの、ニックネームの列の幅の下限(「0」の文字の数)
MIN_NICKNAME_WIDTH = 12

NO_DATA_MESSAGE = "参加者のデータがありません。「同期」を押してください"
EMPTY_QUERY_MESSAGE = (
    "「ニックネーム」か「キャラ」の一部を入れてください(全角と半角などは区別しません)"
)
# アカウントが2つ以上あるときの短い文。「アカウント」の列の分だけ左の表が狭いので、長いと切れる
SHORT_EMPTY_QUERY_MESSAGE = "「ニックネーム」か「キャラ」の一部を入れてください"
NO_CHARACTER_MESSAGE = "「キャラ」の欄に合うキャラがいません"
NO_SELECTION_MESSAGE = "左の一覧で人を選ぶと、その人と同じだった試合を表示します"
OPEN_GAME_HINT = (
    "右の試合をダブルクリック(または Enter)すると、「試合の履歴」で参加者全員を表示します"
)
# 「表示中のアカウントだけ」を出したときの、短い案内(1行に収めるため)
SHORT_OPEN_GAME_HINT = "試合をダブルクリック(または Enter)で、「試合の履歴」を開きます"
ONLY_CURRENT_LABEL = "表示中のアカウントだけ"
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
        get_account_id: Callable[[], int],
        get_config: Callable[[], AppConfig],
        on_open_game: Callable[[int, int], None] | None = None,
    ):
        self._get_conn = get_conn
        self._get_account_id = get_account_id
        self._get_config = get_config
        # 試合を開く操作で呼ぶ関数(引数は game_id と account_id)。None なら何もしない
        self._on_open_game = on_open_game
        self._search_after_id: str | None = None
        self._summaries: list[PlayerSummary] = []
        self._details: list[EncounterDetail] = []
        # 自分のアカウントの番号と名前
        self._account_names: dict[int, str] = {}
        # 「アカウント」の列を出すために、左の表から移した幅
        self._account_shift = 0
        # キャラの欄の候補(参加者が使っていたキャラ)と、候補を作ったときの DB の版、アカウント、
        # bot の設定
        self._characters: list[CharacterChoice] = []
        self._characters_key: tuple[int, int | None, bool] | None = None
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
        query_row.columnconfigure(5, weight=1)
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
        self.only_current_var = tk.BooleanVar(value=False)
        self.only_current_check = ttk.Checkbutton(
            query_row,
            text=ONLY_CURRENT_LABEL,
            variable=self.only_current_var,
            command=self.runSearch,
        )
        self.only_current_check.grid(row=0, column=4, padx=(12, 0))
        self.only_current_check.grid_remove()
        self.open_hint_var = tk.StringVar(value=OPEN_GAME_HINT)
        ttk.Label(query_row, textvariable=self.open_hint_var).grid(
            row=0, column=5, sticky="e", padx=(12, 0)
        )

        # 下: 左に見つかった人、右にその人と同じだった試合
        paned = ttk.Panedwindow(frame, orient="horizontal")
        paned.grid(row=1, column=0, sticky="nsew")
        self._paned = paned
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
        self.detail_tree.configure(displaycolumns=DETAIL_ORDER)
        self._account_width = int(self.detail_tree.column("account", "width"))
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

    def setAccounts(self, names: dict[int, str]) -> None:
        """自分のアカウントの番号と名前を受け取る。2つ以上なら、絞り込みと「アカウント」の列を出す。"""
        was_multiple, is_multiple = len(self._account_names) > 1, len(names) > 1
        self._account_names = dict(names)
        if was_multiple == is_multiple:
            return
        if is_multiple:
            self.only_current_check.grid()
        else:
            self.only_current_check.grid_remove()
            self.only_current_var.set(False)
        self.open_hint_var.set(SHORT_OPEN_GAME_HINT if is_multiple else OPEN_GAME_HINT)
        self._showAccountColumn(is_multiple)

    def _showAccountColumn(self, shown: bool) -> None:
        """右の表の「アカウント」の列を出し入れする。

        ウィンドウの幅を変えないように、左の表の「ニックネーム」の列を狭くした分だけを、この列の幅に
        する。左右の境目も、その分だけ動かす。
        """
        nickname_width = self.summary_tree.column(SORT_NICKNAME, "width")
        if shown:
            lowest = tkfont.nametofont("TkDefaultFont").measure("0") * MIN_NICKNAME_WIDTH
            self._account_shift = max(0, min(self._account_width, nickname_width - lowest))
            self.detail_tree.column("account", width=self._account_shift)
        change = -self._account_shift if shown else self._account_shift
        sash = self._paned.sashpos(0) if self._paned.winfo_ismapped() else None
        self.summary_tree.column(SORT_NICKNAME, width=nickname_width + change)
        self.detail_tree.configure(
            displaycolumns=("account", *DETAIL_ORDER) if shown else DETAIL_ORDER
        )
        if sash is not None:
            self._paned.sashpos(0, sash + change)

    def _searchAccountId(self) -> int | None:
        """探す対象のアカウント。None なら、すべてのアカウント。"""
        return self._get_account_id() if self.only_current_var.get() else None

    def refreshNamesHint(self) -> None:
        conn = self._get_conn()
        missing = conn is not None and name_repo.countCharacterNames(conn) == 0
        self.names_hint_var.set(NAMES_MISSING_MESSAGE if missing else "")

    def setEnabled(self, enabled: bool) -> None:
        """DB を開けない間は、入力できないようにする。"""
        self.query_entry.configure(state="normal" if enabled else "disabled")
        self.character_input.setEnabled(enabled)
        self.only_current_check.configure(state="normal" if enabled else "disabled")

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
        account_id = self._searchAccountId()
        key = (readDataVersion(conn), account_id, exclude_bots)
        if key != self._characters_key:
            self._characters = listEncounterCharacters(
                conn, account_id=account_id, exclude_bots=exclude_bots
            )
            self._characters_key = key

    def runSearch(self) -> None:
        self._search_after_id = None
        conn = self._get_conn()
        if conn is None:
            return
        exclude_bots = self._get_config().exclude_bots
        self._refreshCharacters(conn, exclude_bots=exclude_bots)
        query = self.query_var.get()
        is_narrow = len(self._account_names) > 1
        if participant_repo.countEncounters(conn) == 0:
            self.result_var.set(NO_DATA_MESSAGE)
            self._showSummaries([])
            return
        character_nums = resolveCharacterFilter(self._characters, self.character_var.get())
        has_nickname = bool(normalizeNickname(query))
        if character_nums is None and not has_nickname:
            self.result_var.set(SHORT_EMPTY_QUERY_MESSAGE if is_narrow else EMPTY_QUERY_MESSAGE)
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
            account_id=self._searchAccountId(),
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
            top = f"上位 {SEARCH_LIMIT} 人{'' if is_narrow else 'を表示しています'}"
            self.result_var.set(f"{top}({bot_note})。文字を足すと絞り込めます")
        else:
            exact_note = "完全一致が先頭" if is_narrow else "完全一致の名前が先頭"
            notes = [bot_note, exact_note if has_nickname else "最後に会った順"]
            if character_nums is not None:
                # 左の回数は、そのキャラの試合だけ。右には、その人とのすべての試合を出す
                notes.append("回数はそのキャラ" if is_narrow else "回数はそのキャラの試合")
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
            conn,
            nickname,
            account_id=self._searchAccountId(),
            exclude_bots=self._get_config().exclude_bots,
        )
        self._details = details
        tree = self.detail_tree
        tree.delete(*tree.get_children())
        for index, detail in enumerate(details):
            tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    formatDtm(detail.start_dtm),
                    formatMode(detail.matching_mode),
                    formatRelation(detail.relation),
                    formatCharacter(detail.character_name, detail.character_num),
                    formatRank(detail.game_rank),
                    formatRank(detail.my_game_rank),
                    formatParty(detail.pre_made),
                    self._account_names.get(detail.account_id, ""),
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
            detail = self._details[int(selection[0])]
        except ValueError, IndexError:
            return None
        self._on_open_game(detail.game_id, detail.account_id)
        return "break"

    def _clearDetails(self) -> None:
        self._selected_nickname = None
        self._details = []
        self.detail_tree.delete(*self.detail_tree.get_children())
        self.detail_title_var.set(NO_SELECTION_MESSAGE)
