"""
The GPU lock, shared by every process on this machine (Phase 3, Nov 2026).

Until Phase 3 the lock was a plain asyncio.Lock on scout_controller — enough
while one process did everything. Now the worker (worker/main.py) runs the
sweeps and nightly jobs while the API still makes a few interactive model calls
of its own (search report, sector report, compare, one-pager drafts). Two
in-process locks would let a dashboard search and a sweep hit Ollama at the
same time, which is the timeout cascade the lock exists to prevent.

So the lock is now two layers:
  * an asyncio.Lock, so coroutines inside one process queue in order;
  * a Postgres session advisory lock (pg_advisory_lock), so the processes
    queue against each other.

Why a BLOCKING pg_advisory_lock in a thread rather than polling
pg_try_advisory_lock: Postgres grants waiters in the order they asked. With
polling, the worker — which re-takes the lock microseconds after releasing it,
between two sources of a sweep — would win every race, and a search report
asked for during a sweep would wait for the whole sweep (hours) instead of the
one source in progress, as it does today. The blocking call keeps that order.

Each holder gets its own connection, opened for the hold and closed after.
Closing a connection always drops its advisory locks, so a crash, a killed
process or a forgotten release can never leave the lock held. A waiter that is
cancelled (Stop, or the browser gave up) cancels its own blocked query.

If Postgres can't be reached the lock degrades to the in-process layer only and
says so in the log. Contention costs speed, never correctness, and nothing else
in the system works without the database anyway.

HUBDRIVE_GPU_LOCK=local turns the shared layer off — the test suite sets it,
so a test never waits behind a live sweep.
"""
import asyncio
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

logger = logging.getLogger(__name__)

# Any constant shared by every process; pg_locks shows it as objid.
LOCK_KEY = 20261109

# Lock waits block a thread each. A small pool of their own, so a few waiting
# searches can never starve the default executor everything else runs on.
_wait_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="gpu-lock")
_last_warning = 0.0


def _dsn() -> str:
    from database.connection import engine
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def _warn(msg: str) -> None:
    global _last_warning
    if time.monotonic() - _last_warning > 300:          # once per 5 minutes is plenty
        _last_warning = time.monotonic()
        logger.warning(msg)


def _close_after(fut, conn) -> None:
    """Done-callback of an abandoned wait: read its outcome (so asyncio doesn't
    log "exception never retrieved" for the cancelled query) and close."""
    if not fut.cancelled():
        fut.exception()
    try:
        conn.close()
    except Exception:
        pass


def held_anywhere(key: int = LOCK_KEY) -> bool:
    """True if some process holds the lock right now (read from pg_locks)."""
    from sqlalchemy import text
    from database.connection import engine
    with engine.connect() as conn:
        return bool(conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
            "AND classid = 0 AND objid = :k AND objsubid = 1 AND granted)"), {"k": key}).scalar())


def _shared_enabled() -> bool:
    return os.environ.get("HUBDRIVE_GPU_LOCK", "").lower() != "local"


class GpuLock:
    """Use as `async with scout_controller.gpu_mutex:` — the interface is unchanged."""

    def __init__(self, key: int = LOCK_KEY, shared: Optional[bool] = None):
        self.key = key
        self._shared = shared            # None: on unless HUBDRIVE_GPU_LOCK=local
        # Created lazily inside the running loop, like the asyncio.Lock it replaces.
        self._local: Optional[asyncio.Lock] = None
        self._conn = None

    @property
    def shared(self) -> bool:
        return _shared_enabled() if self._shared is None else self._shared

    @property
    def _lock(self) -> asyncio.Lock:
        if self._local is None:
            self._local = asyncio.Lock()
        return self._local

    async def acquire(self) -> bool:
        await self._lock.acquire()
        try:
            if self.shared:
                await self._acquire_shared()
        except BaseException:
            self._lock.release()
            raise
        return True

    async def _acquire_shared(self) -> None:
        import psycopg2

        loop = asyncio.get_event_loop()
        try:
            conn = await loop.run_in_executor(_wait_pool, lambda: psycopg2.connect(_dsn()))
            conn.autocommit = True
        except Exception as exc:
            _warn(f"[GPU lock] database unreachable, falling back to this process only: {exc}")
            return

        def wait() -> None:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_lock(%s)", (self.key,))

        fut = loop.run_in_executor(_wait_pool, wait)
        try:
            await asyncio.shield(fut)
        except asyncio.CancelledError:
            # Stop the blocked query, then drop the connection — closing it
            # also releases the lock if it was granted in the meantime.
            try:
                conn.cancel()
            except Exception:
                pass
            fut.add_done_callback(lambda f: _close_after(f, conn))
            raise
        except Exception as exc:
            conn.close()
            _warn(f"[GPU lock] could not take the shared lock, using this process only: {exc}")
            return
        self._conn = conn

    def release(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()              # drops the advisory lock with it
            except Exception as exc:
                logger.warning(f"[GPU lock] closing the lock connection failed: {exc}")
        self._lock.release()

    def locked(self) -> bool:
        """Busy here or in another process (the dashboard's "GPU: busy")."""
        if self._local is not None and self._local.locked():
            return True
        if not self.shared:
            return False
        try:
            return held_anywhere(self.key)
        except Exception:
            return False

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self, *exc):
        self.release()
        return False


gpu_lock = GpuLock()


class _NoLock:
    """Stands in for the GPU lock when nothing runs on the local model. It
    answers every question the real lock does: callers ask `locked()` before
    waiting (16 Dec 2026: the one-pager batch failed on every startup in
    cloud mode because this was missing)."""

    def locked(self) -> bool:
        return False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def gpu_for(*tasks: str):
    """The lock a model step needs: none when every model task the step makes
    goes to the cloud (reasoning/cloud_llm.routed_all — switched on, not
    resting, not over budget), else the shared GPU lock as always (C3, Dec
    2026). Decided when the step starts; a cloud call that then fails falls
    back to the local model inside QwenClient, one at a time, and puts the
    cloud to rest so the next step takes the lock again.

        async with gpu_for("judge_fit"):
            ...
    """
    from reasoning import cloud_llm
    if cloud_llm.cloud_only():
        return _NoLock()          # no local model, no GPU to queue for (G1)
    return _NoLock() if cloud_llm.routed_all(*tasks) else gpu_lock
