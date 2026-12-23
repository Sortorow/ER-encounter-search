"""API 呼び出しで送出する例外。

例外のメッセージには、APIキーを決して含めない。応答の値(他人のニックネームなど)と、userId も
含めない(メッセージはログにも書くため。app_log.py)。
"""


class ApiError(Exception):
    """API 呼び出しの失敗(基底クラス)。5xx と通信エラーはこのクラスそのものを送出する。"""

    # メッセージをログに書いてよい(app_log.py)
    is_log_safe = True


class ApiAuthError(ApiError):
    """HTTP 403。キーや権限の問題なので再試行しない。"""


class ApiRateLimitError(ApiError):
    """HTTP 429 が再試行の上限を超えた。"""


class ApiNotFoundError(ApiError):
    """本文の code(または HTTP ステータス)が 404。"""


class ApiResponseError(ApiError):
    """レスポンスが想定した形でない(必須フィールドがない、日時を解釈できない、など)。"""
