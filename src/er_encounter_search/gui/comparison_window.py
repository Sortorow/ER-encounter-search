"""1試合の、参加者全員の成績を並べて比べるウィンドウ。docs/PLAN_REFACTORING.md の S4。

- 上に、1人1行の表。見出しをクリックすると並べ替える。既定は順位の順。自分と味方の行に色を付ける。
  列が多いので、ウィンドウが狭いときは横にスクロールする。
- 下に、自分のビルドと、表で選んだ人のビルドを左右に並べる。
- 1つのウィンドウを使い回す。別の試合を開くと、中身を入れ替える(show)。
- 文字の変数(StringVar)は使わない。閉じた後に残った変数が、同期や取得のスレッドで片付けられると、
  画面のスレッドを待って止まることがあるため(settings_dialog.py の close を参照)。
- 何を取得して持つかは core/game_comparison.py、取得は comparison_controller.py。
"""

import tkinter as tk
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any

from er_encounter_search.core.game_comparison import ComparedPlayer, GameComparison
from er_encounter_search.core.own_stats_view import (
    MISSING,
    NameBook,
    describeBuild,
    formatCount,
    formatSeconds,
    formatTenths,
    nameOf,
    toNumber,
)
from er_encounter_search.core.sync_all import describeUnreadable
from er_encounter_search.display import (
    formatCharacter,
    formatDtm,
    formatMode,
    formatRank,
    formatRelation,
)
from er_encounter_search.domain import RELATION_ALLY, RELATION_ENEMY, RELATION_SELF
from er_encounter_search.gui.build_panel import detailLines, makeBuildText
from er_encounter_search.gui.widgets import ColumnSpec, HeadingSorter, makeTree, setTextLines
from er_encounter_search.store.game_repo import GameListItem

WINDOW_TITLE = "全員の成績"


@dataclass(frozen=True)
class NumberColumn:
    """表の数字の列。key は成績の項目(列の名前にも使う)、sample は幅を決める見本。"""

    key: str
    heading: str
    sample: str = "999,999"
    format: Callable[[Any], str] = formatCount


# 呼び名は「自分の成績」(core/own_stats_view.py)に合わせ、長いものは短くする(凡例で補う)
NUMBER_COLUMNS = (
    NumberColumn("playerKill", "キル", "99"),
    NumberColumn("playerAssistant", "アシスト", "99"),
    NumberColumn("playerDeaths", "デス", "99"),
    NumberColumn("damageToPlayer", "与ダメージ"),
    NumberColumn("damageFromPlayer", "受けたダメージ"),
    NumberColumn("protectAbsorb", "シールド吸収量"),
    NumberColumn("healAmount", "回復量"),
    NumberColumn("teamRecover", "味方への回復量"),
    NumberColumn("ccTimeToPlayer", "CC時間(秒)", "999.9", formatTenths),
    NumberColumn("monsterKill", "動物", "999"),
    NumberColumn("playTime", "生存時間", "99:59", formatSeconds),
)
COLUMNS: tuple[ColumnSpec, ...] = (
    ("rank", "順位", "#10", "w"),
    ("relation", "関係", "自分", "w"),
    ("nickname", "ニックネーム", "ＷＷＷＷＷＷＷＷＷ", "w"),
    ("character", "キャラ", "アアアアアア", "w"),
    ("weapon", "武器", "アサルトライフル", "w"),
    *((column.key, column.heading, column.sample, "e") for column in NUMBER_COLUMNS),
    ("bot", "bot", "bot", "w"),
)
TREE_ROWS = 16
# ビルドの欄の行の数。いちばん狭くしても、長い装備と特性が折り返して収まるように
BUILD_LINES = 8
# ウィンドウのいちばん狭い幅(全角の文字の数)と、表のいちばん少ない行の数
MIN_WIDTH_CHARS = 75
MIN_TREE_ROWS = 5
BOT_MARK = "bot"
# 自分と味方の行の色(行のタグは、関係の値)
ROW_COLORS = {RELATION_SELF: "#d3e5f7", RELATION_ALLY: "#ecf4fc"}
_RELATION_ORDER = {RELATION_SELF: 0, RELATION_ALLY: 1, RELATION_ENEMY: 2}
# ウィンドウの初めの大きさで、画面の端に残す余白(ピクセル)
SCREEN_MARGIN = 80

