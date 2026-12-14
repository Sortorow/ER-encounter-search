"""トークンバケット方式のレート制限。"""

import time
from typing import Protocol


class Clock(Protocol):
    """時計。テストでは偽の時計に差し替える。"""

    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """実際の時計(単調増加する時刻を使う)。"""

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class TokenBucket:
    """毎秒 rate_per_sec 回、最大 burst 回までの連続呼び出しを許すレート制限。

    initial_tokens を省くと満タン(すぐに burst 回呼べる)から始まる。0 にすると、最初の呼び出しも
    1回分の間隔を待つ。直前に別のバケットで呼んだばかりのときに使う。
    """

    def __init__(
        self,
        rate_per_sec: float = 1.0,
        burst: int = 1,
        clock: Clock | None = None,
        initial_tokens: float | None = None,
    ):
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec は正の値にしてください")
        if burst < 1:
            raise ValueError("burst は1以上にしてください")
        self.rate_per_sec = rate_per_sec
        self.burst = burst
        self.clock = clock if clock is not None else SystemClock()
        if initial_tokens is None:
            self._tokens = float(burst)
        else:
            self._tokens = min(float(burst), max(0.0, initial_tokens))
        self._last = self.clock.now()

    def _refill(self) -> None:
        current = self.clock.now()
        elapsed = max(0.0, current - self._last)
        self._tokens = min(float(self.burst), self._tokens + elapsed * self.rate_per_sec)
        self._last = current

    def acquire(self) -> None:
        """トークンを1つ取る。足りなければ、たまるまで待つ。"""
        self._refill()
        if self._tokens < 1.0:
            wait_seconds = (1.0 - self._tokens) / self.rate_per_sec
            self.clock.sleep(wait_seconds)
            self._refill()
            # 浮動小数点の誤差で 1 にわずかに届かない場合も、待った分は取得できたものとする
            self._tokens = max(self._tokens, 1.0)
        self._tokens -= 1.0
