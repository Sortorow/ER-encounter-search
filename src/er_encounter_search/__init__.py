"""ER Encounter: 自分の試合から、同じ試合にいたプレイヤーを検索する個人用ツール。"""

import logging

__version__ = "0.1.0"

# ログは、app_log.startLogging() を呼ぶまでは、どこにも出さない(標準では、警告が端末に出る)
logging.getLogger(__name__).addHandler(logging.NullHandler())
