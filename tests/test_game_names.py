"""名前の辞書(A6、PLAN_STATS.md 4.4節)のテスト。実際の API もダウンロードも使わない。"""

import codecs

import pytest
import requests

from er_encounter_search.api.errors import ApiAuthError, ApiError
from er_encounter_search.core import game_names as cn
from er_encounter_search.store import db, meta_repo, name_repo
from fakes import (
    FAKE_L10N_SKILL_NAMES,
    FAKE_TACTICAL_NAMES,
    L10N_URL_V1,
    L10N_URL_V2,
    TEST_API_KEY,
    FakeDownloadResponse,
    FakeDownloadServer,
    FakeErServer,
    jsonResponse,
    loadL10nSample,
    makeClient,
)

# tests/fixtures/l10n_sample.txt に入っているキャラクター名
SAMPLE_NAMES = {
    0: "テストキャラ0",
    1: "テストキャラ1",
    11: "テストキャラ11",
    18: "テストキャラ18",
    19: "テストキャラ19",
    30: "TestChara30",
    31: "テストキャラ31",
    88: "テストキャラ88",
    92: "テストキャラ92",
    9998: "Dr. テスト1",
    9999: "Dr. テスト2",
}
# tests/fixtures/l10n_sample.txt に入っているアイテム名
SAMPLE_ITEMS = {101101: "テスト武器"}
SAMPLE_COUNTS = {
    name_repo.KIND_CHARACTER: len(SAMPLE_NAMES),
    name_repo.KIND_ITEM: len(SAMPLE_ITEMS),
    name_repo.KIND_TRAIT: 0,
    name_repo.KIND_SKILL: len(FAKE_L10N_SKILL_NAMES),
    name_repo.KIND_MASTERY: 0,
    name_repo.KIND_TACTICAL: len(FAKE_TACTICAL_NAMES),
}
TACTICAL_REQUESTS = [
    "https://open-api.bser.io/v2/data/TacticalSkillSetGroup",
    "https://open-api.bser.io/v2/data/TacticalSkillSet",
]


def testParseSample():
    # 番号のない `Character/Name┃テスト見出し`、ほかのキー、最後の `--xxxxxxxxxx--` は対象外。
    # スキルの名前は、テスト用に足した偽の行。戦術スキルは言語データだけでは決まらないので入れない
    names = cn.parseGameNames(loadL10nSample().decode("utf-8"))
    assert names == {
        name_repo.KIND_CHARACTER: SAMPLE_NAMES,
        name_repo.KIND_ITEM: SAMPLE_ITEMS,
        name_repo.KIND_TRAIT: {},
        name_repo.KIND_SKILL: FAKE_L10N_SKILL_NAMES,
        name_repo.KIND_MASTERY: {},
    }


def testParseEdgeCases():
    text = "\n".join(
        [
            "Character/Name/2┃アヤ",
            "Character/Name/2┃アヤ(新)",  # 同じ番号は後の行を使う
            "Character/Name/3┃ フィオラ ",  # 前後の空白は取り除く
            " Character/Name/4 ┃マグヌス",  # キーの前後の空白も許す
            "Character/Name/５┃全角の番号",  # 全角数字は番号とみなさない
            "Character/Name/6┃",  # 空の名前は使わない
            "Character/Name/7/Sub┃番号のあとに続きがある",
            "Character/Name/8┃値の中の┃は残す",
            "区切りのない行",
            "",
        ]
    )
    assert cn.parseGameNames(text)[name_repo.KIND_CHARACTER] == {
        2: "アヤ(新)",
        3: "フィオラ",
        4: "マグヌス",
        8: "値の中の┃は残す",
    }


def testParseNamesOfEachKind():
    # 名前はすべて偽の値。説明や効果などの行(Item/Help、Skill/Group/Desc など)は使わない
    text = "\n".join(
        [
            "Character/Name/1┃キャラA",
            "Item/Name/101101┃道具A",
            "Item/Help/101101┃道具Aの説明",
            "Item/Name/202202┃道具B",
            "Trait/Name/7000001┃特性A",
            "Trait/Tooltip/7000001┃特性Aの説明",
            "Skill/Group/Name/1001100┃スキルA",
            "Skill/Group/Desc/1001100┃スキルAの説明",
            "Skill/LobbyDesc/1001100┃スキルAのロビーの説明",
            "Skill/Group/Name/3006000┃武器スキルA",
            "Skill/Name/1001100┃形の違うキー",
            "MasteryType/Glove┃武器A",
            "MasteryType/Glove/Desc┃武器Aの説明",
            "MasteryType/Craft┃熟練度A",
            "MasteryType/Unknown┃表にない熟練度",
            "MasteryType/12┃番号のキー",
            "WeaponType/Glove┃武器の種類の名前(使わない)",
        ]
    )
    assert cn.parseGameNames(text) == {
        name_repo.KIND_CHARACTER: {1: "キャラA"},
        name_repo.KIND_ITEM: {101101: "道具A", 202202: "道具B"},
        name_repo.KIND_TRAIT: {7000001: "特性A"},
        name_repo.KIND_SKILL: {1001100: "スキルA", 3006000: "武器スキルA"},
        name_repo.KIND_MASTERY: {1: "武器A", 101: "熟練度A"},
    }


