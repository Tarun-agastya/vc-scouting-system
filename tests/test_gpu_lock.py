"""
The GPU lock shared by the API and the worker (processing/gpu_lock.py).

Each test uses its own advisory-lock key, never the live one, and a second
process plays "the other side" — the worker, from the API's point of view.
"""
import asyncio
import os
import subprocess
import sys
import time

import pytest

from processing import gpu_lock as G

KEY = 990_000_000 + os.getpid() % 100_000      # far from the live LOCK_KEY

_HOLD = """
import os, sys, time, psycopg2
c = psycopg2.connect(os.environ["LOCK_DSN"]); c.autocommit = True
c.cursor().execute("SELECT pg_advisory_lock(%s)", (int(sys.argv[1]),))
print("held", flush=True)
time.sleep(float(sys.argv[2]))
"""

_WAIT = """
import os, sys, time, psycopg2
c = psycopg2.connect(os.environ["LOCK_DSN"]); c.autocommit = True
print("asking", flush=True)
c.cursor().execute("SELECT pg_advisory_lock(%s)", (int(sys.argv[1]),))
print("got", time.time(), flush=True)
"""


def _spawn(code: str, *args) -> subprocess.Popen:
    env = dict(os.environ, LOCK_DSN=G._dsn())
    return subprocess.Popen([sys.executable, "-c", code, *map(str, args)], env=env,
                            stdout=subprocess.PIPE, text=True)


def _hold(seconds: float) -> subprocess.Popen:
    """Another process takes the lock; returns once it actually holds it."""
    proc = _spawn(_HOLD, KEY, seconds)
    assert proc.stdout.readline().strip() == "held"
    return proc


def _run(coro):
    try:
        return asyncio.run(coro)
    finally:
        asyncio.set_event_loop(asyncio.new_event_loop())


def test_a_lock_held_by_another_process_makes_us_wait():
    lock = G.GpuLock(key=KEY, shared=True)
    holder = _hold(1.5)
    t0 = time.monotonic()

    async def take():
        async with lock:
            return time.monotonic() - t0
    waited = _run(take())
    holder.wait(timeout=10)
    assert waited >= 1.0


def test_waiters_are_served_in_the_order_they_asked():
    """The reason for a blocking lock instead of polling: a dashboard search
    that asks during a sweep must get the GPU before the sweep's next source."""
    lock = G.GpuLock(key=KEY, shared=True)
    holder = _hold(1.5)

    async def scenario():
        mine = asyncio.ensure_future(lock.acquire())
        await asyncio.sleep(0.5)                    # we are in Postgres' queue first
        late = _spawn(_WAIT, KEY)                   # then another process asks
        assert late.stdout.readline().strip() == "asking"
        await mine
        await asyncio.sleep(1.0)
        released_at = time.time()
        lock.release()
        return late, released_at

    late, released_at = _run(scenario())
    out = late.communicate(timeout=20)[0]
    holder.wait(timeout=10)
    assert float(out.split()[-1]) >= released_at - 0.05


def test_a_cancelled_waiter_leaves_nothing_held():
    lock = G.GpuLock(key=KEY, shared=True)
    holder = _hold(1.0)

    async def scenario():
        waiting = asyncio.ensure_future(lock.acquire())
        await asyncio.sleep(0.3)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not lock._lock.locked()

    _run(scenario())
    holder.wait(timeout=10)
    time.sleep(1.0)                                 # the abandoned wait unwinds
    assert not G.held_anywhere(KEY)


def test_locked_sees_the_other_process():
    lock = G.GpuLock(key=KEY, shared=True)
    holder = _hold(1.0)
    assert lock.locked()
    holder.wait(timeout=10)
    assert not lock.locked()


def test_release_frees_the_lock_for_everyone():
    lock = G.GpuLock(key=KEY, shared=True)

    async def scenario():
        async with lock:
            assert G.held_anywhere(KEY)
    _run(scenario())
    assert not G.held_anywhere(KEY)


def test_an_unreachable_database_falls_back_to_this_process(monkeypatch):
    monkeypatch.setattr(G, "_dsn", lambda: "postgresql://nobody@127.0.0.1:1/none?connect_timeout=1")
    lock = G.GpuLock(key=KEY, shared=True)

    async def scenario():
        async with lock:
            return True
    assert _run(scenario())


def test_local_mode_never_touches_the_database(monkeypatch):
    import psycopg2

    def refuse(*a, **k):
        raise AssertionError("local mode opened a database connection")
    monkeypatch.setattr(psycopg2, "connect", refuse)
    monkeypatch.setenv("HUBDRIVE_GPU_LOCK", "local")
    lock = G.GpuLock(key=KEY)

    async def scenario():
        async with lock:
            return lock.locked()
    assert _run(scenario()) is True
    assert lock.locked() is False


def test_the_cloud_mode_stand_in_answers_like_the_real_lock(monkeypatch):
    """16 Dec 2026: in cloud mode gpu_mutex is a stand-in, and the one-pager
    batch (and the run status) asked it locked() — every item failed."""
    import asyncio
    from processing.gpu_lock import _NoLock, gpu_lock
    from processing.scout_controller import scout_controller
    from reasoning import cloud_llm
    assert all(hasattr(_NoLock, m) for m in ("locked", "__aenter__", "__aexit__"))
    assert all(hasattr(gpu_lock, m) for m in ("locked", "__aenter__", "__aexit__"))
    monkeypatch.setattr(cloud_llm, "cloud_only", lambda: True)
    lock = scout_controller.gpu_mutex
    assert lock.locked() is False

    async def use():
        async with lock:
            return "ran"
    assert asyncio.run(use()) == "ran"
