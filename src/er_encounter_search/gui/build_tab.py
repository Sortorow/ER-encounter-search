"""ビルドのタブ。docs/PLAN_STATS.md 4.5節(S2-4)。

- キャラを選ぶと、そのキャラの試合のビルドを新しい順に並べる。キャラの選択肢は、自分の成績がある
  試合のあるキャラを、試合の多い順に並べる。既定は、いちばん多いキャラ。
- 表の列は、日時、順位、装備(部位ごとに1列)、コアの特性。装備を部位ごとに見比べられるように、
  装備は1列にまとめない。
- 表の下に、選んだ試合のビルドをすべて出す(武器と熟練度のレベル、戦術スキル、装備、特性、
  スキルの上げ順)。表で名前が切れても、ここで全部見られる。
- 絞り込みはモード(Cobalt は選べない)、期間、順位(1位だけ、3位以内だけ)。
- 成績がない試合(API が返す直近90日より前の試合など)は並べず、数だけを上の行に出す。
- 見出しをクリックすると並べ替える。既定は日時の新しい順。
- 行をダブルクリックするか Enter を押すと、試合の履歴のタブの「自分の成績」で、その試合を開く。
"""

import sqlite3
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any

from er_encounter_search.config import AppConfig
from er_encounter_search.core.build_list import (
    BuildCharacter,
    BuildGame,
    BuildList,
    listBuildCharacters,
    listBuilds,
)
from er_encounter_search.core.own_stats_view import (
    EQUIPMENT_SLOTS,
    MISSING,
    BuildView,
    loadNameBook,
)
from er_encounter_search.display import formatCharacter, formatDtm, formatMode, formatRank
from er_encounter_search.gui.widgets import (
    DEFAULT_PERIOD_FILTER,
    DEFAULT_RANKED_MODE_FILTER,
    PERIOD_FILTERS,
    RANKED_MODE_FILTERS,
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

TAB_TITLE = "ビルド"

MODE_FILTERS = RANKED_MODE_FILTERS
DEFAULT_MODE_FILTER = DEFAULT_RANKED_MODE_FILTER
# 順位の絞り込み: (表示, この順位以内の試合だけ。None なら全部)
RANK_FILTERS: tuple[tuple[str, int | None], ...] = (
    ("すべて", None),
    ("1位だけ", 1),
    ("3位以内だけ", 3),
)
DEFAULT_RANK_FILTER = "すべて"
# 上の行で、順位の絞り込みを説明する言葉
RANK_FILTER_WORDS = {1: "1位", 3: "3位以内"}
# キャラの選択肢の幅を決める見本(選択肢は DB で変わるので、幅は見本で決めておく)
CHARACTER_SAMPLE = "アアアアアアアア(999試合)"

# 装備の列の名前(位置の番号から)
SLOT_COLUMNS = tuple((f"slot{slot}", label) for slot, label in EQUIPMENT_SLOTS)
# 表の列。装備とコアの特性は、余った幅を分け合って広がる(stretch)
BUILD_COLUMNS = (
    ("dtm", "日時", "2026-12-14 21:03", "w"),
    ("rank", "順位", "#10", "w"),
    *((name, label, "アアアアアアアアアア", "w") for name, label in SLOT_COLUMNS),
    ("trait", "特性(コア)", "アアアアアアアア", "w"),
)
COLUMN_NAMES = tuple(name for name, *_ in BUILD_COLUMNS)
STRETCH_COLUMNS = {*(name for name, _label in SLOT_COLUMNS), "trait"}
# 初めてクリックしたときに大きい順にする列(日時は新しい順から)
FIRST_DESCENDING_COLUMNS = ("dtm",)
# 表が求める行の数。下の欄と凡例があるので、ほかのタブ(14行)より少なくして、ウィンドウを
# 高くしない。表は、タブの残りの高さに合わせて広がる
TREE_ROWS = 12

# 下の欄の行の数。4行に、長い装備や特性が折り返す1行を足す
DETAIL_LINES = 5
# 下の欄の、呼び名と内容のあいだ、武器と戦術スキルのあいだ(ピクセル)
LABEL_GAP = 20
COLUMN_GAP = 32
DETAIL_LABELS = ("武器", "装備", "特性", "スキル")
TACTICAL_LABEL = "戦術スキル"
# 武器(熟練度の名前とレベル)の幅を決める見本。これより長いと、戦術スキルが右にずれる
WEAPON_SAMPLE = "アアアアアアアアア Lv20"
TAG_DETAIL = "detail"
EQUIPMENT_SEPARATOR = " / "

NO_GAMES_MESSAGE = "自分の試合のデータがありません。[同期] を押してください"
NO_STATS_GAMES_MESSAGE = (
    "この条件で、自分の成績がある試合はありません。モードか期間を変えてください"
    "(API が返す直近90日より前の試合には、成績がありません)"
)
NO_SELECTION_MESSAGE = "表の試合を選ぶと、その試合のビルドをすべて出します"
OPEN_GAME_HINT = "行をダブルクリック(または Enter)すると、「試合の履歴」で開きます"
BUILD_LEGEND_LINES = (
    "凡例",
    "  装備: 試合の終わりの装備。名前が切れているときは、行を選ぶと表の下に全部出します",
    "  スキル: 上げた順。T はパッシブ、D は武器のスキル、? は番号から読み取れなかったスキル",
)


def characterLabel(character: BuildCharacter) -> str:
    return f"{formatCharacter(character.name, character.character_num)}({character.games}試合)"


def _sortableName(name: str) -> str | None:
    """名前で並べ替えるときの値。値がない(「—」)なら None(向きに関係なく最後に置く)。"""
    return None if name == MISSING else name


def detailLines(build: BuildView) -> list[TextLine]:
    """下の欄の行: 武器と戦術スキル、装備(部位ごとに区切る)、特性、スキルの上げ順。"""
    label = (TAG_LABEL,)
    equipment: list[tuple[str, tuple[str, ...]]] = [("装備", label), ("\t", ())]
    for index, (slot, name) in enumerate(build.equipment):
        if index:
            equipment.append((EQUIPMENT_SEPARATOR, ()))
        equipment += [(slot, label), (" ", ()), (name, ())]
    return [
        (
            TAG_DETAIL,
            [
                ("武器", label),
                ("\t", ()),
                (build.weapon, ()),
                ("\t", ()),
                (TACTICAL_LABEL, label),
                ("\t", ()),
                (build.tactical, ()),
            ],
        ),
        (TAG_DETAIL, equipment),
        (TAG_DETAIL, [("特性", label), ("\t", ()), (build.traits, ())]),
        (TAG_DETAIL, [("スキル", label), ("\t", ()), (build.skills, ())]),
    ]


class BuildTab:
    """ビルドのタブ。Notebook に置く枠(frame)と、その中の部品を持つ。

    DB の接続と設定は、画面(app.py)が持っているものを関数で受け取る。
    now は「直近N日」の基準の時刻(テストで差し替える)。
    on_open_game は、行をダブルクリックしたときに呼ぶ関数(引数は game_id)。None なら何もしない。
    """

    def __init__(
        self,
        parent: ttk.Notebook,
        *,
        get_conn: Callable[[], sqlite3.Connection | None],
        get_config: Callable[[], AppConfig],
        now: Callable[[], datetime],
        on_open_game: Callable[[int], None] | None = None,
    ):
        self._get_conn = get_conn
        self._get_config = get_config
        self._now = now
        self._on_open_game = on_open_game
        self._characters: list[BuildCharacter] = []
        # 選んでいるキャラ。絞り込みを変えても、選択肢にあれば選んだまま
        self._character_num: int | None = None
        self._list: BuildList | None = None
        self._games: dict[int, BuildGame] = {}
        self._selected_game_id: int | None = None
        self.frame = ttk.Frame(parent, padding=(8, 8, 8, 4))
        self._buildWidgets()

    def _buildWidgets(self) -> None:
        frame = self.frame
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)

        # 上: キャラと絞り込み
        filter_row = ttk.Frame(frame)
        filter_row.grid(row=0, column=0, sticky="w", pady=(0, 8))
        ttk.Label(filter_row, text="キャラ:").grid(row=0, column=0, padx=(0, 4))
        self.character_var = tk.StringVar()
        self.character_combo = makeChoiceCombo(
            filter_row,
            self.character_var,
            (CHARACTER_SAMPLE,),
            column=1,
            on_select=self.onCharacterSelect,
        )
        self.character_combo.configure(values=())
        ttk.Label(filter_row, text="モード:").grid(row=0, column=2, padx=(12, 4))
        self.mode_var = tk.StringVar(value=DEFAULT_MODE_FILTER)
        self.mode_combo = makeChoiceCombo(
            filter_row,
            self.mode_var,
            (label for label, _modes in MODE_FILTERS),
            column=3,
            on_select=self.refresh,
        )
        ttk.Label(filter_row, text="期間:").grid(row=0, column=4, padx=(12, 4))
        self.period_var = tk.StringVar(value=DEFAULT_PERIOD_FILTER)
        self.period_combo = makeChoiceCombo(
            filter_row,
            self.period_var,
            (label for label, _days in PERIOD_FILTERS),
            column=5,
            on_select=self.refresh,
        )
        ttk.Label(filter_row, text="順位:").grid(row=0, column=6, padx=(12, 4))
        self.rank_var = tk.StringVar(value=DEFAULT_RANK_FILTER)
        self.rank_combo = makeChoiceCombo(
            filter_row,
            self.rank_var,
            (label for label, _rank in RANK_FILTERS),
            column=7,
            on_select=self._loadBuilds,
        )

        # 対象の試合の数などの説明(長くなることがあるので折り返す)
        self.info_var = tk.StringVar()
        info_label = ttk.Label(frame, textvariable=self.info_var, justify="left")
        info_label.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        frame.bind(
            "<Configure>", lambda event: info_label.configure(wraplength=max(event.width - 24, 100))
        )

        table_frame = ttk.Frame(frame)
        table_frame.grid(row=2, column=0, sticky="nsew")
        self.tree = makeTree(
            table_frame, BUILD_COLUMNS, row=0, stretch=STRETCH_COLUMNS, height=TREE_ROWS
        )
        self.tree.bind("<<TreeviewSelect>>", self.onGameSelect)
        self.tree.bind("<Double-1>", self.onGameActivate)
        self.tree.bind("<Return>", self.onGameActivate)
        self.sorter = HeadingSorter(
            self.tree,
            BUILD_COLUMNS,
            on_change=self._render,
            first_descending=FIRST_DESCENDING_COLUMNS,
        )
        self.sorter.setOrder("dtm", descending=True)

        # 下: 選んだ試合のビルド。見出しの右の空いたところに、試合を開く操作の案内
        # (行を増やさないように、ここに置く)
        detail_title_row = ttk.Frame(frame)
        detail_title_row.grid(row=3, column=0, sticky="ew", pady=(8, 2))
        detail_title_row.columnconfigure(0, weight=1)
        self.detail_title_var = tk.StringVar(value=NO_SELECTION_MESSAGE)
        ttk.Label(detail_title_row, textvariable=self.detail_title_var).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(detail_title_row, text=OPEN_GAME_HINT).grid(
            row=0, column=1, sticky="e", padx=(12, 0)
        )
        self.detail_text = self._buildDetail(frame)
        self.detail_text.grid(row=4, column=0, sticky="ew")
        ttk.Label(frame, text="\n".join(BUILD_LEGEND_LINES), justify="left").grid(
            row=5, column=0, sticky="w", pady=(6, 0)
        )

    def _buildDetail(self, parent: ttk.Frame) -> tk.Text:
        """下の欄。呼び名と内容をタブの位置でそろえ、折り返した行は内容の位置から始める。"""
        body_font = tkfont.nametofont("TkDefaultFont")
        text = makeReadOnlyText(parent, height=DETAIL_LINES)
        label_width = max(body_font.measure(label) for label in DETAIL_LABELS) + LABEL_GAP
        weapon_width = body_font.measure(WEAPON_SAMPLE) + COLUMN_GAP
        tactical_width = body_font.measure(TACTICAL_LABEL) + LABEL_GAP
        text.tag_configure(
            TAG_DETAIL,
            tabs=(
                label_width,
                label_width + weapon_width,
                label_width + weapon_width + tactical_width,
            ),
            lmargin2=label_width,
        )
        return text

    def detailText(self) -> str:
        """下の欄の文字(テストと確認用)。"""
        return self.detail_text.get("1.0", "end-1c")

    # ---- 画面(app.py)から呼ぶもの ----

    def refresh(self) -> None:
        """キャラの選択肢とビルドの一覧を、DB の今の内容と絞り込みで作り直す。

        選んでいたキャラが選択肢になくなったら、いちばん試合の多いキャラにする。
        """
        conn = self._get_conn()
        if conn is None:
            return
        characters = listBuildCharacters(
            conn, modes=self._selectedModes(), since=self._selectedSince()
        )
        self._characters = characters
        labels = [characterLabel(character) for character in characters]
        self.character_combo.configure(values=labels)
        numbers = [character.character_num for character in characters]
        if self._character_num not in numbers:
            self._character_num = numbers[0] if numbers else None
        if self._character_num is None:
            self.character_var.set("")
        else:
            self.character_var.set(labels[numbers.index(self._character_num)])
        self._loadBuilds()

    def disable(self) -> None:
        """DB を開けなかったときに、操作できないようにする。"""
        for combo in (self.character_combo, self.mode_combo, self.period_combo, self.rank_combo):
            combo.configure(state="disabled")

    # ---- 絞り込み ----

    def _selectedModes(self) -> tuple[int, ...]:
        return dict(MODE_FILTERS)[self.mode_var.get()]

    def _selectedSince(self) -> str | None:
        return sinceForPeriod(self.period_var.get(), self._now())

    def _selectedMaxRank(self) -> int | None:
        return dict(RANK_FILTERS)[self.rank_var.get()]

    def selectCharacter(self, character_num: int) -> None:
        """キャラを選ぶ(選択肢にあるとき。テストと確認用)。"""
        numbers = [character.character_num for character in self._characters]
        if character_num in numbers:
            self.character_combo.current(numbers.index(character_num))
            self.onCharacterSelect()

    def onCharacterSelect(self) -> None:
        index = self.character_combo.current()
        if 0 <= index < len(self._characters):
            self._character_num = self._characters[index].character_num
            self._loadBuilds()

    # ---- ビルドの一覧 ----

    def _loadBuilds(self) -> None:
        conn = self._get_conn()
        if conn is None:
            return
        if self._character_num is None:
            self._list = None
        else:
            self._list = listBuilds(
                conn,
                self._character_num,
                modes=self._selectedModes(),
                since=self._selectedSince(),
                max_rank=self._selectedMaxRank(),
                names=loadNameBook(conn),
            )
        self._render()

    def _render(self) -> None:
        """一覧を、並べ方に合わせて表に出す。選んでいた試合が残っていれば、選んだままにする。"""
        tree = self.tree
        tree.delete(*tree.get_children())
        games = self._list.games if self._list is not None else []
        self._games = {game.game_id: game for game in games}
        for game in self.sorter.sort(games, _sortValue):
            tree.insert("", "end", iid=str(game.game_id), values=_rowValues(game))
        self.info_var.set(self._describe())
        if self._selected_game_id in self._games:
            iid = str(self._selected_game_id)
            tree.selection_set(iid)
            tree.see(iid)
            self._showDetail(self._selected_game_id)
        else:
            self._clearDetail()

    def _describe(self) -> str:
        build_list = self._list
        if build_list is None or self._character_num is None:
            conn = self._get_conn()
            if conn is not None and repo.countMyGames(conn) == 0:
                return NO_GAMES_MESSAGE
            return NO_STATS_GAMES_MESSAGE
        character = next(c for c in self._characters if c.character_num == self._character_num)
        name = formatCharacter(character.name, character.character_num)
        text = (
            f"対象: 自分のキャラが {name} で、自分の成績がある試合 {build_list.with_stats} 件"
            "(Cobalt は数えません)"
        )
        max_rank = self._selectedMaxRank()
        if max_rank is not None:
            words = RANK_FILTER_WORDS[max_rank]
            shown = len(build_list.games)
            text += (
                f"。そのうち{words}の試合 {shown} 件を出しています"
                if shown
                else f"。そのうち{words}の試合はありません"
            )
        if build_list.without_stats:
            text += (
                f"。成績がない {build_list.without_stats} 件は出しません"
                "(API が返す直近90日より前の試合など)"
            )
        return text

    def onGameSelect(self, _event: object = None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        try:
            game_id = int(selection[0])
        except ValueError:
            return
        if game_id in self._games:
            self._showDetail(game_id)

    def onGameActivate(self, event: tk.Event | None = None) -> str | None:
        """行をダブルクリックしたか、Enter を押したときに、その試合を試合の履歴で開く。

        見出しや空いたところをダブルクリックしたときは、何もしない(前に選んだ行を開かないように)。
        """
        tree = self.tree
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

    # ---- 下の欄 ----

    def _showDetail(self, game_id: int) -> None:
        game = self._games[game_id]
        self._selected_game_id = game_id
        self.detail_title_var.set(
            f"{formatDtm(game.start_dtm)} {formatMode(game.matching_mode)} "
            f"{formatRank(game.game_rank)} の試合のビルド"
        )
        setTextLines(self.detail_text, detailLines(game.build))

    def _clearDetail(self) -> None:
        self._selected_game_id = None
        self.detail_title_var.set(NO_SELECTION_MESSAGE)
        setTextLines(self.detail_text, [])


def _rowValues(game: BuildGame) -> tuple[str, ...]:
    build = game.build
    return (
        formatDtm(game.start_dtm),
        formatRank(game.game_rank),
        *(name for _slot, name in build.equipment),
        build.core_trait,
    )


def _sortValue(game: BuildGame, column: str) -> Any:
    if column == "dtm":
        return datetime.fromisoformat(game.start_dtm)
    if column == "rank":
        return game.game_rank
    if column == "trait":
        return _sortableName(game.build.core_trait)
    slot = COLUMN_NAMES.index(column) - COLUMN_NAMES.index(SLOT_COLUMNS[0][0])
    return _sortableName(game.build.equipment[slot][1])
