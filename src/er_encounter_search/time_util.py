"""日時の共通処理。"""

from datetime import datetime


def nowDatetime() -> datetime:
    """現在のローカル時刻を、オフセット付きの datetime で返す。"""
    return datetime.now().astimezone()


def nowIso() -> str:
    """現在のローカル時刻を、オフセット付きの ISO 8601(秒まで)で返す。"""
    return nowDatetime().replace(microsecond=0).isoformat()
