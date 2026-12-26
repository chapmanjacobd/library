import threading
import time

import pytest

from library.utils import limits


def test_rate_limiter_token_bucket_waits_with_fake_clock():
    now = 0.0
    sleeps = []

    def sleep(seconds):
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    limiter = limits.RateLimiter(1, period=1.0, burst=1, clock=lambda: now, sleep=sleep)

    limiter.acquire()
    limiter.acquire()

    assert sleeps == [1.0]


def test_host_limiter_enforces_per_host_concurrency():
    limiter = limits.HostLimiter(per_host=2)
    active = 0
    max_active = 0
    lock = threading.Lock()
    barrier = threading.Barrier(6)

    def worker():
        nonlocal active, max_active
        barrier.wait()
        with limiter.slot("https://example.com/a"):
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.02)
            with lock:
                active -= 1

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert max_active == 2


def test_host_limiter_limits_total_concurrency_across_hosts():
    limiter = limits.HostLimiter(per_host=4, total=1)
    active = 0
    max_active = 0
    lock = threading.Lock()
    barrier = threading.Barrier(3)

    def worker(index):
        nonlocal active, max_active
        barrier.wait()
        with limiter.slot(f"https://host{index}.example.com/a"):
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.01)
            with lock:
                active -= 1

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert max_active == 1


def test_capacity_overload_pauses_and_resumes():
    capacity = limits.Capacity(limit=2)
    entered = threading.Event()
    release = threading.Event()

    def worker():
        with capacity.task():
            entered.set()
            release.wait(timeout=1)

    threads = [threading.Thread(target=worker) for _ in range(14)]
    for thread in threads:
        thread.start()
    assert entered.wait(timeout=1)
    # 13 remaining waiters + 1 active exceeds max(2 * 1.2, 2 + 10) = 12
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        with capacity._condition:  # ruff: ignore[private-member-access]
            if capacity.waiting >= 13:
                break
        time.sleep(0.01)
    assert capacity.is_overloaded()
    assert capacity.wait(0.01) is False

    release.set()
    for thread in threads:
        thread.join()
    assert capacity.wait(0.1) is True
    assert capacity.waiting == 0


def test_target_lock_serializes_same_path_but_not_different_paths():
    events = []
    first_entered = threading.Event()
    second_done = threading.Event()

    def first():
        with limits.target_lock("/tmp/example-target-file"):
            events.append("first-enter")
            first_entered.set()
            time.sleep(0.05)
            events.append("first-exit")

    def second():
        first_entered.wait(timeout=1)
        with limits.target_lock("/tmp/example-target-file"):
            events.append("second-enter")
        second_done.set()

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert events == ["first-enter", "first-exit", "second-enter"]
    assert second_done.is_set()


def test_target_lock_allows_different_paths_in_parallel():
    entered = threading.Event()
    other = threading.Event()

    def holder():
        with limits.target_lock("/tmp/target-a"):
            entered.set()
            other.wait(timeout=1)

    t = threading.Thread(target=holder)
    t.start()
    entered.wait(timeout=1)
    with limits.target_lock("/tmp/target-b"):
        other.set()
    t.join()


def test_negative_rate_is_rejected():
    with pytest.raises(ValueError):
        limits.RateLimiter(-1)