def testDownloadSendsNoHeadersAndReadsChunks():
    server = FakeDownloadServer({L10N_URL_V1: loadL10nSample()})
    text = cn.downloadL10nText(L10N_URL_V1, server)
    assert cn.parseGameNames(text)[name_repo.KIND_CHARACTER] == SAMPLE_NAMES
    url, kwargs = server.calls[0]
    assert url == L10N_URL_V1
    # APIキーを含むヘッダーは渡さない
    assert "headers" not in kwargs
    assert kwargs["stream"] is True
    assert server.responses[0].closed


def testDownloadRemovesBom():
    server = FakeDownloadServer({L10N_URL_V1: codecs.BOM_UTF8 + "Character/Name/1┃A".encode()})
    assert cn.downloadL10nText(L10N_URL_V1, server) == "Character/Name/1┃A"


@pytest.mark.parametrize(
    "url", ["http://cdn.example.invalid/l10n.txt", "file:///C:/l10n.txt", "l10n.txt"]
)
def testDownloadRefusesNonHttps(url):
    server = FakeDownloadServer({url: b"x"})
    with pytest.raises(cn.GameNamesError):
        cn.downloadL10nText(url, server)
    assert server.calls == []


def testDownloadFailsOnHttpError():
    server = FakeDownloadServer({})
    with pytest.raises(cn.GameNamesError, match="HTTP 404"):
        cn.downloadL10nText(L10N_URL_V1, server)
    assert server.responses[0].closed


def testDownloadStopsAtMaxBytes():
    server = FakeDownloadServer({L10N_URL_V1: b"0123456789" * 3})
    with pytest.raises(cn.GameNamesError):
        cn.downloadL10nText(L10N_URL_V1, server, max_bytes=20)
    assert server.responses[0].closed


def testDownloadFailsOnInvalidUtf8():
    server = FakeDownloadServer({L10N_URL_V1: b"\xff\xfe\xfd"})
    with pytest.raises(cn.GameNamesError, match="UTF-8"):
        cn.downloadL10nText(L10N_URL_V1, server)


class RaisingSession:
    def get(self, url, **kwargs):
        raise requests.ConnectionError(f"failed to connect {url}")


class RaisingWhileReadingResponse(FakeDownloadResponse):
    def iter_content(self, chunk_size):
        yield b"abc"
        raise requests.ConnectionError("reset")


class RaisingWhileReadingSession:
    def __init__(self):
        self.response = RaisingWhileReadingResponse(200, b"")

    def get(self, url, **kwargs):
        return self.response


def testDownloadWrapsNetworkErrors():
    with pytest.raises(cn.GameNamesError, match="ConnectionError"):
        cn.downloadL10nText(L10N_URL_V1, RaisingSession())

    session = RaisingWhileReadingSession()
    with pytest.raises(cn.GameNamesError, match="ConnectionError"):
        cn.downloadL10nText(L10N_URL_V1, session)
    assert session.response.closed


@pytest.fixture
def setup():
    """偽の API サーバー、偽のダウンロード先、空の DB。"""
    api = FakeErServer({})
    downloads = FakeDownloadServer({L10N_URL_V1: loadL10nSample()})
    conn = db.openDb(":memory:")
    yield api, downloads, conn
    conn.close()


def refresh(api, downloads, conn):
    return cn.refreshGameNames(makeClient(api), conn, session_factory=lambda: downloads)


def testRefreshFirstTimeDownloadsAndStores(setup):
    api, downloads, conn = setup
    result = refresh(api, downloads, conn)
    assert result == cn.GameNamesResult(cn.NAMES_UPDATED, SAMPLE_COUNTS)
    assert name_repo.loadCharacterNames(conn) == SAMPLE_NAMES
    assert name_repo.loadGameNames(conn, name_repo.KIND_ITEM) == SAMPLE_ITEMS
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == L10N_URL_V1
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_NAMES_VERSION) == str(cn.NAMES_VERSION)
    assert name_repo.loadGameNames(conn, name_repo.KIND_TACTICAL) == FAKE_TACTICAL_NAMES
    assert meta_repo.getMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING) is None
    # API は、言語データの URL(言語は Japanese)と、戦術スキルの表2つ。ダウンロードは1回
    assert api.requests == ["https://open-api.bser.io/v1/l10n/Japanese", *TACTICAL_REQUESTS]
    assert len(downloads.calls) == 1


