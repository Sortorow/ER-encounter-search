"""scripts/spike_l10n.py のテスト。実際の API もダウンロードも使わず、合成したデータだけを使う。"""

import codecs
import importlib.util
import json
from pathlib import Path

import pytest

from er_encounter_search.store import db
from fakes import TEST_API_KEY, QueuedTransport, jsonResponse, makeClient

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "spike_l10n.py"
DOWNLOAD_URL = "https://cdn.example.invalid/l10n/Japanese.txt?sig=secret-token"


def loadScript():
    spec = importlib.util.spec_from_file_location("spike_l10n", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


spike_l10n = loadScript()

# 公式リファレンスの形式に、確認したい崩れ(重複、番号でないキー、区切りのない行など)を混ぜたもの
SAMPLE_TEXT = "\n".join(
    [
        "Character/Name/0┃ランダム",
        "Character/Name/1┃ジャッキー",
        "Character/Name/2┃アヤ",
        "Character/Name/2┃アヤ(新)",
        "Character/Name/10┃ Space ",
        "Character/Name/Desc┃説明",
        "Character/Name/３┃全角の番号",
        "Item/Name/101101┃包丁",
        "Area/Name/Hotel┃ホテル",
        "区切りのない行",
        "",
        "Skill/Desc/1┃値の中に┃がある",
    ]
)


class FakeResponse:
    def __init__(self, status_code: int, body: bytes, chunk: int = 4):
        self.status_code = status_code
        self.body = body
        self.chunk = chunk
        self.headers = {"content-type": "text/plain"}
        self.closed = False

    def iter_content(self, chunk_size: int):
        for start in range(0, len(self.body), self.chunk):
            yield self.body[start : start + self.chunk]

    def close(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self, response: FakeResponse):
        self.response = response
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        return self.response

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None


def testDescribeUrlHidesQueryValues():
    described = spike_l10n.describeUrl(DOWNLOAD_URL)
    assert described == {
        "scheme": "https",
        "host": "cdn.example.invalid",
        "path": "/l10n/Japanese.txt",
        "has_query": True,
        "same_host_as_api": False,
    }
    assert "secret-token" not in json.dumps(described)


@pytest.mark.parametrize("url", ["http://cdn.example.invalid/a.txt", "file:///C:/a.txt", "a.txt"])
def testDownloadRefusesNonHttps(url):
    session = FakeSession(FakeResponse(200, b"x"))
    with pytest.raises(spike_l10n.DownloadError):
        spike_l10n.downloadText(url, session)
    assert session.calls == []


def testDownloadSendsNoHeadersAndJoinsChunks():
    response = FakeResponse(200, "あいう".encode())
    session = FakeSession(response)
    download = spike_l10n.downloadText(DOWNLOAD_URL, session)
    assert download.data == "あいう".encode()
    assert download.status_code == 200
    assert download.content_type == "text/plain"
    url, kwargs = session.calls[0]
    assert url == DOWNLOAD_URL
    # APIキーを含むヘッダーは渡さない
    assert "headers" not in kwargs
    assert response.closed


def testDownloadStopsAtMaxBytes():
    response = FakeResponse(200, b"0123456789")
    with pytest.raises(spike_l10n.DownloadError):
        spike_l10n.downloadText(DOWNLOAD_URL, FakeSession(response), max_bytes=8)
    assert response.closed


def testDecodeTextRemovesBom():
    text, info = spike_l10n.decodeText(codecs.BOM_UTF8 + "ア".encode())
    assert text == "ア"
    assert info == {"bytes": 6, "has_bom": True, "utf8_ok": True}

    text, info = spike_l10n.decodeText(b"\xff\xfe")
    assert info["utf8_ok"] is False


def testAnalyzeL10nText():
    report, names = spike_l10n.analyzeL10nText(SAMPLE_TEXT)
    # 重複したキーは後の行を使い、値の前後の空白は取り除く。全角の番号は番号とみなさない
    assert names == {0: "ランダム", 1: "ジャッキー", 2: "アヤ(新)", 10: "Space"}
    assert report["non_empty_lines"] == 11
    assert report["distinct_keys"] == 9
    assert report["lines_without_separator"] == 1
    assert report["duplicated_keys"] == 1
    assert report["duplicated_character_name_keys"] == 1
    assert report["top_key_prefixes"] == {"Character": 6, "Item": 1, "Area": 1, "Skill": 1}
    character = report["character_names"]
    assert character["count"] == 4
    assert (character["min_num"], character["max_num"]) == (0, 10)
    assert character["non_ascii_names"] == 3
    assert character["values_with_surrounding_spaces"] == 1
    assert character["odd_key_count"] == 2


def testAnalyzeEmptyText():
    report, names = spike_l10n.analyzeL10nText("")
    assert names == {}
    assert report["character_names"]["min_num"] is None


def makeDb(path: Path) -> None:
    """キャラクター番号だけを持つ、小さな DB を作る。"""
    conn = db.openDb(path)
    try:
        for game_id, my_char in ((1, 1), (2, 1), (3, 2), (4, None)):
            conn.execute(
                "INSERT INTO my_games (game_id, start_dtm, matching_mode, my_nickname, "
                "my_team_number, my_character_num, fetched_at) "
                "VALUES (?, '2026-12-01T00:00:00+09:00', 3, 'Me', 1, ?, '2026-12-01')",
                (game_id, my_char),
            )
        for game_id, nickname, char in ((1, "A", 1), (1, "B", 99), (2, "A", 99), (3, "C", None)):
            conn.execute(
                "INSERT INTO encounters (game_id, nickname, nickname_norm, relation, "
                "character_num) VALUES (?, ?, ?, 'enemy', ?)",
                (game_id, nickname, nickname.lower(), char),
            )
    finally:
        conn.close()


def testLoadUsedCharacterNumsAndCoverage(tmp_path):
    db_path = tmp_path / "t.db"
    assert spike_l10n.loadUsedCharacterNums(db_path) is None
    makeDb(db_path)
    used = spike_l10n.loadUsedCharacterNums(db_path)
    assert used["encounters"] == {1: 1, 99: 2}
    assert used["my_games"] == {1: 2, 2: 1}

    coverage = spike_l10n.computeCoverage(used, {1: "ジャッキー", 2: "アヤ"})
    assert coverage["distinct_character_nums_in_db"] == 3
    assert coverage["found"] == 2
    assert coverage["missing_nums"] == [99]
    assert coverage["missing_rows_in_encounters"] == 2
    assert coverage["my_top_characters"][0] == {"num": 1, "name": "ジャッキー", "games": 2}


def testRunSpikeEndToEnd(tmp_path, monkeypatch):
    l10n_body = {"code": 200, "message": "Success", "data": {"l10Path": DOWNLOAD_URL}}
    transport = QueuedTransport([jsonResponse(l10n_body)])
    client = makeClient(transport)
    session = FakeSession(FakeResponse(200, codecs.BOM_UTF8 + SAMPLE_TEXT.encode()))
    monkeypatch.setattr(spike_l10n.requests, "Session", lambda: session)
    db_path = tmp_path / "t.db"
    makeDb(db_path)

    report: dict = {}
    spike_l10n.runSpike(client, "Japanese", tmp_path, db_path, report)

    # API は1回だけ呼び、ダウンロードにはキーを付けない
    assert len(transport.calls) == 1
    assert transport.calls[0][1]["x-api-key"] == TEST_API_KEY
    assert len(session.calls) == 1
    assert TEST_API_KEY not in repr(session.calls)
    # ダウンロードしたものは、そのまま保存する
    saved = tmp_path / "l10n_Japanese.txt"
    assert saved.read_bytes() == codecs.BOM_UTF8 + SAMPLE_TEXT.encode()
    assert report["download"]["has_bom"] is True
    assert report["format"]["character_names"]["count"] == 4
    assert report["coverage"]["missing_nums"] == [99]
    # 報告には URL のクエリも APIキーも入らない
    dumped = json.dumps(report, ensure_ascii=False)
    assert "secret-token" not in dumped
    assert TEST_API_KEY not in dumped


def testRunSpikeStopsOnHttpError(tmp_path, monkeypatch):
    l10n_body = {"code": 200, "data": {"l10Path": DOWNLOAD_URL}}
    client = makeClient(QueuedTransport([jsonResponse(l10n_body)]))
    monkeypatch.setattr(
        spike_l10n.requests, "Session", lambda: FakeSession(FakeResponse(403, b"denied"))
    )
    report: dict = {}
    spike_l10n.runSpike(client, "Japanese", tmp_path, tmp_path / "none.db", report)
    assert report["download"]["http_status"] == 403
    assert "error" in report["download"]
    assert not (tmp_path / "l10n_Japanese.txt").exists()
