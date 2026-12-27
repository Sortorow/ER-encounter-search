"""core/sync_all.py(CLI と GUI で共通の同期の手順)のテスト。実際の API は呼ばない。"""

import pytest

from er_encounter_search.api.client import TransportResponse
from er_encounter_search.api.errors import (
    ApiAuthError,
    ApiError,
    ApiRateLimitError,
    ApiResponseError,
)
from er_encounter_search.config import ApiKeyNotFoundError, ConfigError
from er_encounter_search.core.accounts import listNamedAccounts
from er_encounter_search.core.encounter_sync import EncounterProgress, EncounterSyncResult
from er_encounter_search.core.game_names import NAMES_UNCHANGED, NAMES_UPDATED
from er_encounter_search.core.my_games_sync import (
    MyGamesProgress,
    MyGamesSyncResult,
    MyNicknameNotFoundError,
)
from er_encounter_search.core.rank_records import RankOutcome
from er_encounter_search.core.sync_all import (
    AccountSyncStarted,
    GameNamesOutcome,
    SyncStepStarted,
    describeSyncError,
    describeUnreadable,
    syncAll,
)
from er_encounter_search.store import db, name_repo, participant_repo
from fakes import (
    FIXTURE_MY_NICKNAME,
    L10N_URL_V1,
    SAMPLE_NAME_COUNTS_TEXT,
    TEST_API_KEY,
    FakeDownloadServer,
    loadL10nSample,
    makeClient,
    makeFixtureServer,
)
from game_data import useAccount

# tests/fixtures/l10n_sample.txt から取り出せる名前の件数
SAMPLE_COUNTS = {
    name_repo.KIND_CHARACTER: 11,
    name_repo.KIND_ITEM: 1,
    name_repo.KIND_TRAIT: 0,
    name_repo.KIND_SKILL: 2,  # テスト用に足した偽の行
    name_repo.KIND_MASTERY: 0,
    name_repo.KIND_TACTICAL: 2,  # 偽の表と偽のスキルの名前から求めたもの
}