OWN_BUILD_TITLE = "自分のビルド"
NO_SELECTION_MESSAGE = "表でほかの人を選ぶと、その人のビルドをここに出します"
UNFINISHED_NOTE = "試合の途中の内容です"
LEGEND_LINES = (
    "凡例",
    "  色の付いた行: 自分(濃い色)と味方",
    "  受けたダメージ: プレイヤーから受けた分    シールド吸収量: シールドで防いだダメージ"
    "    回復量: 自然回復を除く",
    "  この画面の内容は保存しません。アプリを閉じると消えます",
)


class ComparisonWindow:
    """比較のウィンドウ。on_closed は、閉じたときに呼ぶ。"""

    def __init__(self, parent: tk.Tk, *, on_closed: Callable[[], None]):
        self._on_closed = on_closed
        self._players: dict[str, ComparedPlayer] = {}
        self._characters: Mapping[int, str] = {}
        self._names = NameBook({}, {}, {}, {})
        self.closed = False
        self.window = window = tk.Toplevel(parent)
        window.withdraw()
        window.title(WINDOW_TITLE)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        self._buildWidgets()
        self._place(parent)
        window.deiconify()

    def _buildWidgets(self) -> None:
        frame = ttk.Frame(self.window, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure((0, 1), weight=1, uniform="build")
        frame.rowconfigure(1, weight=1)

        self.title_label = ttk.Label(frame)
        self.title_label.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        table_frame = ttk.Frame(frame)
        table_frame.grid(row=1, column=0, columnspan=2, sticky="nsew")
        self.tree = tree = makeTree(
            table_frame,
            COLUMNS,
            row=0,
            stretch={"nickname", "character"},
            height=TREE_ROWS,
            x_scroll=True,
        )
        for relation, color in ROW_COLORS.items():
            tree.tag_configure(relation, background=color)
        tree.bind("<<TreeviewSelect>>", self.onPlayerSelect)
        self.sorter = HeadingSorter(
            tree,
            COLUMNS,
            on_change=self._render,
            first_descending=(column.key for column in NUMBER_COLUMNS),
        )
        self.sorter.setOrder("rank", descending=False)

        ttk.Label(frame, text=OWN_BUILD_TITLE).grid(row=2, column=0, sticky="w", pady=(10, 2))
        self.selected_title_label = ttk.Label(frame, text=NO_SELECTION_MESSAGE)
        self.selected_title_label.grid(row=2, column=1, sticky="w", padx=(16, 0), pady=(10, 2))
        self.own_build = makeBuildText(frame, height=BUILD_LINES)
        self.own_build.grid(row=3, column=0, sticky="ew")
        self.selected_build = makeBuildText(frame, height=BUILD_LINES)
        self.selected_build.grid(row=3, column=1, sticky="ew", padx=(16, 0))
        ttk.Label(frame, text="\n".join(LEGEND_LINES), justify="left").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )

    def _place(self, parent: tk.Tk) -> None:
        """すべての列が見える大きさで開く。画面に収まらなければ、収まる大きさにする。"""
        window = self.window
        window.update_idletasks()
        limits = (window.winfo_screenwidth(), window.winfo_screenheight())
        needs = (window.winfo_reqwidth(), window.winfo_reqheight())
        width, height = (
            min(need, limit - SCREEN_MARGIN) for need, limit in zip(needs, limits, strict=True)
        )
        # 元のウィンドウから少しずらす。画面の右や下にはみ出すなら、その分だけ戻す
        wanted = (parent.winfo_rootx() + 40, parent.winfo_rooty() + 40)
        x, y = (
            max(0, min(start, limit - size - SCREEN_MARGIN // 2))
            for start, limit, size in zip(wanted, limits, (width, height), strict=True)
        )
        row_height = int(ttk.Style().lookup("Treeview", "rowheight"))
        min_width = tkfont.nametofont("TkDefaultFont").measure("あ") * MIN_WIDTH_CHARS
        min_height = needs[1] - row_height * (TREE_ROWS - MIN_TREE_ROWS)
        window.minsize(min(min_width, width), min(min_height, height))
        window.geometry(f"{width}x{height}+{x}+{y}")

    # ---- 表示 ----

    def show(
        self,
        game: GameListItem,
        comparison: GameComparison,
        *,
        characters: Mapping[int, str],
        names: NameBook,
    ) -> None:
        """この試合の成績を出す。前に出していた試合の選択は外す。並べ方は、そのままにする。"""
        self._characters = characters
        self._names = names
        self._players = {str(index): player for index, player in enumerate(comparison.players)}
        self.title_label.configure(text=_describeGame(game, comparison))
        self.tree.selection_set(())
        self._render()
        self.tree.xview_moveto(0)
        self.tree.yview_moveto(0)
        self._showBuild(self.own_build, self._ownPlayer())
        self._clearSelected()

    def _ownPlayer(self) -> ComparedPlayer | None:
        return next(
            (
                player
                for player in self._players.values()
                if player.participant.relation == RELATION_SELF
            ),
            None,
        )

    def _render(self) -> None:
        """表を、並べ方に合わせて作り直す。選んでいた人は、選んだままにする。"""
        tree = self.tree
        selection = tree.selection()
        tree.delete(*tree.get_children())
        for key in self.sorter.sort(self._players, self._sortValue):
            player = self._players[key]
            tree.insert(
                "",
                "end",
                iid=key,
                values=self._rowValues(player),
                tags=(player.participant.relation,),
            )
        if selection and selection[0] in self._players:
            tree.selection_set(selection[0])
            tree.see(selection[0])

    def _characterName(self, player: ComparedPlayer) -> str:
        number = player.participant.character_num
        name = self._characters.get(number) if number is not None else None
        return formatCharacter(name, number)

    def _weaponName(self, player: ComparedPlayer) -> str:
        return nameOf(self._names.masteries, player.stats.get("bestWeapon"))

    def _rowValues(self, player: ComparedPlayer) -> tuple[str, ...]:
        participant = player.participant
        return (
            formatRank(participant.game_rank),
            formatRelation(participant.relation),
            participant.nickname,
            self._characterName(player),
            self._weaponName(player),
            *(column.format(player.stats.get(column.key)) for column in NUMBER_COLUMNS),
            BOT_MARK if participant.is_bot else "",
        )

    def _sortValue(self, key: str, column: str) -> Any:
        player = self._players[key]
        participant = player.participant
        match column:
            case "rank":
                return participant.game_rank
            case "relation":
                return _RELATION_ORDER[participant.relation]
            case "nickname":
                return participant.nickname.casefold()
            case "character":
                return self._characterName(player)
            case "weapon":
                name = self._weaponName(player)
                return None if name == MISSING else name
            case "bot":
                return not participant.is_bot
            case _:
                return toNumber(player.stats.get(column))

    # ---- ビルド ----

    def onPlayerSelect(self, _event: object = None) -> None:
        selection = self.tree.selection()
        player = self._players.get(selection[0]) if selection else None
        if player is None or player.participant.relation == RELATION_SELF:
            # 自分のビルドは、いつも左に出ている
            self._clearSelected()
            return
        self.selected_title_label.configure(
            text=f"{player.participant.nickname}({self._characterName(player)})のビルド"
        )
        self._showBuild(self.selected_build, player)

    def _clearSelected(self) -> None:
        self.selected_title_label.configure(text=NO_SELECTION_MESSAGE)
        self._showBuild(self.selected_build, None)

    def _showBuild(self, text: tk.Text, player: ComparedPlayer | None) -> None:
        lines = []
        if player is not None:
            lines = detailLines(describeBuild(player.stats, names=self._names))
        setTextLines(text, lines)

    # ---- 前に出す、閉じる ----

    def focus(self) -> None:
        self.window.deiconify()
        self.window.lift()
        self.tree.focus_set()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.window.destroy()
        self._on_closed()


def _describeGame(game: GameListItem, comparison: GameComparison) -> str:
    """表の上の1行。"""
    bots = sum(player.participant.is_bot for player in comparison.players)
    parts = [
        f"{formatDtm(game.start_dtm)} {formatMode(game.matching_mode)} の試合"
        f"    {len(comparison.players)} 人(うち bot {bots} 人)"
    ]
    if not comparison.is_finished:
        parts.append(UNFINISHED_NOTE)
    unreadable = describeUnreadable(0, comparison.unreadable_count)
    if unreadable is not None:
        parts.append(unreadable)
    return "。".join(parts)
