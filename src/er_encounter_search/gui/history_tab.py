"""試合の履歴のタブ。docs/PLAN_STATS.md 3.1節。

- 左に自分の試合の一覧(新しい順)、右に選んだ試合を出す。右は「参加者」と「自分の成績」のタブに
  分ける。
  - 参加者: その試合の参加者全員(自分を含む。順位の順)。
  - 自分の成績: 数字の表とビルド(PLAN_STATS.md 4.5節)。参加者を取得していない試合でも出す
    (成績は試合一覧から取っているため)。
  - 右のタブは、試合を選び直しても、選んでいたものを保つ。プレイヤー検索のタブから試合を開いた
    ときは、「参加者」に切り替える(参加者を見るための移動なので)。
- 絞り込みはモードと期間。既定は Normal と Rank、直近90日。
- プレイヤー検索のタブから、試合を指定して開ける(showGame)。その試合が絞り込みで隠れていれば、
  絞り込みを「すべて」に戻す。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from tkinter import font as tkfont
from tkinter import ttk

from er_encounter_search.config import AppConfig
from er_encounter_search.core.match_history import (
    RELATION_SELF,
    STATUS_COMPLETE,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_NOT_TARGET,
    STATUS_PENDING,
    GameListItem,
    Participant,
    describeMissingParticipants,
    findMyGame,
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
from er_encounter_search.gui.widgets import (
    ALL_FILTER,
    DEFAULT_PERIOD_FILTER,
    PERIOD_FILTERS,
    makeChoiceCombo,
    makeTree,
    sinceForPeriod,
)
from er_encounter_search.store import repo

TAB_TITLE = "試合の履歴"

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
LABEL_COLOR = "#555555"
# Text のタグ。行のタグ(TAG_NUMBERS など)で、タブの位置と折り返した行の始まりを決める
TAG_LABEL = "label"
TAG_HEADING = "heading"
TAG_NUMBERS = "numbers"
TAG_BUILD = "build"
TAG_EQUIPMENT = "equipment"
# 自分の成績のタブの1行: (行のタグ, [(文字, 文字のタグ)])
type OwnStatsLine = tuple[str, list[tuple[str, tuple[str, ...]]]]
# 数字の表の1つのセル: (呼び名か見出し, 値)。どちらも (文字, 文字のタグ)
type NumberCell = tuple[tuple[str, tuple[str, ...]], tuple[str, tuple[str, ...]]]
EMPTY_CELL: NumberCell = (("", ()), ("", ()))

GAMES_TITLE = "自分の試合(新しい順)"
NO_GAMES_MESSAGE = "自分の試合のデータがありません。[同期] を押してください"
NO_MATCHING_GAMES_MESSAGE = "この条件の試合はありません。モードか期間を変えてください"
NO_SELECTION_MESSAGE = "左の一覧で試合を選ぶと、参加者と自分の成績を表示します"
HISTORY_LEGEND_LINES = [
    "凡例",
    "  関係: 自分から見て、同じチームなら味方、別のチームなら敵",
    "  パーティ: その人がマッチングに入ったときのパーティの人数(分からないときは「-」)",
    "  bot: bot の行。設定の「bot を除く」に関係なく、すべて出します",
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
        self._games: dict[int, GameListItem] = {}
        self._selected_game_id: int | None = None
        self.frame = ttk.Frame(parent, padding=(8, 8, 8, 4))
        self._buildWidgets()

    def _buildWidgets(self) -> None:
        frame = self.frame
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        # 上: 絞り込みと試合の数
        filter_row = ttk.Frame(frame)
        filter_row.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        filter_row.columnconfigure(4, weight=1)
        ttk.Label(filter_row, text="モード:").grid(row=0, column=0, padx=(0, 4))
        self.mode_var = tk.StringVar(value=DEFAULT_MODE_FILTER)
        self.mode_combo = makeChoiceCombo(
            filter_row,
            self.mode_var,
            (label for label, _modes in MODE_FILTERS),
            column=1,
            on_select=self.refresh,
        )
        ttk.Label(filter_row, text="期間:").grid(row=0, column=2, padx=(12, 4))
        self.period_var = tk.StringVar(value=DEFAULT_PERIOD_FILTER)
        self.period_combo = makeChoiceCombo(
            filter_row,
            self.period_var,
            (label for label, _days in PERIOD_FILTERS),
            column=3,
            on_select=self.refresh,
        )
        self.count_var = tk.StringVar()
        ttk.Label(filter_row, textvariable=self.count_var).grid(row=0, column=4, sticky="e")

        # 下: 左に試合、右に参加者
        paned = ttk.Panedwindow(frame, orient="horizontal")
        paned.grid(row=1, column=0, sticky="nsew")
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
        text = tk.Text(
            page,
            height=OWN_STATS_LINES,
            width=1,  # 幅はタブに合わせて広げる(文字数でウィンドウの幅を決めないため)
            wrap="char",
            font=body_font,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            background=ttk.Style().lookup("TFrame", "background") or "SystemButtonFace",
            cursor="arrow",
        )
        text.grid(row=0, column=0, sticky="nsew")
        text.tag_configure(TAG_LABEL, foreground=LABEL_COLOR)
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
        text.configure(state="disabled")
        return text

    def ownStatsText(self) -> str:
        """自分の成績のタブの文字(テストと確認用)。"""
        return self.own_stats_text.get("1.0", "end-1c")

    def _setOwnStats(self, lines: list[OwnStatsLine]) -> None:
        text = self.own_stats_text
        text.configure(state="normal")
        text.delete("1.0", "end")
        for index, (line_tag, segments) in enumerate(lines):
            if index:
                text.insert("end", "\n")
            for content, tags in segments:
                text.insert("end", content, (*tags, line_tag) if line_tag else tags)
        text.configure(state="disabled")

    # ---- 画面(app.py)から呼ぶもの ----

    def refresh(self) -> None:
        """試合の一覧を、DB の今の内容と絞り込みで表示し直す。選んでいた試合は選んだままにする。"""
        conn = self._get_conn()
        if conn is None:
            return
        games = listMyGames(conn, modes=self._selectedModes(), since=self._selectedSince())
        self._showGames(games)
        if self._selected_game_id in self._games:
            self._selectGame(self._selected_game_id)
        else:
            self._clearParticipants()

    def showGame(self, game_id: int) -> bool:
        """その試合を選んで参加者を出す。絞り込みで隠れていれば、絞り込みを「すべて」に戻す。

        試合が DB になければ(削除した後など)、何もせずに False を返す。
        """
        conn = self._get_conn()
        if conn is None or findMyGame(conn, game_id) is None:
            return False
        self.detail_notebook.select(self.participants_page)
        self._selected_game_id = game_id
        self.refresh()
        if game_id not in self._games:
            self.mode_var.set(ALL_FILTER)
            self.period_var.set(ALL_FILTER)
            # 1回目の読み直しで、隠れていた試合の選択が外れているので、選び直す
            self._selected_game_id = game_id
            self.refresh()
        return game_id in self._games

    def disable(self) -> None:
        """DB を開けなかったときに、操作できないようにする。"""
        self.mode_combo.configure(state="disabled")
        self.period_combo.configure(state="disabled")

    # ---- 絞り込み ----

    def _selectedModes(self) -> tuple[int, ...] | None:
        return dict(MODE_FILTERS).get(self.mode_var.get())

    def _selectedSince(self) -> str | None:
        return sinceForPeriod(self.period_var.get(), self._now())

    # ---- 試合の一覧 ----

    def _showGames(self, games: list[GameListItem]) -> None:
        self._games = {game.game_id: game for game in games}
        target_modes = self._get_config().target_modes
        tree = self.game_tree
        tree.delete(*tree.get_children())
        for game in games:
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
        self.count_var.set(f"{len(games)} 試合")
        if games:
            self.games_title_var.set(GAMES_TITLE)
        elif self._isDbEmpty():
            self.games_title_var.set(NO_GAMES_MESSAGE)
        else:
            self.games_title_var.set(NO_MATCHING_GAMES_MESSAGE)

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
    lines = _numberLines(view.columns)
    lines.append(("", []))
    lines.append((TAG_BUILD, [(BUILD_TITLE, (TAG_HEADING,))]))
    lines.append(_buildLine("武器", view.weapon))
    lines.append(_buildLine("戦術スキル", view.tactical))
    for index, (slot, name) in enumerate(view.equipment):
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
    lines.append(_buildLine("特性", view.traits))
    lines.append(_buildLine("スキル", view.skills))
    return lines
