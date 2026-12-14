"""キャラクター名(A6)のテスト。実際の API もダウンロードも使わない。"""

import codecs

import pytest
import requests

from er_encounter_search.api.errors import ApiError
from er_encounter_search.core import character_names as cn
from er_encounter_search.store import db, repo
from fakes import (
    L10N_URL_V1,
    L10N_URL_V2,
    TEST_API_KEY,
    FakeDownloadResponse,
    FakeDownloadServer,
    FakeErServer,
    loadL10nSample,
    makeClient,
)

# tests/fixtures/l10n_sample.txt に入っているキャラクター名
SAMPLE_NAMES = {
    0: "ランダム",
    1: "ジャッキー",
    11: "雪",
    18: "彰一",
    19: "エマ",
    30: "Eleven",
    31: "莉央",
    88: "ビヒョン",
    92: "メイサ",
    9998: "Dr. ハナ",
    9999: "Dr. ナジャ",
}


def testParseSampleFromRealData():
    # 番号のない `Character/Name┃実験名`、ほかのキー、最後の `--xxxxxxxxxx--` は対象外
    names = cn.parseCharacterNames(loadL10nSample().decode("utf-8"))
    assert names == SAMPLE_NAMES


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
    assert cn.parseCharacterNames(text) == {
        2: "アヤ(新)",
        3: "フィオラ",
        4: "マグヌス",
        8: "値の中の┃は残す",
    }


def testDownloadSendsNoHeadersAndReadsChunks():
    server = FakeDownloadServer({L10N_URL_V1: loadL10nSample()})
    text = cn.downloadL10nText(L10N_URL_V1, server)
    assert cn.parseCharacterNames(text) == SAMPLE_NAMES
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
    with pytest.raises(cn.CharacterNamesError):
        cn.downloadL10nText(url, server)
    assert server.calls == []


def testDownloadFailsOnHttpError():
    server = FakeDownloadServer({})
    with pytest.raises(cn.CharacterNamesError, match="HTTP 404"):
        cn.downloadL10nText(L10N_URL_V1, server)
    assert server.responses[0].closed


def testDownloadStopsAtMaxBytes():
    server = FakeDownloadServer({L10N_URL_V1: b"0123456789" * 3})
    with pytest.raises(cn.CharacterNamesError):
        cn.downloadL10nText(L10N_URL_V1, server, max_bytes=20)
    assert server.responses[0].closed


def testDownloadFailsOnInvalidUtf8():
    server = FakeDownloadServer({L10N_URL_V1: b"\xff\xfe\xfd"})
    with pytest.raises(cn.CharacterNamesError, match="UTF-8"):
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
    with pytest.raises(cn.CharacterNamesError, match="ConnectionError"):
        cn.downloadL10nText(L10N_URL_V1, RaisingSession())

    session = RaisingWhileReadingSession()
    with pytest.raises(cn.CharacterNamesError, match="ConnectionError"):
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
    return cn.refreshCharacterNames(makeClient(api), conn, session_factory=lambda: downloads)


def testRefreshFirstTimeDownloadsAndStores(setup):
    api, downloads, conn = setup
    result = refresh(api, downloads, conn)
    assert result == cn.CharacterNamesResult(cn.NAMES_UPDATED, len(SAMPLE_NAMES))
    assert repo.loadCharacterNames(conn) == SAMPLE_NAMES
    assert repo.getMeta(conn, repo.META_L10N_PATH) == L10N_URL_V1
    # API は1回(言語は Japanese)、ダウンロードも1回
    assert api.requests == ["https://open-api.bser.io/v1/l10n/Japanese"]
    assert len(downloads.calls) == 1


def testRefreshWithSameUrlSkipsDownload(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    result = refresh(api, downloads, conn)
    assert result == cn.CharacterNamesResult(cn.NAMES_UNCHANGED, len(SAMPLE_NAMES))
    # URL を知るための API は毎回呼ぶが、ダウンロードはしない
    assert api.countRequests("/v1/l10n/") == 2
    assert len(downloads.calls) == 1


def testRefreshWithNewUrlReplacesNames(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    api.l10n_paths["Japanese"] = L10N_URL_V2
    downloads.files[L10N_URL_V2] = (
        "Character/Name/1┃ジャッキー\r\nCharacter/Name/93┃新キャラ".encode()
    )
    result = refresh(api, downloads, conn)
    assert result == cn.CharacterNamesResult(cn.NAMES_UPDATED, 2)
    # 古い名前は残さない
    assert repo.loadCharacterNames(conn) == {1: "ジャッキー", 93: "新キャラ"}
    assert repo.getMeta(conn, repo.META_L10N_PATH) == L10N_URL_V2


def testRefreshKeepsExistingNamesWhenNewDataHasNone(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    api.l10n_paths["Japanese"] = L10N_URL_V2
    downloads.files[L10N_URL_V2] = b"Item/Name/1\xe2\x94\x83x"
    with pytest.raises(cn.CharacterNamesError):
        refresh(api, downloads, conn)
    assert repo.loadCharacterNames(conn) == SAMPLE_NAMES
    # URL も更新しない(次回また取り直す)
    assert repo.getMeta(conn, repo.META_L10N_PATH) == L10N_URL_V1


def testRefreshKeepsExistingNamesWhenDownloadFails(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    api.l10n_paths["Japanese"] = L10N_URL_V2  # ダウンロード先にないので 404
    with pytest.raises(cn.CharacterNamesError):
        refresh(api, downloads, conn)
    assert repo.loadCharacterNames(conn) == SAMPLE_NAMES
    assert repo.getMeta(conn, repo.META_L10N_PATH) == L10N_URL_V1


def testRefreshDownloadsWhenNamesAreMissingEvenIfUrlIsSame(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    conn.execute("DELETE FROM character_names")
    assert refresh(api, downloads, conn).status == cn.NAMES_UPDATED
    assert len(downloads.calls) == 2


def testRefreshPropagatesApiError(setup):
    api, downloads, conn = setup
    api.l10n_paths.clear()  # 本文の code 404
    with pytest.raises(ApiError):
        refresh(api, downloads, conn)
    assert downloads.calls == []
    assert repo.countCharacterNames(conn) == 0


def testRefreshNeverSendsKeyToDownloadHost(setup):
    api, downloads, conn = setup
    refresh(api, downloads, conn)
    assert TEST_API_KEY not in repr(downloads.calls)
