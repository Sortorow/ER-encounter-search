"""CLI のテスト。実際の API は呼ばず、本物のキーのファイルにも触れない。"""

import json
from datetime import datetime, timedelta

import pytest

from er_encounter_search import __main__ as cli
from er_encounter_search import config as config_module
from er_encounter_search.api.client import TransportResponse
from er_encounter_search.app_log import LOG_FILE_NAME
from er_encounter_search.store import account_repo, db, game_repo, participant_repo
from er_encounter_search.store.sync_lock import SYNC_LOCKED_MESSAGE, acquireSyncLock
from er_encounter_search.time_util import nowDatetime
from fakes import (
    L10N_URL_V1,
    SAMPLE_NAME_COUNTS_TEXT,
    FakeDownloadServer,
    FakeErServer,
    loadFixture,
    loadL10nSample,
    makeClient,
    privateTexts,
)
from game_data import ACCOUNT_ID

SECRET = "cli-secret-key-value"
MY_NICKNAME = "MyPlayer"
RANK_GAME_ID = 1003
NORMAL_GAME_ID = 1020
LIST_ROWS = [
    row
    for name in ("user_games_page1.json", "user_games_page2.json")
    for row in loadFixture(name)["userGames"]
]
GAME_DETAILS = {
    RANK_GAME_ID: loadFixture("game_rank.json")["userGames"],
    NORMAL_GAME_ID: loadFixture("game_normal.json")["userGames"],
}


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """設定の保存先とアプリのルートを一時フォルダに差し替える。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(config_module, "getAppRoot", lambda: tmp_path / "app")
    monkeypatch.delenv("ER_API_KEY", raising=False)
    return tmp_path


def testConfigHidesKey(isolated, monkeypatch, capsys):
    monkeypatch.setenv("ER_API_KEY", SECRET)
    assert cli.main(["config"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "見つかりました" in output
    assert SECRET not in output


def testConfigExcludeBotsDefaultsToOnAndCanBeTurnedOff(isolated, capsys):
    assert cli.main(["config"]) == cli.EXIT_OK
    assert "exclude_bots: on" in capsys.readouterr().out

    assert cli.main(["config", "--exclude-bots", "off"]) == cli.EXIT_OK
    assert "exclude_bots: off" in capsys.readouterr().out
    assert config_module.loadConfig(config_module.getConfigPath()).exclude_bots is False

    cli.main(["config", "--exclude-bots", "on"])
    assert config_module.loadConfig(config_module.getConfigPath()).exclude_bots is True


def testConfigFollowsDataDirChosenInGui(isolated, capsys):
    # 画面で保存先を変えたとき(保存先の記録がある)は、CLI も同じ保存先を使う
    chosen = isolated / "chosen"
    chosen.mkdir()
    config_module.saveDataDir(chosen)
    assert cli.main(["config", "--exclude-bots", "off"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert f"保存先      : {chosen}" in output
    assert f"DB          : {chosen / 'encounters.db'}" in output
    assert config_module.loadConfig(chosen / "config.json").exclude_bots is False


def testMissingDataDirIsConfigError(isolated, capsys):
    gone = isolated / "gone"
    gone.mkdir()
    config_module.saveDataDir(gone)
    gone.rmdir()
    assert cli.main(["search", "player"]) == cli.EXIT_CONFIG_ERROR
    assert "保存先のフォルダが見つかりません" in capsys.readouterr().err
    # 見つからないフォルダを作らない
    assert not gone.exists()


def testConfigReportsMissingKey(isolated, capsys):
    assert cli.main(["config"]) == cli.EXIT_OK
    assert "APIキーが見つかりません" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["sync-my-games", "update", "sync"])
def testSyncWithoutNicknameIsConfigError(isolated, capsys, command):
    assert cli.main([command]) == cli.EXIT_CONFIG_ERROR
    assert "自分のアカウントがありません" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["sync-my-games", "update", "sync"])
def testSyncWithoutKeyIsConfigError(isolated, capsys, command):
    cli.main(["account", "--add", "Me"])
    capsys.readouterr()
    assert cli.main([command]) == cli.EXIT_CONFIG_ERROR
    assert "APIキーが見つかりません" in capsys.readouterr().err


@pytest.fixture
def fake_server(isolated, monkeypatch, capsys):
    """自分のニックネームとキーを設定し、API クライアントと言語データのダウンロードを偽物につなぐ。

    ダウンロード先の偽物は server.downloads で参照できる。
    """
    monkeypatch.setenv("ER_API_KEY", SECRET)
    cli.main(["account", "--add", MY_NICKNAME])
    capsys.readouterr()
    server = FakeErServer({MY_NICKNAME: list(LIST_ROWS)}, game_details=dict(GAME_DETAILS))
    received_keys = []

    def createFakeClient(api_key, rate_per_sec):
        received_keys.append(api_key)
        return makeClient(server)

    downloads = FakeDownloadServer({L10N_URL_V1: loadL10nSample()})
    monkeypatch.setattr(cli, "createClient", createFakeClient)
    monkeypatch.setattr(cli, "createDownloadSession", lambda: downloads)
    server.received_keys = received_keys
    server.downloads = downloads
    return server


def configuredDbPath():
    return config_module.getDbPath()


def openTestDb():
    return db.openDb(configuredDbPath())


@pytest.mark.parametrize("command", ["sync-my-games", "update", "sync"])
def testSyncRefusesWhileAnotherSyncHoldsTheLock(fake_server, capsys, command):
    # 別の画面か CLI が同期している間は、API を呼ばずに終わる
    with acquireSyncLock(configuredDbPath()):
        assert cli.main([command]) == cli.EXIT_SYNC_LOCKED
    assert SYNC_LOCKED_MESSAGE in capsys.readouterr().err
    assert fake_server.requests == []

    # ロックが外れれば同期でき、終わったらロックを外している
    assert cli.main([command]) == cli.EXIT_OK
    acquireSyncLock(configuredDbPath()).release()


def detailStatuses(conn) -> dict[int, str]:
    rows = conn.execute("SELECT game_id, detail_status FROM games")
    return {row["game_id"]: row["detail_status"] for row in rows}


def testSyncStoresEncounters(fake_server, capsys):
    assert cli.main(["sync"]) == cli.EXIT_OK

    output = capsys.readouterr().out
    assert SECRET not in output
    assert fake_server.received_keys == [SECRET]
    # 最初に名前を取得する(API 1回とダウンロード1回)
    assert "[1/3] 名前(キャラクター、アイテムなど)とシーズンを確認します" in output
    assert f"名前: 更新しました({SAMPLE_NAME_COUNTS_TEXT})" in output
    assert fake_server.countRequests("/v1/l10n/") == 1
    assert len(fake_server.downloads.calls) == 1
    assert SECRET not in repr(fake_server.downloads.calls)
    # Cobalt の1件を除く19件が対象。詳細があるのは2件だけ(ほかは 404 で失敗)
    assert "対象 19 件" in output
    assert "19 / 19 件" in output
    assert "確定 2 件、保留 0 件、失敗 17 件" in output
    assert "延べ 43 人" in output
    assert fake_server.countRequests("/v1/user/nickname") == 1
    assert fake_server.countRequests("/v1/games/") == 19

    conn = openTestDb()
    try:
        assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == 20
        assert participant_repo.countEncounters(conn) == 43
        statuses = detailStatuses(conn)
        assert statuses[RANK_GAME_ID] == statuses[NORMAL_GAME_ID] == "complete"
    finally:
        conn.close()


def testUpdateAfterSyncFetchesNothingNew(fake_server, capsys):
    fake_server.games_by_nickname[MY_NICKNAME] = [
        row for row in LIST_ROWS if row["gameId"] in GAME_DETAILS
    ]
    assert cli.main(["sync"]) == cli.EXIT_OK
    capsys.readouterr()
    fake_server.requests.clear()

    fake_server.ranks[MY_NICKNAME] = {"mmr": 3060, "rank": 54321, "serverRank": 0}
    assert cli.main(["update"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "[2/3] 自分の試合一覧の、新しい分を取得します" in output
    assert "  今の順位を記録しました" in output
    assert "新しく取得する試合詳細はありません" in output
    assert fake_server.countRequests("/v1/games/") == 0
    assert fake_server.countRequests("/v1/user/games/uid/") == 1
    # 言語データの URL が同じなので、ダウンロードし直さない
    assert f"名前: 変更なし({SAMPLE_NAME_COUNTS_TEXT})" in output
    assert fake_server.countRequests("/v1/l10n/") == 1
    assert len(fake_server.downloads.calls) == 1


@pytest.mark.parametrize(("command", "list_requests"), [("update", 1), ("sync", 2)])
def testSyncRereadsAllPagesButUpdateStopsAtKnownGames(fake_server, capsys, command, list_requests):
    # 一覧は2ページ(20件)。1回目で全部保存済みにしておく
    assert cli.main(["sync"]) == cli.EXIT_OK
    capsys.readouterr()
    fake_server.requests.clear()

    assert cli.main([command]) == cli.EXIT_OK
    output = capsys.readouterr().out
    title = {
        "update": "[2/3] 自分の試合一覧の、新しい分を取得します",
        "sync": "[2/3] 自分の試合一覧を、直近90日分すべて読み直します",
    }[command]
    assert title in output
    assert fake_server.countRequests("/v1/user/games/uid/") == list_requests
    assert "自分の試合一覧: 新規 0 件、保存済みの合計 20 件" in output


def testSyncContinuesWhenCharacterNamesFail(fake_server, capsys):
    fake_server.downloads.files.clear()  # ダウンロード先が 404 を返す
    assert cli.main(["sync"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "名前(キャラクター、アイテムなど)を取得できませんでした" in output
    assert "検索では番号で表示します" in output
    # 名前がなくても、参加者は保存する
    assert "延べ 43 人" in output

    # 検索では番号で表示し、sync で名前を取得できることを案内する
    assert cli.main(["search", "player11"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    game_line = next(line for line in output.splitlines() if "Rank" in line)
    assert game_line.split()[4] == "88"
    assert "キャラクター名をまだ取得していない" in output


def testSyncWarnsButKeepsSavedNamesWhenRefreshFails(fake_server, capsys):
    assert cli.main(["sync"]) == cli.EXIT_OK
    capsys.readouterr()
    fake_server.l10n_paths["Japanese"] = "https://cdn.example.invalid/l10n/new.txt"  # 404
    assert cli.main(["sync"]) == cli.EXIT_OK
    assert "保存済みの名前を使います" in capsys.readouterr().out


def testSyncStopsOnAuthErrorAtCharacterNames(fake_server, capsys):
    # 最初のリクエスト(言語データの URL)で 403。この先も失敗するので、警告ではなく止める
    fake_server.overrides[1] = TransportResponse(403, "")
    assert cli.main(["sync"]) == cli.EXIT_API_ERROR
    assert "認証エラー" in capsys.readouterr().err
    assert fake_server.countRequests("/v1/user/") == 0


def testSyncInterruptedByCtrlCResumesNextTime(fake_server, capsys):
    fake_server.games_by_nickname[MY_NICKNAME] = [
        row for row in LIST_ROWS if row["gameId"] in GAME_DETAILS
    ]

    def interrupt():
        raise KeyboardInterrupt

    # 1回目: 言語データの URL、2〜3回目: 戦術スキルの表、4回目: シーズン、5回目: ニックネーム、
    # 6回目: 一覧、7回目: 順位、8回目: Rank の詳細、9回目: Normal の詳細で Ctrl+C
    fake_server.overrides[9] = interrupt
    assert cli.main(["sync"]) == cli.EXIT_INTERRUPTED
    assert "続きから" in capsys.readouterr().out

    conn = openTestDb()
    try:
        assert detailStatuses(conn) == {RANK_GAME_ID: "complete", NORMAL_GAME_ID: "none"}
    finally:
        conn.close()

    fake_server.requests.clear()
    fake_server.overrides.clear()
    assert cli.main(["sync"]) == cli.EXIT_OK
    assert fake_server.requestedGameIds() == [NORMAL_GAME_ID]
    conn = openTestDb()
    try:
        assert set(detailStatuses(conn).values()) == {"complete"}
        assert participant_repo.countEncounters(conn) == 43
    finally:
        conn.close()


@pytest.fixture
def synced_server(fake_server, monkeypatch, capsys):
    """偽のサーバーで sync を済ませた状態にする。検索には APIキーが要らないので、キーは消す。"""
    assert cli.main(["sync"]) == cli.EXIT_OK
    capsys.readouterr()
    fake_server.requests.clear()
    monkeypatch.delenv("ER_API_KEY", raising=False)
    return fake_server


def testSearchSinglePlayerShowsGames(synced_server, capsys):
    assert cli.main(["search", "player11"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "1 人見つかりました" in output
    assert "Player11" in output
    # 1人だけなので、試合の一覧も出る(Rank の試合で味方、相手も自分も6位)
    assert "Player11 と同じだった試合(1 件、新しい順)" in output
    # 日時は要約の表にも出るので、モード名で試合の行を探す
    game_line = next(line for line in output.splitlines() if "Rank" in line)
    cells = game_line.split()
    assert cells[:2] == ["2026-12-08", "21:00"]
    assert [cells[2], cells[3]] == ["Rank", "味方"]
    # キャラクター番号 88 は、名前で表示する
    assert cells[4] == "テストキャラ88"
    assert cells[5:] == ["#6", "#6", "ソロ"]
    # 見出しに「相手の」は付けず、凡例で各列を説明する
    assert "参加形態" in output
    assert "相手の" not in output
    assert output.count("凡例") == 1
    assert "キャラクター名をまだ取得していない" not in output
    # 検索では API を呼ばない
    assert synced_server.requests == []


def testSearchMultiplePlayersShowsSummaryOnlyUnlessGamesFlag(synced_server, capsys):
    assert cli.main(["search", "player0"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "9 人見つかりました" in output
    assert "同じだった試合" not in output
    # 試合の一覧を出さないときは、凡例も出さない
    assert "凡例" not in output

    assert cli.main(["search", "player0", "--games"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert output.count("同じだった試合") == 9
    # 凡例は9人分の一覧の最後に1回だけ
    assert output.count("凡例") == 1
    assert output.rstrip().endswith(cli.ENCOUNTER_LEGEND_LINES[-1])


def setLastSyncDaysAgo(days: int) -> None:
    value = (nowDatetime() - timedelta(days=days)).replace(microsecond=0).isoformat()
    conn = openTestDb()
    try:
        with db.transaction(conn):
            account_repo.setAccountValue(conn, "last_sync_at", value, account_id=ACCOUNT_ID)
    finally:
        conn.close()


def testSearchWarnsWhenLastSyncIsOverEightyDaysAgo(synced_server, capsys):
    # sync の直後なので警告は出ない
    assert cli.main(["search", "player11"]) == cli.EXIT_OK
    assert "注意" not in capsys.readouterr().out

    setLastSyncDaysAgo(85)
    assert cli.main(["search", "player11"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert output.startswith("注意: 最終同期から80日を超えました。")
    assert "python -m er_encounter_search update" in output.splitlines()[0]
    # 検索結果は、警告のあとにいつもどおり出る
    assert "1 人見つかりました" in output


def testSearchLimit(synced_server, capsys):
    assert cli.main(["search", "player", "--limit", "3"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "3 人見つかりました" in output
    assert "上位 3 人だけを表示しています" in output


def testSearchLimitMessageOnlyWhenMoreExist(synced_server, capsys):
    # player0 に一致するのは9人。上限がちょうど9人なら、続きはないので案内を出さない
    assert cli.main(["search", "player0", "--limit", "9"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "9 人見つかりました" in output
    assert "上位" not in output

    # 上限1人で複数が該当するときは、試合の一覧を自動では出さない
    assert cli.main(["search", "player0", "--limit", "1"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "上位 1 人だけ" in output
    assert "同じだった試合" not in output


def testSearchLimitMustBePositive(synced_server, capsys):
    assert cli.main(["search", "player", "--limit", "0"]) == cli.EXIT_CONFIG_ERROR


def testSearchNotFound(synced_server, capsys):
    assert cli.main(["search", "nobody"]) == cli.EXIT_OK
    assert "見つかりませんでした" in capsys.readouterr().out


def testSearchWithoutDataDoesNotCreateDb(isolated, capsys):
    assert cli.main(["search", "player"]) == cli.EXIT_OK
    assert "先に python -m er_encounter_search sync" in capsys.readouterr().out
    assert not config_module.getDbPath().exists()


def testSearchExcludesBotsUnlessIncluded(fake_server, monkeypatch, capsys):
    rank_rows = [dict(row) for row in GAME_DETAILS[RANK_GAME_ID]]
    for row in rank_rows:
        if row["nickname"] == "Player01":
            row.update(mlbot=True, isMLBot=True, botLevel=80, preMade=0)
    fake_server.game_details[RANK_GAME_ID] = rank_rows
    assert cli.main(["sync"]) == cli.EXIT_OK
    capsys.readouterr()

    cli.main(["search", "Player01"])
    assert "見つかりませんでした(bot を除いています)" in capsys.readouterr().out

    cli.main(["search", "Player01", "--include-bots"])
    output = capsys.readouterr().out
    assert "1 人見つかりました(bot を含めています" in output
    # Player01 はチーム1(5位)の敵。bot なのでパーティは「-」
    game_line = next(line for line in output.splitlines() if "Rank" in line)
    assert game_line.split()[3:] == ["敵", game_line.split()[4], "#5", "#6", "-"]

    cli.main(["config", "--exclude-bots", "off"])
    capsys.readouterr()
    cli.main(["search", "Player01"])
    assert "1 人見つかりました(bot を含めています" in capsys.readouterr().out


def testSearchHelpShowsLegend(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["search", "--help"])
    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    # 凡例の改行と字下げが保たれている
    for line in cli.ENCOUNTER_LEGEND_LINES[1:]:
        assert line in output.splitlines()


def testGuiCommandIsListedInHelp(capsys):
    # gui は画面を開くので、ここでは help に出ることだけを確かめる(画面は test_gui_app.py)
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "gui" in capsys.readouterr().out


# ---- データの削除(delete-data) ----

# 削除の範囲を決める「今」。フィクスチャの試合は 2026-12-08〜13 なので、5日より前は 12-08 の3試合
FIXED_NOW = datetime.fromisoformat("2026-12-15T12:00:00+09:00")


@pytest.fixture
def fixed_now(monkeypatch):
    monkeypatch.setattr(cli, "nowDatetime", lambda: FIXED_NOW)
    return FIXED_NOW


def countRows(sql: str) -> int:
    conn = openTestDb()
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


# 自分以外の参加者の数
OTHERS_QUERY = (
    "SELECT COUNT(*) FROM participants p "
    "JOIN account_games a ON a.game_id = p.game_id AND a.seat != p.seat"
)


def testDeleteDataWithoutYesOnlyShowsTarget(synced_server, fixed_now, capsys):
    assert cli.main(["delete-data", "--all"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert (
        "すべての試合 20 件(参加者 延べ 43 人)を削除します。"
        "試合ごとの自分の成績も消えます。元に戻せません。" in output
    )
    assert "直近90日の試合なので、「同期」を押すと取り直せます。" in output
    assert "--yes を付けて" in output
    # 数えるだけで、何も消さない
    assert countRows("SELECT COUNT(*) FROM games") == 20
    assert countRows(OTHERS_QUERY) == 43


def testDeleteDataOlderThanDays(synced_server, fixed_now, capsys):
    rank_encounters = countRows(f"{OTHERS_QUERY} WHERE p.game_id = {RANK_GAME_ID}")
    assert cli.main(["delete-data", "--older-than-days", "5", "--yes"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    # 2026-12-10 12:00 より前は、12-08 の Rank の3試合(詳細があるのは 1003 だけ)
    assert f"試合 3 件と、その参加者 延べ {rank_encounters} 人を削除しました" in output
    assert countRows("SELECT COUNT(*) FROM games") == 17
    assert countRows(OTHERS_QUERY) == 43 - rank_encounters

    # Rank の試合だけにいた Player11 は、検索にも出ない
    assert cli.main(["search", "player11"]) == cli.EXIT_OK
    assert "見つかりませんでした" in capsys.readouterr().out
    # 検索では API を呼ばない
    assert synced_server.requests == []


def testDeleteDataNothingToDelete(synced_server, fixed_now, capsys):
    assert cli.main(["delete-data", "--older-than-days", "365"]) == cli.EXIT_OK
    assert "削除する試合はありません" in capsys.readouterr().out
    assert cli.main(["delete-data", "--older-than-days", "365", "--yes"]) == cli.EXIT_OK
    assert "削除する試合はありませんでした" in capsys.readouterr().out
    assert countRows("SELECT COUNT(*) FROM games") == 20


def testUpdateSkipsDeletedGamesButSyncRestoresThem(synced_server, fixed_now, monkeypatch, capsys):
    assert cli.main(["delete-data", "--all", "--yes"]) == cli.EXIT_OK
    capsys.readouterr()
    monkeypatch.setenv("ER_API_KEY", SECRET)

    # 最新の情報を取得: 削除した試合は取り直さない(1ページ目がすべて削除した範囲なので止まる)
    assert cli.main(["update"]) == cli.EXIT_OK
    capsys.readouterr()
    assert countRows("SELECT COUNT(*) FROM games") == 0
    assert synced_server.countRequests("/v1/user/games/uid/") == 1
    assert synced_server.countRequests("/v1/games/") == 0

    # 同期: 直近90日分を読み直して、削除した試合と参加者を取り直す
    synced_server.requests.clear()
    assert cli.main(["sync"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "削除した範囲の試合 20 件を取り直しました(新規に含みます)" in output
    assert countRows("SELECT COUNT(*) FROM games") == 20
    assert countRows(OTHERS_QUERY) == 43
    assert synced_server.countRequests("/v1/user/games/uid/") == 2
    assert countRows("SELECT COUNT(deleted_before) FROM accounts") == 0


def testDeleteDataRefusesWhileSyncing(synced_server, fixed_now, capsys):
    with acquireSyncLock(configuredDbPath()):
        assert cli.main(["delete-data", "--all", "--yes"]) == cli.EXIT_SYNC_LOCKED
    assert SYNC_LOCKED_MESSAGE in capsys.readouterr().err
    assert countRows("SELECT COUNT(*) FROM games") == 20
    # 終わったらロックを外している
    assert cli.main(["delete-data", "--all", "--yes"]) == cli.EXIT_OK
    acquireSyncLock(configuredDbPath()).release()


def testDeleteDataRejectsZeroDays(synced_server, capsys):
    assert cli.main(["delete-data", "--older-than-days", "0", "--yes"]) == cli.EXIT_CONFIG_ERROR
    assert "1以上の整数" in capsys.readouterr().err
    assert countRows("SELECT COUNT(*) FROM games") == 20


@pytest.mark.parametrize(
    "args", [[], ["--yes"], ["--all", "--older-than-days", "5"], ["--older-than-days", "x"]]
)
def testDeleteDataNeedsExactlyOneRange(isolated, capsys, args):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["delete-data", *args])
    assert exc_info.value.code == 2


def testDeleteDataWithoutDbDoesNotCreateIt(isolated, capsys):
    assert cli.main(["delete-data", "--all", "--yes"]) == cli.EXIT_OK
    assert "削除するデータがありません" in capsys.readouterr().out
    assert not configuredDbPath().exists()


def testUpdateFillsOwnStatsOfExistingGames(fake_server, capsys):
    assert cli.main(["sync"]) == cli.EXIT_OK
    assert "成績を埋めた" not in capsys.readouterr().out
    # 成績を保存する前の版で同期した DB と同じ状態にする
    conn = openTestDb()
    try:
        with db.transaction(conn):
            conn.execute("DELETE FROM account_game_stats")
            account_repo.setAccountValue(conn, "list_read_version", None, account_id=ACCOUNT_ID)
    finally:
        conn.close()
    fake_server.requests.clear()

    assert cli.main(["update"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    # 成績を埋めるために、一覧を最後まで(2ページ)読む
    assert fake_server.countRequests("/v1/user/games/uid/") == 2
    assert "(試合 10 件、新規 0 件、成績を埋めた試合 10 件)" in output
    assert "すでにある試合 20 件に、自分の成績を埋めました" in output


def testSyncReportsUnreadableRows(fake_server, capsys):
    rows = fake_server.games_by_nickname[MY_NICKNAME]
    rows[4] = {key: value for key, value in rows[4].items() if key != "teamNumber"}
    detail = [dict(row) for row in fake_server.game_details[1003]]
    next(row for row in detail if row["nickname"] == "Player01")["nickname"] = ""
    fake_server.game_details[1003] = detail

    assert cli.main(["sync"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "自分の試合一覧: 新規 19 件" in output
    assert "  試合 1 件は、応答の形が想定外で読めませんでした" in output
    assert "  参加者 延べ 1 人は、応答の形が想定外で読めませんでした" in output


# ---- 設定の不正な項目とログ(PLAN_REFACTORING.md の R2) ----


def readLog() -> str:
    return (config_module.getDataDir() / LOG_FILE_NAME).read_text(encoding="utf-8")


def testInvalidItemIsReportedAndCommandContinues(fake_server, capsys):
    config_path = config_module.getConfigPath()
    config_path.write_text(
        json.dumps({"my_nickname": MY_NICKNAME, "target_modes": "all"}), encoding="utf-8"
    )
    assert cli.main(["update"]) == cli.EXIT_OK
    assert "注意: 設定ファイルの target_modes は、整数の配列に" in capsys.readouterr().err


def testConfigSetsEveryOption(isolated, capsys):
    options = ["--rate-per-sec", "0.5", "--exclude-bots", "off", "--write-log", "off"]
    assert cli.main(["config", *options]) == cli.EXIT_OK
    config = config_module.loadConfig(config_module.getConfigPath())
    assert (config.rate_per_sec, config.exclude_bots, config.write_log) == (0.5, False, False)
    for value in ("0", "abc", "nan"):
        assert cli.main(["config", "--rate-per-sec", value]) == cli.EXIT_CONFIG_ERROR
        assert "rate_per_sec は正の数にしてください" in capsys.readouterr().err
    assert config_module.loadConfig(config_module.getConfigPath()).rate_per_sec == 0.5


def testSyncIsLoggedWithoutPrivateTexts(fake_server, isolated):
    assert cli.main(["sync"]) == cli.EXIT_OK
    text = readLog()
    assert "起動しました: CLI sync(ソース)" in text
    assert "同期を終えました" in text
    assert [
        value for value in privateTexts(fake_server, SECRET, str(isolated)) if value in text
    ] == []


def testUnknownNicknameIsLoggedWithoutTheName(fake_server, capsys):
    cli.main(["account", "--rename", MY_NICKNAME, "SecretNickname"])
    assert cli.main(["sync"]) == cli.EXIT_API_ERROR
    assert "SecretNickname" in capsys.readouterr().err
    text = readLog()
    assert "MyNicknameNotFoundError" in text
    assert "SecretNickname" not in text


def testUnexpectedErrorIsLoggedAndStillRaised(fake_server, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("SecretPlayerName")

    monkeypatch.setattr(cli, "syncAll", broken)
    with pytest.raises(RuntimeError):
        cli.main(["sync"])
    text = readLog()
    assert "想定外のエラーで止まりました" in text
    assert "SecretPlayerName" not in text


def testSearchAndConfigDoNotWriteLog(fake_server, capsys):
    cli.main(["search", "player"])
    cli.main(["config"])
    assert not (config_module.getDataDir() / LOG_FILE_NAME).exists()


def testLogCanBeTurnedOff(fake_server):
    cli.main(["config", "--write-log", "off"])
    assert cli.main(["update"]) == cli.EXIT_OK
    assert not (config_module.getDataDir() / LOG_FILE_NAME).exists()


def testNewerDbIsExplainedWithoutTraceback(fake_server, capsys):
    conn = openTestDb()
    conn.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
    conn.close()
    assert cli.main(["search", "player"]) == cli.EXIT_CONFIG_ERROR
    assert "より新しいため開けません" in capsys.readouterr().err


# ---- 自分のアカウント ----


def testAccountCommandAddsRenamesAndLists(isolated, capsys):
    assert cli.main(["account"]) == cli.EXIT_OK
    assert "自分のアカウントがありません" in capsys.readouterr().out
    assert cli.main(["account", "--add", "MyPlayer"]) == cli.EXIT_OK
    assert cli.main(["account", "--add", "MySub"]) == cli.EXIT_OK
    assert cli.main(["account", "--rename", "MySub", "NewSub"]) == cli.EXIT_OK
    capsys.readouterr()
    cli.main(["account"])
    lines = capsys.readouterr().out.splitlines()
    assert [line.split() for line in lines if "My" in line or "Sub" in line] == [
        ["MyPlayer", "0", "まだ"],
        ["NewSub", "0", "まだ"],
    ]


@pytest.mark.parametrize(
    "args, message",
    [
        (["--add", "MyPlayer"], "もう一覧にあります"),
        (["--rename", "Nobody", "New"], "「Nobody」は一覧にありません"),
        (["--remove", "Nobody"], "「Nobody」は一覧にありません"),
        (["--remove", "Nobody", "--yes"], "「Nobody」は一覧にありません"),
    ],
)
def testAccountCommandExplainsMistakes(isolated, capsys, args, message):
    cli.main(["account", "--add", "MyPlayer"])
    assert cli.main(["account", *args]) == cli.EXIT_CONFIG_ERROR
    assert message in capsys.readouterr().err


def testAccountRemoveNeedsYes(synced_server, capsys):
    capsys.readouterr()
    assert cli.main(["account", "--remove", MY_NICKNAME]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "その試合 20 件を削除します" in output
    assert "--yes" in output
    with acquireSyncLock(configuredDbPath()):
        assert cli.main(["account", "--remove", MY_NICKNAME, "--yes"]) == cli.EXIT_SYNC_LOCKED
    assert cli.main(["account", "--remove", MY_NICKNAME, "--yes"]) == cli.EXIT_OK
    assert "その試合 20 件を削除しました" in capsys.readouterr().out
    conn = openTestDb()
    assert participant_repo.countEncounters(conn) == 0
    conn.close()


@pytest.mark.parametrize("command", ["sync-my-games", "update", "sync"])
def testMissingAccountIsReportedAndTheRestIsSynced(fake_server, capsys, command):
    cli.main(["account", "--add", "GonePlayer"])
    assert cli.main([command]) == cli.EXIT_API_ERROR
    output = capsys.readouterr().out
    assert "MyPlayer(1 / 2)" in output and "GonePlayer(2 / 2)" in output
    assert "「GonePlayer」が見つかりません" in output
    conn = openTestDb()
    assert game_repo.countMyGames(conn, account_id=ACCOUNT_ID) == 20
    conn.close()


def testSearchShowsTheAccountOnlyWithTwoAccounts(synced_server, capsys):
    capsys.readouterr()
    cli.main(["search", "player11"])
    assert "アカウント" not in capsys.readouterr().out
    cli.main(["account", "--add", "MySub"])
    capsys.readouterr()
    cli.main(["search", "player11"])
    output = capsys.readouterr().out
    assert "アカウント" in output and MY_NICKNAME in output
