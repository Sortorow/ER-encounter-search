"""試合の履歴のタブ。docs/PLAN_STATS.md 3.1節と4.5節。

「表示」で、自分の試合の見せ方を切り替える。絞り込みと選んだ試合は、どちらの表示でも共通。
- 試合: 左に自分の試合の一覧、右に選んだ試合を出す。右は「参加者」と「自分の成績」のタブに分ける。
  - 参加者: その試合の参加者全員(自分を含む。順位の順)。
  - 自分の成績: 数字の表とビルド(PLAN_STATS.md 4.5節)。参加者を取得していない試合でも出す
    (成績は試合一覧から取っているため)。
  - 右のタブは、試合を選び直しても、選んでいたものを保つ。プレイヤー検索のタブから試合を開いた
    ときは、「参加者」に切り替える(参加者を見るための移動なので)。
- ビルド(build_panel.py): 試合ごとのビルドを、横いっぱいの表で見比べる。右側は隠し、選んだ試合の
  ビルドを表の下に出す。行をダブルクリックすると、「試合」の表示の「自分の成績」で開く。
- 絞り込みは、キャラ、モード、期間、順位。既定は、すべてのキャラ、Normal と Rank、直近90日、
  すべての順位。キャラの選択肢は、モードと期間で絞り込んだ試合で使ったキャラ(試合の多い順)。
- 一覧は、見出しをクリックすると並べ替える。既定は日時の新しい順。
- プレイヤー検索のタブから、試合を指定して開ける(showGame)。その試合が絞り込みで隠れていれば、
  絞り込みを「すべて」に戻す。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any

from er_encounter_search.config import AppConfig
from er_encounter_search.core.build_list import listBuilds
from er_encounter_search.core.match_history import (
    RELATION_SELF,
    STATUS_COMPLETE,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_NOT_TARGET,
    STATUS_PENDING,
    CharacterCount,
    GameListItem,
    Participant,
    describeMissingParticipants,
    findMyGame,
    listMyCharacters,
    listMyGames,
    listParticipants,
    participantStatus,
)
from er_encounter_search.core.own_stats_view import (
    EQUIPMENT_SLOTS,
    NO_STATS_MESSAGE,
    OwnStatsView,
    StatBlock,
    describeOwnStats,
    loadNameBook,
    numberColumnLabels,
)
from er_encounter_search.display import (
    formatCharacter,
    formatDtm,
    formatMode,
    formatParty,
    formatRank,
)
from er_encounter_search.gui.build_panel import BuildPanel
from er_encounter_search.gui.widgets import (
    ALL_FILTER,
    DEFAULT_PERIOD_FILTER,
    PERIOD_FILTERS,
    TAG_LABEL,
    HeadingSorter,
    TextLine,
    makeChoiceCombo,
    makeReadOnlyText,
    makeTree,
    setTextLines,
    sinceForPeriod,
)
from er_encounter_search.store import repo

TAB_TITLE = "試合の履歴"

# 表示: (表示の名前, 値)
VIEW_GAMES = "games"
VIEW_BUILDS = "builds"
VIEW_FILTERS = (("試合", VIEW_GAMES), ("ビルド", VIEW_BUILDS))
DEFAULT_VIEW_FILTER = "試合"
# キャラの選択肢の幅を決める見本(選択肢は DB で変わるので、幅は見本で決めておく)
CHARACTER_SAMPLE = "アアアアアアアア(999試合)"
# 順位の絞り込み: (表示, この順位以内の試合だけ。None なら全部)
RANK_FILTERS: tuple[tuple[str, int | None], ...] = (
    (ALL_FILTER, None),
    ("1位だけ", 1),
    ("3位以内だけ", 3),
)
# モードの絞り込み: (表示, モードの番号の組。None なら全部)。期間は widgets.PERIOD_FILTERS
MODE_FILTERS: tuple[tuple[str, tuple[int, ...] | None], ...] = (
    ("Normal と Rank", (2, 3)),
    ("Normal", (2,)),
    ("Rank", (3,)),
    ("Cobalt", (6,)),
    (ALL_FILTER, None),
)
DEFAULT_MODE_FILTER = "Normal と Rank"

GAME_COLUMNS = (
    ("dtm", "日時", "2026-12-14 21:03", "w"),
    ("mode", "モード", "Normal", "w"),
    ("character", "キャラ", "アアアアアア", "w"),
    ("rank", "順位", "#10", "w"),
    ("status", "参加者", "取得済み", "w"),
)
PARTICIPANT_COLUMNS = (
    ("rank", "順位", "#10", "w"),
    ("relation", "関係", "自分", "w"),
    ("nickname", "ニックネーム", "ＷＷＷＷＷＷＷＷＷＷＷＷ", "w"),
    ("character", "キャラ", "アアアアアア", "w"),
    ("party", "パーティ", "3人組", "w"),
    ("bot", "bot", "bot", "w"),
)

STATUS_LABELS = {
    STATUS_COMPLETE: "取得済み",
    STATUS_NONE: "未取得",
    STATUS_NOT_TARGET: "対象外",
    STATUS_PENDING: "保留",
    STATUS_FAILED: "失敗",
}
RELATION_LABELS = {RELATION_SELF: "自分", "ally": "味方", "enemy": "敵"}
BOT_MARK = "bot"

PARTICIPANTS_PAGE_TITLE = "参加者"
OWN_STATS_PAGE_TITLE = "自分の成績"
# 自分の成績のタブの行数。数字の表(Rank の試合で12行)、空き1行、ビルド(見出しと9行)に、
# 長い特性が折り返す1行を足す。参加者のタブより低いので、ウィンドウは高くならない
OWN_STATS_LINES = 24
# 数字の表の、呼び名と値のあいだ、列と列のあいだ(ピクセル)
LABEL_GAP = 20
COLUMN_GAP = 32
# 値の幅を決める見本。これより長い値は、右にはみ出す
VALUE_SAMPLE = "999,999"
BUILD_TITLE = "ビルド"
BUILD_LABELS = ("武器", "戦術スキル", "装備", "特性", "スキル")
# Text のタグ。行のタグ(TAG_NUMBERS など)で、タブの位置と折り返した行の始まりを決める
TAG_HEADING = "heading"
TAG_NUMBERS = "numbers"
TAG_BUILD = "build"
TAG_EQUIPMENT = "equipment"
# 自分の成績のタブの1行
type OwnStatsLine = TextLine
# 数字の表の1つのセル: (呼び名か見出し, 値)。どちらも (文字, 文字のタグ)
type NumberCell = tuple[tuple[str, tuple[str, ...]], tuple[str, tuple[str, ...]]]
EMPTY_CELL: NumberCell = (("", ()), ("", ()))

GAMES_TITLE = "自分の試合"
NO_GAMES_MESSAGE = "自分の試合のデータがありません。「同期」を押してください"
NO_MATCHING_GAMES_MESSAGE = "この条件の試合はありません。絞り込みを変えてください"
# ビルドの表示の、表の上の説明
BUILDS_TITLE = "自分の試合のビルド"
WITHOUT_STATS_NOTE = "成績がない {count} 件は出しません(API が返す直近90日より前の試合など)"
NO_STATS_GAMES_MESSAGE = (
    "この条件で、自分の成績がある試合はありません。絞り込みを変えてください"
    "(API が返す直近90日より前の試合には、成績がありません)"
)
NO_SELECTION_MESSAGE = "左の一覧で試合を選ぶと、参加者と自分の成績を表示します"
HISTORY_LEGEND_LINES = [
    "凡例",
    "  関係: 自分から見て、同じチームなら味方、別のチームなら敵",
    "  パーティ: その人がマッチングに入ったときのパーティの人数(分からないときは「-」)",
    "  bot: bot の行。「設定」の「検索結果から bot を除く」に関係なく、すべて出します",
]


class HistoryTab:
    """試合の履歴のタブ。Notebook に置く枠(frame)と、その中の部品を持つ。

    DB の接続と設定は、画面(app.py)が持っているものを関数で受け取る。
    now は「直近N日」の基準の時刻(テストで差し替える)。
    """

    def __init__(
        self,
        parent: ttk.Notebook,
        *,
        get_conn: Callable[[], sqlite3.Connection | None],
        get_config: Callable[[], AppConfig],
        now: Callable[[], datetime],
    ):
        self._get_conn = get_conn
        self._get_config = get_config
        self._now = now
        self._game_list: list[GameListItem] = []
        self._games: dict[int, GameListItem] = {}
        # 選んだ試合(どちらの表示でも共通)
        self._selected_game_id: int | None = None
        self._characters: list[CharacterCount] = []
        # キャラの絞り込み(None なら、すべてのキャラ)。選択肢に残っていれば、選んだまま
        self._character_num: int | None = None
        self.frame = ttk.Frame(parent, padding=(8, 8, 8, 4))
        self._buildWidgets()

    def _buildWidgets(self) -> None:
        frame = self.frame
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        # 上: 表示、絞り込み、試合の数
        filter_row = ttk.Frame(frame)
        filter_row.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        filter_row.columnconfigure(10, weight=1)
        ttk.Label(filter_row, text="表示:").grid(row=0, column=0, padx=(0, 4))
        self.view_var = tk.StringVar(value=DEFAULT_VIEW_FILTER)
        self.view_combo = makeChoiceCombo(
            filter_row,
            self.view_var,
            (label for label, _view in VIEW_FILTERS),
            column=1,
            on_select=self.onViewSelect,
        )
        ttk.Label(filter_row, text="キャラ:").grid(row=0, column=2, padx=(12, 4))
        self.character_var = tk.StringVar(value=ALL_FILTER)
        self.character_combo = makeChoiceCombo(
            filter_row,
            self.character_var,
            (CHARACTER_SAMPLE,),
            column=3,
            on_select=self.onCharacterSelect,
        )
        self.character_combo.configure(values=(ALL_FILTER,))
        ttk.Label(filter_row, text="モード:").grid(row=0, column=4, padx=(12, 4))
        self.mode_var = tk.StringVar(value=DEFAULT_MODE_FILTER)
        self.mode_combo = makeChoiceCombo(
            filter_row,
            self.mode_var,
            (label for label, _modes in MODE_FILTERS),
            column=5,
            on_select=self.refresh,
        )
        ttk.Label(filter_row, text="期間:").grid(row=0, column=6, padx=(12, 4))
        self.period_var = tk.StringVar(value=DEFAULT_PERIOD_FILTER)
        self.period_combo = makeChoiceCombo(
            filter_row,
            self.period_var,
            (label for label, _days in PERIOD_FILTERS),
            column=7,
            on_select=self.refresh,
        )
        ttk.Label(filter_row, text="順位:").grid(row=0, column=8, padx=(12, 4))
        self.rank_var = tk.StringVar(value=ALL_FILTER)
        self.rank_combo = makeChoiceCombo(
            filter_row,
            self.rank_var,
            (label for label, _rank in RANK_FILTERS),
            column=9,
            on_select=self.refresh,
        )
        self.count_var = tk.StringVar()
        ttk.Label(filter_row, textvariable=self.count_var).grid(row=0, column=10, sticky="e")

        # 下(試合の表示): 左に試合、右に参加者と自分の成績
        paned = ttk.Panedwindow(frame, orient="horizontal")
        paned.grid(row=1, column=0, sticky="nsew")
        self.games_view = paned
        left = ttk.Frame(paned, padding=(0, 0, 6, 0))
        right = ttk.Frame(paned, padding=(6, 0, 0, 0))
        paned.add(left, weight=2)
        paned.add(right, weight=3)

        self.games_title_var = tk.StringVar()
        ttk.Label(left, textvariable=self.games_title_var).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )
        self.game_tree = makeTree(left, GAME_COLUMNS, row=1, stretch={"character"})
        self.game_tree.bind("<<TreeviewSelect>>", self.onGameSelect)
        self.game_sorter = HeadingSorter(
            self.game_tree,
            GAME_COLUMNS,
            on_change=self._renderGames,
            first_descending=("dtm",),
        )
        self.game_sorter.setOrder("dtm", descending=True)

        # 右: 上に選んだ試合(日時とモード)、その下に「参加者」と「自分の成績」のタブ
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        self.game_title_var = tk.StringVar(value=NO_SELECTION_MESSAGE)
        ttk.Label(right, textvariable=self.game_title_var).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        self.detail_notebook = ttk.Notebook(right)
        self.detail_notebook.grid(row=1, column=0, sticky="nsew")
        self.participants_page = ttk.Frame(self.detail_notebook, padding=(6, 6, 6, 4))
        self.own_stats_page = ttk.Frame(self.detail_notebook, padding=(8, 6, 8, 4))
        self.detail_notebook.add(self.participants_page, text=PARTICIPANTS_PAGE_TITLE)
        self.detail_notebook.add(self.own_stats_page, text=OWN_STATS_PAGE_TITLE)
        self._buildParticipants(self.participants_page)
        self.own_stats_text = self._buildOwnStats(self.own_stats_page)

        # 下(ビルドの表示): 試合の表示と同じ場所に置き、表示を切り替えたときに入れ替える
        self.build_panel = BuildPanel(
            frame, on_select=self._onBuildSelect, on_open=self._onBuildOpen
        )
        self.build_panel.frame.grid(row=1, column=0, sticky="nsew")
        self.build_panel.frame.grid_remove()

    def _buildParticipants(self, page: ttk.Frame) -> None:
        """参加者のタブ。上は人数か、参加者を出せない理由(長いので折り返す)。下に凡例。"""
        self.participants_info_var = tk.StringVar()
        info_label = ttk.Label(page, textvariable=self.participants_info_var, justify="left")
        info_label.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        page.bind(
            "<Configure>", lambda event: info_label.configure(wraplength=max(event.width - 8, 100))
        )
        self.participant_tree = makeTree(
            page, PARTICIPANT_COLUMNS, row=1, stretch={"nickname", "character"}
        )
        ttk.Label(page, text="\n".join(HISTORY_LEGEND_LINES), justify="left").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )

    def _buildOwnStats(self, page: ttk.Frame) -> tk.Text:
        """自分の成績のタブ。文字を選んで写せるように、読み取り専用の Text にする。

        数字の表は、タブの位置で列をそろえる(呼び名は左寄せ、値は右寄せ)。
        """
        page.columnconfigure(0, weight=1)
        page.rowconfigure(0, weight=1)
        body_font = tkfont.nametofont("TkDefaultFont")
        # 見出しの太字。Font は参照がなくなると消えるので、持っておく
        self._heading_font = tkfont.Font(font=body_font)
        self._heading_font.configure(weight="bold")
        text = makeReadOnlyText(page, height=OWN_STATS_LINES)
        text.grid(row=0, column=0, sticky="nsew")
        text.tag_configure(TAG_HEADING, font=self._heading_font)
        text.tag_configure(TAG_NUMBERS, tabs=_numberTabs(body_font))
        # ビルドは「見出し、内容」、装備は「見出し、位置、名前」。
        # 折り返した行は、内容の位置から始める
        build_width = max(body_font.measure(label) for label in BUILD_LABELS) + LABEL_GAP
        slot_width = max(body_font.measure(label) for _slot, label in EQUIPMENT_SLOTS) + LABEL_GAP
        text.tag_configure(TAG_BUILD, tabs=(build_width,), lmargin2=build_width)
        text.tag_configure(
            TAG_EQUIPMENT,
            tabs=(build_width, build_width + slot_width),
            lmargin2=build_width + slot_width,
        )
        return text

    def ownStatsText(self) -> str:
        """自分の成績のタブの文字(テストと確認用)。"""
        return self.own_stats_text.get("1.0", "end-1c")

    def _setOwnStats(self, lines: list[OwnStatsLine]) -> None:
        setTextLines(self.own_stats_text, lines)

    # ---- 画面(app.py)から呼ぶもの ----

    def refresh(self) -> None:
        """キャラの選択肢と、いまの表示の一覧を、DB の今の内容と絞り込みで作り直す。

        選んでいた試合は、一覧に残っていれば選んだままにする。選んでいたキャラが選択肢から
        なくなったら、キャラの絞り込みを「すべて」に戻す。
        """
        conn = self._get_conn()
        if conn is None:
            return
        self._refreshCharacters(conn)
        if self.selectedView() == VIEW_BUILDS:
            self._refreshBuilds(conn)
        else:
            self._refreshGames(conn)

    def showGame(self, game_id: int, *, own_stats: bool = False) -> bool:
        """その試合を「試合」の表示で選んで出す。絞り込みで隠れていれば、絞り込みを「すべて」に戻す。

        右のタブは、own_stats なら「自分の成績」(ビルドの表示から開くとき)、そうでなければ
        「参加者」(プレイヤー検索のタブから開くとき)にする。
        試合が DB になければ(削除した後など)、何もせずに False を返す。
        """
        conn = self._get_conn()
        if conn is None or findMyGame(conn, game_id) is None:
            return False
        self.view_var.set(DEFAULT_VIEW_FILTER)
        self._applyView()
        self.detail_notebook.select(self.own_stats_page if own_stats else self.participants_page)
        self._selected_game_id = game_id
        self.refresh()
        if game_id not in self._games:
            self._character_num = None
            self.mode_var.set(ALL_FILTER)
            self.period_var.set(ALL_FILTER)
            self.rank_var.set(ALL_FILTER)
            # 1回目の読み直しで、隠れていた試合の選択が外れているので、選び直す
            self._selected_game_id = game_id
            self.refresh()
        return game_id in self._games

    def setEnabled(self, enabled: bool) -> None:
        """DB を開けない間は、操作できないようにする。"""
        for combo in (
            self.view_combo,
            self.character_combo,
            self.mode_combo,
            self.period_combo,
            self.rank_combo,
        ):
            combo.configure(state="readonly" if enabled else "disabled")

    # ---- 表示と絞り込み ----

    def selectedView(self) -> str:
        return dict(VIEW_FILTERS)[self.view_var.get()]

    def onViewSelect(self) -> None:
        self._applyView()
        self.refresh()

    def _applyView(self) -> None:
        """表示に合わせて、試合の表示(左右に分けた一覧)とビルドの表示を入れ替える。"""
        if self.selectedView() == VIEW_BUILDS:
            self.games_view.grid_remove()
            self.build_panel.frame.grid()
        else:
            self.build_panel.frame.grid_remove()
            self.games_view.grid()

    def _selectedModes(self) -> tuple[int, ...] | None:
        return dict(MODE_FILTERS).get(self.mode_var.get())

    def _selectedSince(self) -> str | None:
        return sinceForPeriod(self.period_var.get(), self._now())

    def _selectedMaxRank(self) -> int | None:
        return dict(RANK_FILTERS).get(self.rank_var.get())

    def _refreshCharacters(self, conn: sqlite3.Connection) -> None:
        """キャラの選択肢を、モードと期間で絞り込んだ試合のキャラ(試合の多い順)にする。"""
        characters = listMyCharacters(
            conn, modes=self._selectedModes(), since=self._selectedSince()
        )
        self._characters = characters
        labels = [characterLabel(character) for character in characters]
        self.character_combo.configure(values=[ALL_FILTER, *labels])
        numbers = [character.character_num for character in characters]
        if self._character_num not in numbers:
            self._character_num = None
        if self._character_num is None:
            self.character_var.set(ALL_FILTER)
        else:
            self.character_var.set(labels[numbers.index(self._character_num)])

    def selectCharacter(self, character_num: int | None) -> None:
        """キャラの絞り込みを選ぶ(None なら「すべて」。選択肢にないキャラは選ばない)。"""
        numbers = [character.character_num for character in self._characters]
        if character_num is None:
            self.character_combo.current(0)
        elif character_num in numbers:
            self.character_combo.current(numbers.index(character_num) + 1)
        else:
            return
        self.onCharacterSelect()

    def onCharacterSelect(self) -> None:
        index = self.character_combo.current()
        if index <= 0 or index > len(self._characters):
            self._character_num = None
        else:
            self._character_num = self._characters[index - 1].character_num
        self.refresh()

    # ---- 試合の一覧(試合の表示) ----

    def _refreshGames(self, conn: sqlite3.Connection) -> None:
        games = listMyGames(
            conn,
            modes=self._selectedModes(),
            since=self._selectedSince(),
            character_num=self._character_num,
            max_rank=self._selectedMaxRank(),
        )
        self._showGames(games)
        if self._selected_game_id in self._games:
            self._selectGame(self._selected_game_id)
        else:
            self._clearParticipants()

    def _showGames(self, games: list[GameListItem]) -> None:
        self._game_list = games
        self._games = {game.game_id: game for game in games}
        self._renderGames()
        self.count_var.set(f"{len(games)} 試合")
        if games:
            self.games_title_var.set(GAMES_TITLE)
        elif self._isDbEmpty():
            self.games_title_var.set(NO_GAMES_MESSAGE)
        else:
            self.games_title_var.set(NO_MATCHING_GAMES_MESSAGE)

    def _renderGames(self) -> None:
        """一覧を、並べ方に合わせて表に出す。選んでいた試合は、選んだままにする。"""
        target_modes = self._get_config().target_modes
        tree = self.game_tree
        tree.delete(*tree.get_children())

        def sortValue(game: GameListItem, column: str) -> Any:
            if column == "status":
                return STATUS_LABELS[participantStatus(game, target_modes)]
            return _gameSortValue(game, column)

        for game in self.game_sorter.sort(self._game_list, sortValue):
            tree.insert(
                "",
                "end",
                iid=str(game.game_id),
                values=(
                    formatDtm(game.start_dtm),
                    formatMode(game.matching_mode),
                    formatCharacter(game.my_character_name, game.my_character_num),
                    formatRank(game.my_game_rank),
                    STATUS_LABELS[participantStatus(game, target_modes)],
                ),
            )
        if self._selected_game_id in self._games:
            iid = str(self._selected_game_id)
            tree.selection_set(iid)
            tree.see(iid)

    def _isDbEmpty(self) -> bool:
        conn = self._get_conn()
        return conn is not None and repo.countMyGames(conn) == 0

    def onGameSelect(self, _event: object = None) -> None:
        selection = self.game_tree.selection()
        if not selection:
            return
        try:
            game_id = int(selection[0])
        except ValueError:
            return
        # 一覧を作り直して選び直したとき(refresh)は、もう表示しているので何もしない
        if game_id != self._selected_game_id:
            self._showParticipants(game_id)

    def _selectGame(self, game_id: int) -> None:
        iid = str(game_id)
        tree = self.game_tree
        tree.selection_set(iid)
        tree.see(iid)
        self._showParticipants(game_id)

    # ---- ビルドの表示 ----

    def _refreshBuilds(self, conn: sqlite3.Connection) -> None:
        build_list = listBuilds(
            conn,
            modes=self._selectedModes(),
            since=self._selectedSince(),
            character_num=self._character_num,
            max_rank=self._selectedMaxRank(),
            names=loadNameBook(conn),
        )
        if build_list.games:
            title = BUILDS_TITLE
            if build_list.without_stats:
                title += "。" + WITHOUT_STATS_NOTE.format(count=build_list.without_stats)
        elif build_list.without_stats:
            title = NO_STATS_GAMES_MESSAGE
        elif self._isDbEmpty():
            title = NO_GAMES_MESSAGE
        else:
            title = NO_MATCHING_GAMES_MESSAGE
        self.count_var.set(f"{len(build_list.games)} 試合")
        # 選んだ試合が表になくても(成績がない試合など)、選んだことは外さない。「試合」の表示に
        # 戻したときに、選んだままにするため(外すのは、試合の一覧から消えたときだけ)
        self.build_panel.show(
            build_list,
            title=title,
            show_character=self._character_num is None,
            selected_game_id=self._selected_game_id,
        )

    def _onBuildSelect(self, game_id: int) -> None:
        self._selected_game_id = game_id

    def _onBuildOpen(self, game_id: int) -> None:
        """ビルドの表示で行をダブルクリックしたとき。「試合」の表示の「自分の成績」で開く。"""
        self.showGame(game_id, own_stats=True)

    # ---- 参加者 ----

    def _showParticipants(self, game_id: int) -> None:
        conn = self._get_conn()
        game = self._games.get(game_id)
        if conn is None or game is None:
            return
        self._selected_game_id = game_id
        tree = self.participant_tree
        tree.delete(*tree.get_children())
        self.game_title_var.set(
            f"{formatDtm(game.start_dtm)} {formatMode(game.matching_mode)} の試合"
        )
        view = describeOwnStats(
            repo.loadMyGameStats(conn, game_id),
            matching_mode=game.matching_mode,
            names=loadNameBook(conn),
        )
        self._setOwnStats(_ownStatsLines(view))
        reason = describeMissingParticipants(game, self._get_config().target_modes)
        if reason is not None:
            self.participants_info_var.set(reason)
            return
        participants = listParticipants(conn, game_id)
        for index, participant in enumerate(participants):
            tree.insert("", "end", iid=str(index), values=_participantValues(participant))
        bots = sum(participant.is_bot for participant in participants)
        self.participants_info_var.set(
            f"{len(participants)} 人(うち bot {bots} 人)。順位の順に並べています"
        )

    def _clearParticipants(self) -> None:
        self._selected_game_id = None
        self.participant_tree.delete(*self.participant_tree.get_children())
        self.game_title_var.set(NO_SELECTION_MESSAGE)
        self.participants_info_var.set("")
        self._setOwnStats([])


def characterLabel(character: CharacterCount) -> str:
    return f"{formatCharacter(character.name, character.character_num)}({character.games}試合)"


def _gameSortValue(game: GameListItem, column: str) -> Any:
    """試合の一覧の並べ替えで比べる値(参加者の状態は、設定が要るので _renderGames で決める)。"""
    if column == "dtm":
        return datetime.fromisoformat(game.start_dtm)
    if column == "mode":
        return formatMode(game.matching_mode)
    if column == "character":
        return formatCharacter(game.my_character_name, game.my_character_num)
    return game.my_game_rank


def _participantValues(participant: Participant) -> tuple[str, ...]:
    return (
        formatRank(participant.game_rank),
        RELATION_LABELS[participant.relation],
        participant.nickname,
        formatCharacter(participant.character_name, participant.character_num),
        formatParty(participant.pre_made),
        BOT_MARK if participant.is_bot else "",
    )


# ---- 自分の成績のタブの行 ----


def _numberTabs(body_font: tkfont.Font) -> tuple[int | str, ...]:
    """数字の表のタブの位置。列ごとに、呼び名の始まり(左寄せ)と、値の終わり(右寄せ)。"""
    value_width = body_font.measure(VALUE_SAMPLE)
    tabs: list[int | str] = []
    position = 0
    for index, labels in enumerate(numberColumnLabels()):
        if index:
            tabs += [position, "left"]
        position += max(body_font.measure(label) for label in labels) + LABEL_GAP + value_width
        tabs += [position, "right"]
        position += COLUMN_GAP
    return tuple(tabs)


def _columnCells(blocks: tuple[StatBlock, ...]) -> list[NumberCell]:
    """1列分のセルを上から並べる。まとまりのあいだは1行空ける。"""
    cells: list[NumberCell] = []
    for index, block in enumerate(blocks):
        if index:
            cells.append(EMPTY_CELL)
        cells.append(((block.title, (TAG_HEADING,)), ("", ())))
        cells += [((label, (TAG_LABEL,)), (value, ())) for label, value in block.rows]
    return cells


def _numberLines(columns: tuple[tuple[StatBlock, ...], ...]) -> list[OwnStatsLine]:
    """数字の表。列ごとにまとまりを上から積み、横に並べる。

    1行は、列ごとに「呼び名(か見出し)、値」をタブでつないだもの。行の終わりの空いたところは削る。
    """
    cell_columns = [_columnCells(blocks) for blocks in columns]
    lines: list[OwnStatsLine] = []
    for row in range(max(len(cells) for cells in cell_columns)):
        parts: list[tuple[str, tuple[str, ...]]] = []
        for cells in cell_columns:
            parts += cells[row] if row < len(cells) else EMPTY_CELL
        while parts and not parts[-1][0]:
            parts.pop()
        segments: list[tuple[str, tuple[str, ...]]] = []
        for index, part in enumerate(parts):
            if index:
                segments.append(("\t", ()))
            segments.append(part)
        lines.append((TAG_NUMBERS, segments))
    return lines


def _buildLine(label: str, body: str) -> OwnStatsLine:
    return (TAG_BUILD, [(label, (TAG_LABEL,)), ("\t", ()), (body, ())])


def _ownStatsLines(view: OwnStatsView | None) -> list[OwnStatsLine]:
    """自分の成績のタブに出す行。成績がなければ、そう書いた1行。"""
    if view is None:
        return [("", [(NO_STATS_MESSAGE, ())])]
    build = view.build
    lines = _numberLines(view.columns)
    lines.append(("", []))
    lines.append((TAG_BUILD, [(BUILD_TITLE, (TAG_HEADING,))]))
    lines.append(_buildLine("武器", build.weapon))
    lines.append(_buildLine("戦術スキル", build.tactical))
    for index, (slot, name) in enumerate(build.equipment):
        lines.append(
            (
                TAG_EQUIPMENT,
                [
                    ("装備" if index == 0 else "", (TAG_LABEL,)),
                    ("\t", ()),
                    (slot, (TAG_LABEL,)),
                    ("\t", ()),
                    (name, ()),
                ],
            )
        )
    lines.append(_buildLine("特性", build.traits))
    lines.append(_buildLine("スキル", build.skills))
    return lines