@pytest.fixture
def conn():
    connection = db.openDb(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def server():
    return makeFixtureServer()


@pytest.fixture
def downloads():
    return FakeDownloadServer({L10N_URL_V1: loadL10nSample()})


def runSync(server, conn, downloads, **kwargs):
    """syncAll を実行し、(結果, 通知された値の一覧) を返す。"""
    events = []
    on_event = kwargs.pop("on_event", events.append)
    if not listNamedAccounts(conn):
        useAccount(conn, FIXTURE_MY_NICKNAME)
    result = syncAll(
        makeClient(server),
        conn,
        target_modes=[2, 3],
        full=kwargs.pop("full", False),
        session_factory=lambda: downloads,
        on_event=on_event,
        **kwargs,
    )
    return result, events


def testRunsThreeStepsInOrder(server, conn, downloads):
    result, events = runSync(server, conn, downloads)

    kinds = [type(event) for event in events]
    # 手順1(キャラクター名) → 手順2(一覧、2ページ、順位) → 手順3(詳細、19件)
    assert kinds == [
        SyncStepStarted,
        GameNamesOutcome,
        SyncStepStarted,
        AccountSyncStarted,
        MyGamesProgress,
        MyGamesProgress,
        MyGamesSyncResult,
        RankOutcome,
        SyncStepStarted,
        *([EncounterProgress] * 19),
        EncounterSyncResult,
    ]
    steps = [event for event in events if isinstance(event, SyncStepStarted)]
    assert [(step.index, step.total) for step in steps] == [(1, 3), (2, 3), (3, 3)]
    assert steps[2].title == "試合詳細を取得します(対象モード: [2, 3])"

    assert result.cancelled is False
    assert result.names == GameNamesOutcome(NAMES_UPDATED, SAMPLE_COUNTS)
    assert [name for name, _games in result.my_games] == [FIXTURE_MY_NICKNAME]
    assert len(result.my_games[0][1].new_game_ids) == 20
    assert (result.encounters.completed, result.encounters.failed) == (2, 17)
    assert participant_repo.countEncounters(conn) == 43
    assert name_repo.countCharacterNames(conn) == 11
    # 結果は、通知した値と同じもの
    assert events[1] is result.names
    assert events[-1] is result.encounters


@pytest.mark.parametrize(
    ("full", "title", "pages"),
    [
        (False, "自分の試合一覧の、新しい分を取得します", 1),
        (True, "自分の試合一覧を、直近90日分すべて読み直します", 2),
    ],
)
def testFullChoosesHowToReadMyGames(server, conn, downloads, full, title, pages):
    runSync(server, conn, downloads)
    server.requests.clear()
    _, events = runSync(server, conn, downloads, full=full)

    steps = [event for event in events if isinstance(event, SyncStepStarted)]
    assert steps[1].title == title
    # 2回目: 差分は1ページ目(全部保存済み)で止まる。全体は最後(2ページ)まで読む
    assert server.countRequests("/v1/user/games/uid/") == pages


def testSecondSyncDoesNotDownloadNamesAgain(server, conn, downloads):
    runSync(server, conn, downloads)
    result, _ = runSync(server, conn, downloads)
    assert result.names == GameNamesOutcome(NAMES_UNCHANGED, SAMPLE_COUNTS)
    assert result.names.describe() == (f"名前: 変更なし({SAMPLE_NAME_COUNTS_TEXT})")
    assert len(downloads.calls) == 1


def testCharacterNamesFailureWarnsAndContinues(server, conn, downloads):
    downloads.files.clear()  # ダウンロード先が 404 を返す
    result, _ = runSync(server, conn, downloads)

    assert result.names.ok is False
    assert result.names.counts[name_repo.KIND_CHARACTER] == 0
    assert "HTTP 404" in result.names.error
    assert result.names.describe().endswith("検索では番号で表示します")
    # 名前がなくても、参加者は保存する
    assert result.encounters.completed == 2
    assert participant_repo.countEncounters(conn) == 43


def testCharacterNamesFailureKeepsSavedNames(server, conn, downloads):
    runSync(server, conn, downloads)
    server.l10n_paths["Japanese"] = "https://cdn.example.invalid/l10n/new.txt"  # 404
    result, _ = runSync(server, conn, downloads)
    assert result.names.counts == SAMPLE_COUNTS
    assert result.names.describe().endswith("保存済みの名前を使います")


def testTacticalNamesFailureWarnsButKeepsOtherNames(server, conn, downloads):
    server.game_data.clear()  # 戦術スキルの表がない
    result, _ = runSync(server, conn, downloads)

    # 名前の手順は失敗ではない(ほかの名前は更新した)が、知らせることがある
    assert result.names.ok is True
    assert result.names.has_warning is True
    assert result.names.status == NAMES_UPDATED
    assert result.names.describe() == (
        "名前: 更新しました(キャラ 11 件、アイテム 1 件、特性 0 件、スキル 2 件、熟練度 0 件、"
        f"戦術スキル 0 件)。戦術スキルの名前は更新できませんでした({result.names.tactical_error})。"
        "次の同期で取り直します"
    )
    assert name_repo.countCharacterNames(conn) == 11
    assert result.encounters.completed == 2

    # 次の同期では表だけを取り直す(言語データはダウンロードし直さない)
    server.game_data.update(makeFixtureServer().game_data)
    result, _ = runSync(server, conn, downloads)
    assert result.names == GameNamesOutcome(NAMES_UPDATED, SAMPLE_COUNTS)
    assert result.names.has_warning is False
    assert len(downloads.calls) == 1


def testAuthErrorAtCharacterNamesStops(server, conn, downloads):
    # 最初のリクエスト(言語データの URL)で 403。この先も失敗するので、警告ではなく止める
    server.overrides[1] = TransportResponse(403, "")
    with pytest.raises(ApiAuthError):
        runSync(server, conn, downloads)
    assert server.countRequests("/v1/user/") == 0


def testRateLimitAtCharacterNamesStops(server, conn, downloads):
    for attempt in range(1, 5):  # 最初の1回と再試行3回がすべて 429
        server.overrides[attempt] = TransportResponse(429, "")
    with pytest.raises(ApiRateLimitError):
        runSync(server, conn, downloads)
    assert server.countRequests("/v1/user/") == 0


def testNicknameNotFoundStopsAfterNames(server, conn, downloads):
    useAccount(conn, "Nobody")
    with pytest.raises(MyNicknameNotFoundError):
        runSync(server, conn, downloads)
    # 名前の手順は終わっている
    assert name_repo.countCharacterNames(conn) == 11


def testCancelBeforeStartMakesNoRequests(server, conn, downloads):
    result, events = runSync(server, conn, downloads, should_cancel=lambda: True)
    assert result.cancelled is True
    assert (result.names, result.my_games, result.encounters) == (None, (), None)
    assert events == []
    assert server.requests == []


def testCancelDuringMyGamesSkipsDetails(server, conn, downloads):
    cancelled = []
    events = []

    def onEvent(event):
        events.append(event)
        if isinstance(event, MyGamesProgress):
            cancelled.append(True)

    result, _ = runSync(
        server, conn, downloads, should_cancel=lambda: bool(cancelled), on_event=onEvent
    )
    assert result.cancelled is True
    # 1ページ目の後で止まり、2ページ目と試合詳細は取得しない
    [(_nickname, games)] = result.my_games
    assert games.cancelled is True
    assert games.pages_read == 1
    assert result.encounters is None
    assert server.countRequests("/v1/games/") == 0
    assert not any(isinstance(event, SyncStepStarted) and event.index == 3 for event in events)


def testCancelDuringEncountersStopsBetweenGames(server, conn, downloads):
    cancelled = []

    def onEvent(event):
        if isinstance(event, EncounterProgress):
            cancelled.append(True)

    result, _ = runSync(
        server, conn, downloads, should_cancel=lambda: bool(cancelled), on_event=onEvent
    )
    assert result.cancelled is True
    assert result.encounters.cancelled is True
    # 1試合を処理した後で止まる。続きは次の同期で取得する
    assert len(server.requestedGameIds()) == 1


def testEventsDoNotContainApiKey(server, conn, downloads):
    result, events = runSync(server, conn, downloads)
    assert TEST_API_KEY not in repr(events)
    assert TEST_API_KEY not in repr(result)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConfigError("設定が変"), "設定が変"),
        (ApiKeyNotFoundError("APIキーが見つかりません"), "APIキーが見つかりません"),
        (
            MyNicknameNotFoundError("Me"),
            "ニックネーム 'Me' が見つかりません。ニックネームが変わっていないか確認してください"
            "(メンテナンス中の可能性もあります)",
        ),
        (ApiAuthError("403"), "認証エラー: 403"),
        (ApiRateLimitError("429"), "レート制限: 429。時間をおいて再実行してください"),
        (ApiError("通信エラー"), "API エラー: 通信エラー。保存済みの分は残っています"),
        (ApiResponseError("形が違う"), "API エラー: 形が違う。保存済みの分は残っています"),
        (RuntimeError("boom"), "予期しないエラー(RuntimeError): boom"),
    ],
)
def testDescribeSyncError(error, expected):
    assert describeSyncError(error) == expected


@pytest.mark.parametrize(
    ("games", "participants", "expected"),
    [
        (0, 0, None),
        (2, 0, "試合 2 件は、応答の形"),
        (0, 3, "参加者 延べ 3 人は、応答の形"),
        (2, 3, "試合 2 件と、参加者 延べ 3 人は、応答の形"),
    ],
)
def testDescribeUnreadable(games, participants, expected):
    message = describeUnreadable(games, participants)
    assert message is None if expected is None else message.startswith(expected)


def testFullSyncFetchesGivenUpGamesAgain(server, conn, downloads):
    for _ in range(3):
        runSync(server, conn, downloads)
    result, _events = runSync(server, conn, downloads)
    assert result.encounters.total == 0  # 詳細がない17件は、3回失敗してあきらめている
    result, _events = runSync(server, conn, downloads, full=True)
    assert result.encounters.total == 17