def testRefreshWithSameUrlSkipsDownload(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    result = refresh(api, downloads, conn)
    assert result == cn.GameNamesResult(cn.NAMES_UNCHANGED, SAMPLE_COUNTS)
    # URL を知るための API は毎回呼ぶが、ダウンロードと戦術スキルの表の取得はしない
    assert api.countRequests("/v1/l10n/") == 2
    assert api.countRequests("/v2/data/") == 2
    assert len(downloads.calls) == 1


def testRefreshWithNewUrlReplacesNames(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    api.l10n_paths["Japanese"] = L10N_URL_V2
    downloads.files[L10N_URL_V2] = (
        "Character/Name/1┃ジャッキー\r\nCharacter/Name/93┃新キャラ".encode()
    )
    result = refresh(api, downloads, conn)
    assert result.status == cn.NAMES_UPDATED
    assert result.counts[name_repo.KIND_CHARACTER] == 2
    assert result.counts[name_repo.KIND_ITEM] == 0
    # 古い名前は残さない
    assert name_repo.loadCharacterNames(conn) == {1: "ジャッキー", 93: "新キャラ"}
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == L10N_URL_V2


def testRefreshKeepsExistingNamesWhenNewDataHasNone(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    api.l10n_paths["Japanese"] = L10N_URL_V2
    downloads.files[L10N_URL_V2] = b"Item/Name/1\xe2\x94\x83x"
    with pytest.raises(cn.GameNamesError):
        refresh(api, downloads, conn)
    assert name_repo.loadCharacterNames(conn) == SAMPLE_NAMES
    # URL も更新しない(次回また取り直す)
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == L10N_URL_V1


def testRefreshKeepsExistingNamesWhenDownloadFails(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    api.l10n_paths["Japanese"] = L10N_URL_V2  # ダウンロード先にないので 404
    with pytest.raises(cn.GameNamesError):
        refresh(api, downloads, conn)
    assert name_repo.loadCharacterNames(conn) == SAMPLE_NAMES
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == L10N_URL_V1


def testRefreshDownloadsWhenNamesAreMissingEvenIfUrlIsSame(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    conn.execute("DELETE FROM game_names WHERE kind = 'character'")
    assert refresh(api, downloads, conn).status == cn.NAMES_UPDATED
    assert len(downloads.calls) == 2


def testRefreshDownloadsWhenNameKindsChangedEvenIfUrlIsSame(setup, monkeypatch):
    # 取り出す名前の種類を足した版(NAMES_VERSION を上げた版)では、URL が同じでも取り直す。
    # 名前の辞書を広げる前の DB(版の記録がない)も同じ
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    monkeypatch.setattr(cn, "NAMES_VERSION", cn.NAMES_VERSION + 1)
    assert refresh(api, downloads, conn).status == cn.NAMES_UPDATED
    assert len(downloads.calls) == 2
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_NAMES_VERSION) == str(cn.NAMES_VERSION)

    meta_repo.deleteMeta(conn, meta_repo.META_L10N_NAMES_VERSION)
    assert refresh(api, downloads, conn).status == cn.NAMES_UPDATED
    assert len(downloads.calls) == 3
    assert refresh(api, downloads, conn).status == cn.NAMES_UNCHANGED
    assert len(downloads.calls) == 3


def testDescribeCounts():
    counts = {
        name_repo.KIND_CHARACTER: 3,
        name_repo.KIND_ITEM: 10,
        name_repo.KIND_SKILL: 5,
        name_repo.KIND_MASTERY: 2,
    }
    assert cn.describeCounts(counts) == (
        "キャラ 3 件、アイテム 10 件、特性 0 件、スキル 5 件、熟練度 2 件、戦術スキル 0 件"
    )


# ---- 戦術スキルの切り離し(PLAN_STATS.md 4.4節) ----


def testTacticalFailureKeepsOtherNamesAndRetriesOnlyTables(setup):
    api, downloads, conn = setup
    api.game_data.clear()  # 表がない(本文の code 404)
    result = refresh(api, downloads, conn)
    # ほかの名前は保存し、戦術スキルの失敗だけを知らせる
    assert result.status == cn.NAMES_UPDATED
    assert result.tactical_error is not None
    assert result.counts[name_repo.KIND_TACTICAL] == 0
    assert name_repo.loadCharacterNames(conn) == SAMPLE_NAMES
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == L10N_URL_V1
    assert meta_repo.getMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING) == "1"

    # まだ表がない: ダウンロードはせず、表だけを取り直して、また失敗を知らせる
    result = refresh(api, downloads, conn)
    assert result == cn.GameNamesResult(
        cn.NAMES_UNCHANGED, {**SAMPLE_COUNTS, name_repo.KIND_TACTICAL: 0}, result.tactical_error
    )
    assert result.tactical_error is not None
    assert len(downloads.calls) == 1

    # 表が戻った: 保存済みのスキルの名前から求める(ダウンロードはしない)
    api.game_data.update(FakeErServer({}).game_data)
    before = len(api.requests)
    result = refresh(api, downloads, conn)
    assert result == cn.GameNamesResult(cn.NAMES_UPDATED, SAMPLE_COUNTS)
    assert api.requests[before:] == [
        "https://open-api.bser.io/v1/l10n/Japanese",
        *TACTICAL_REQUESTS,
    ]
    assert len(downloads.calls) == 1
    assert name_repo.loadGameNames(conn, name_repo.KIND_TACTICAL) == FAKE_TACTICAL_NAMES
    assert meta_repo.getMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING) is None

    # 埋まった後は、今までどおり表を取得しない(表がないときは、1つ目の表で止まっていた)
    assert refresh(api, downloads, conn).status == cn.NAMES_UNCHANGED
    assert api.countRequests("/v2/data/") == 1 + 1 + 2


def testTacticalFailureAfterGameUpdateKeepsPreviousTacticalNames(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    # ゲームの更新で言語データが変わり、表の形も変わった(列の名前が違う)
    api.l10n_paths["Japanese"] = L10N_URL_V2
    downloads.files[L10N_URL_V2] = "Character/Name/1┃ジャッキー".encode()
    api.game_data["TacticalSkillSetGroup"] = [{"groupId": 10, "start": 11}]
    result = refresh(api, downloads, conn)
    assert result.status == cn.NAMES_UPDATED
    assert "1件も" in result.tactical_error
    # ほかの名前は新しくなり、戦術スキルは前の名前が残る
    assert name_repo.loadCharacterNames(conn) == {1: "ジャッキー"}
    assert name_repo.loadGameNames(conn, name_repo.KIND_TACTICAL) == FAKE_TACTICAL_NAMES
    assert result.counts[name_repo.KIND_TACTICAL] == len(FAKE_TACTICAL_NAMES)
    assert meta_repo.getMeta(conn, meta_repo.META_L10N_PATH) == L10N_URL_V2
    assert meta_repo.getMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING) == "1"


def testAuthErrorOnTacticalTablesSavesOtherNamesThenRaises(setup):
    api, downloads, conn = setup
    # 2回目のリクエスト(戦術スキルの1つ目の表)だけ、認証エラー
    api.overrides[2] = jsonResponse({"code": 403, "message": "Forbidden"}, status_code=403)
    with pytest.raises(ApiAuthError):
        refresh(api, downloads, conn)
    # このあとの同期も失敗するので止めるが、ほかの名前は保存してある
    assert name_repo.loadCharacterNames(conn) == SAMPLE_NAMES
    assert meta_repo.getMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING) == "1"

    # 取り直しのときの認証エラーも、そのまま送出する
    api.overrides[len(api.requests) + 2] = jsonResponse(
        {"code": 403, "message": "Forbidden"}, status_code=403
    )
    with pytest.raises(ApiAuthError):
        refresh(api, downloads, conn)
    assert meta_repo.getMeta(conn, meta_repo.META_TACTICAL_NAMES_PENDING) == "1"


def testMasteryCodesAreUniqueAndKeepTheGap():
    # 写し間違いの検出: 英語の名前の重複がなく、欠番の 12 がない(公式リファレンスの表のとおり)
    assert len(set(cn.MASTERY_CODES.values())) == len(cn.MASTERY_CODES)
    assert 12 not in cn.MASTERY_CODES
    assert cn.MASTERY_CODES[6] == "DirectFire"  # 試合の行の bestWeapon の例


def testRefreshPropagatesApiError(setup):
    api, downloads, conn = setup
    api.l10n_paths.clear()  # 本文の code 404
    with pytest.raises(ApiError):
        refresh(api, downloads, conn)
    assert downloads.calls == []
    assert name_repo.countCharacterNames(conn) == 0


def testRefreshNeverSendsKeyToDownloadHost(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    assert TEST_API_KEY not in repr(downloads.calls)
