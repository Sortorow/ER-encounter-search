"""試合の履歴のタブ。docs/PLAN_STATS.md 3.1節。

- 左に自分の試合の一覧(新しい順)、右に選んだ試合の参加者全員(自分を含む。順位の順)を出す。
- 絞り込みはモードと期間。既定は Normal と Rank、直近90日。
- プレイヤー検索のタブから、試合を指定して開ける(showGame)。その試合が絞り込みで隠れていれば、
  絞り込みを「すべて」に戻す。
"""

import math
import sqlite3
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timedelta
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
from er_encounter_search.display import (
    formatCharacter,
    formatDtm,
    formatMode,
    formatParty,
    formatRank,
)
from er_encounter_search.gui.widgets import makeTree
from er_encounter_search.store import repo

TAB_TITLE = "試合の履歴"

# 絞り込みの選択肢: (表示, 値)。値はモードの番号の組(None なら全部)と、日数(None なら全部)
MODE_FILTERS: tuple[tuple[str, tuple[int, ...] | None], ...] = (
    ("Normal と Rank", (2, 3)),
    ("Normal", (2,)),
    ("Rank", (3,)),
    ("Cobalt", (6,)),
    ("すべて", None),
)
PERIOD_FILTERS: tuple[tuple[str, int | None], ...] = (
    ("直近7日", 7),
    ("直近30日", 30),
    ("直近90日", 90),
    ("すべて", None),
)
DEFAULT_MODE_FILTER = "Normal と Rank"
DEFAULT_PERIOD_FILTER = "直近90日"
ALL_FILTER = "すべて"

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
# 自分のパーティの人数は保存していない(PLAN_STATS.md 3.1節)
SELF_PARTY_TEXT = "—"
BOT_MARK = "bot"

GAMES_TITLE = "自分の試合(新しい順)"
NO_GAMES_MESSAGE = "自分の試合のデータがありません。[同期] を押してください"
NO_MATCHING_GAMES_MESSAGE = "この条件の試合はありません。モードか期間を変えてください"
NO_SELECTION_MESSAGE = "左の一覧で試合を選ぶと、参加者を表示します"
HISTORY_LEGEND_LINES = [
    "凡例",
    "  関係: 自分から見て、同じチームなら味方、別のチームなら敵",
    "  パーティ: その人がマッチングに入ったときのパーティの人数"
    f"(自分の分は保存していないので「{SELF_PARTY_TEXT}」)",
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
        self.mode_combo = self._makeCombo(filter_row, self.mode_var, MODE_FILTERS, column=1)
        ttk.Label(filter_row, text="期間:").grid(row=0, column=2, padx=(12, 4))
        self.period_var = tk.StringVar(value=DEFAULT_PERIOD_FILTER)
        self.period_combo = self._makeCombo(filter_row, self.period_var, PERIOD_FILTERS, column=3)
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

        # 右の上は2行: 1行目は試合、2行目は人数か、参加者を出せない理由(長いので折り返す)
        self.participants_title_var = tk.StringVar(value=NO_SELECTION_MESSAGE)
        ttk.Label(right, textvariable=self.participants_title_var).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        self.participants_info_var = tk.StringVar()
        info_label = ttk.Label(right, textvariable=self.participants_info_var, justify="left")
        info_label.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        right.bind(
            "<Configure>", lambda event: info_label.configure(wraplength=max(event.width - 8, 100))
        )
        self.participant_tree = makeTree(
            right, PARTICIPANT_COLUMNS, row=2, stretch={"nickname", "character"}
        )
        ttk.Label(right, text="\n".join(HISTORY_LEGEND_LINES), justify="left").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )

    def _makeCombo(
        self,
        parent: ttk.Frame,
        variable: tk.StringVar,
        choices: tuple[tuple[str, object], ...],
        *,
        column: int,
    ) -> ttk.Combobox:
        labels = [label for label, _value in choices]
        # 幅は「0」の文字の数で指定する。全角の文字があっても切れないように、実際の幅から決める
        body_font = tkfont.nametofont("TkDefaultFont")
        widest = max(body_font.measure(label) for label in labels)
        combo = ttk.Combobox(
            parent,
            textvariable=variable,
            values=labels,
            state="readonly",
            width=math.ceil(widest / body_font.measure("0")) + 1,
        )
        combo.grid(row=0, column=column)
        combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        return combo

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
        days = dict(PERIOD_FILTERS).get(self.period_var.get())
        if days is None:
            return None
        return (self._now() - timedelta(days=days)).isoformat()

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
        self.participants_title_var.set(
            f"{formatDtm(game.start_dtm)} {formatMode(game.matching_mode)} の参加者"
        )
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
        self.participants_title_var.set(NO_SELECTION_MESSAGE)
        self.participants_info_var.set("")


def _participantValues(participant: Participant) -> tuple[str, ...]:
    is_self = participant.relation == RELATION_SELF
    return (
        formatRank(participant.game_rank),
        RELATION_LABELS[participant.relation],
        participant.nickname,
        formatCharacter(participant.character_name, participant.character_num),
        SELF_PARTY_TEXT if is_self else formatParty(participant.pre_made),
        BOT_MARK if participant.is_bot else "",
    )
