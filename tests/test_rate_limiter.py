import pytest

from er_encounter_search.api.rate_limiter import TokenBucket
from fakes import FakeClock


def testFirstAcquireDoesNotWait():
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=1.0, clock=clock)
    bucket.acquire()
    assert clock.sleeps == []


def testEmptyInitialBucketWaitsBeforeFirstAcquire():
    # GUI で速さの設定が変わってバケットを作り直すとき、直前の通信と続かないように空から始める
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=2.0, clock=clock, initial_tokens=0.0)
    bucket.acquire()
    assert clock.sleeps == [pytest.approx(0.5)]


def testInitialTokensAreCappedByBurst():
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=1.0, burst=1, clock=clock, initial_tokens=5.0)
    bucket.acquire()
    bucket.acquire()
    assert clock.sleeps == [pytest.approx(1.0)]


def testSecondImmediateAcquireWaitsOneSecond():
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=1.0, clock=clock)
    bucket.acquire()
    bucket.acquire()
    assert clock.sleeps == [pytest.approx(1.0)]


def testWaitIsReducedByElapsedTime():
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=1.0, clock=clock)
    bucket.acquire()
    clock.advance(0.4)
    bucket.acquire()
    assert clock.sleeps == [pytest.approx(0.6)]


def testLongIdleDoesNotAllowBurstBeyondLimit():
    # 長く待っても、バースト1なら連続2回目は待たされる
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=1.0, burst=1, clock=clock)
    bucket.acquire()
    clock.advance(100.0)
    bucket.acquire()
    bucket.acquire()
    assert clock.sleeps == [pytest.approx(1.0)]


@pytest.mark.parametrize("rate", [1.0, 2.0, 0.5])
def testNeverExceedsRate(rate):
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=rate, clock=clock)
    times = []
    for _ in range(20):
        bucket.acquire()
        times.append(clock.now())
    intervals = [later - earlier for earlier, later in zip(times, times[1:], strict=False)]
    assert all(interval >= 1.0 / rate - 1e-9 for interval in intervals)


@pytest.mark.parametrize(("rate", "burst"), [(0, 1), (-1.0, 1), (1.0, 0)])
def testInvalidArguments(rate, burst):
    with pytest.raises(ValueError):
        TokenBucket(rate_per_sec=rate, burst=burst, clock=FakeClock())
