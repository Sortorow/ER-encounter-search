"""検索用のニックネームの正規化(方式A のローカル検索で使う)。docs/PLAN.md 2.3節。

方式B(API のニックネーム検索)には使わない。API は完全一致で大文字と小文字を区別するため、
正規化すると別のアカウントの名前に変わりうる(PLAN.md 2.1節)。
"""

import unicodedata


def normalizeNickname(nickname: str) -> str:
    """全角と半角、大文字と小文字の違いをなくし、前後の空白を取り除く。"""
    return unicodedata.normalize("NFKC", nickname).casefold().strip()
