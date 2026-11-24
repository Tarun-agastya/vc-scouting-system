"""
The HubDrive worker: the process that does the heavy work (Phase 3 of the
team rollout, Nov 2026).

    python3 -m worker.main            (launchd: com.vcscouting.worker)

Until this split, the API process served the dashboard AND ran every sweep,
nightly job and model batch. Restarting the API — every deploy — killed
whatever was running, and the API could never run as two copies. Now:

  * the API only queues work (processing/jobs.enqueue) and reads its status;
  * this process runs the schedule (worker/schedule.py), claims queued jobs,
    runs them (worker/handlers.py) and writes run status to Postgres
    (processing/run_status.py) for the dashboard;
  * the GPU lock is shared by both processes (processing/gpu_lock.py).

Jobs run as concurrent tasks, exactly as the API's create_task calls did; the
GPU lock still decides the order of the heavy ones.

Stopping (SIGTERM from launchd, e.g. a deploy) puts the running jobs back in
the queue and the next worker resumes them. A crash is handled at the next
start: jobs.recover_after_restart() queues them again, once.
"""
import asyncio
import logging
import signal
from datetime import datetime
from typing import Optional

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("worker")

from processing import log_privacy  # noqa: E402 — after logging is set up
log_privacy.install()

POLL_S = 1.0           # how often the queue is checked
BEAT_S = 5.0           # heartbeat; the API calls the worker dead after 30 s of silence
FLUSH_S = 2.0          # live run counters written for the dashboard
PRUNE_S = 6 * 3600     # old jobs and runs trimmed


class Worker:
    def __init__(self, requested_by: Optional[str] = None):
        # None: every real job. The test suite passes its own tag
        # (processing/jobs.TEST_TAG) so it only ever runs its own jobs.
        self.requested_by = requested_by
        self.tasks: dict = {}            # job id -> asyncio.Task
        self.cancelling: set = set()
        self.stopping = False
        self.started_at = datetime.utcnow()

    async def run_job(self, job: dict) -> None:
        from processing import jobs
        from processing.scout_controller import current_job_id
        from worker.handlers import HANDLERS

        token = current_job_id.set(job["id"])
        logger.info(f"[Worker] ▶ {job['kind']} ({job['id']}) attempt {job['attempts']}")
        try:
            handler = HANDLERS.get(job["kind"])
            if handler is None:
                raise RuntimeError(f"no handler for job kind '{job['kind']}'")
            result = await handler(job.get("params") or {}, job)
            jobs.finish(job["id"], "done", result=_jsonable(result))
            logger.info(f"[Worker] ✓ {job['kind']} ({job['id']})")
        except asyncio.CancelledError:
            if not self.stopping:            # a shutdown requeues instead (see stop())
                jobs.finish(job["id"], "cancelled", error="Stopped by user")
                logger.warning(f"[Worker] ⏹ {job['kind']} ({job['id']}) stopped")
        except Exception as exc:
            logger.exception(f"[Worker] ✗ {job['kind']} ({job['id']}): {exc}")
            jobs.finish(job["id"], "failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            current_job_id.reset(token)

    def tick(self) -> None:
        """Claim new jobs, honour Stop requests, forget finished tasks."""
        from processing import jobs

        for job in jobs.claim(requested_by=self.requested_by):
            self.tasks[job["id"]] = asyncio.ensure_future(self.run_job(job))
        for job_id in jobs.cancel_requested(self.tasks) - self.cancelling:
            self.cancelling.add(job_id)
            self.tasks[job_id].cancel()
        for job_id in [j for j, t in self.tasks.items() if t.done()]:
            self.tasks.pop(job_id)
            self.cancelling.discard(job_id)

    async def stop(self) -> None:
        """Deliberate shutdown: requeue what is running, then let it unwind."""
        from processing import jobs

        from processing.scout_controller import scout_controller

        self.stopping = True
        scout_controller.stop_reason = "The worker restarted — this job was queued again."
        running = [j for j, t in self.tasks.items() if not t.done()]
        n = jobs.requeue(running)
        for job_id in running:
            self.tasks[job_id].cancel()
        if running:
            await asyncio.wait([self.tasks[j] for j in running], timeout=10)
        logger.info(f"[Worker] stopped; {n} running job(s) queued again for the next start")


def _jsonable(value):
    import json
    try:
        json.dumps(value, default=str)
        return json.loads(json.dumps(value, default=str))
    except Exception:
        return {"repr": repr(value)[:2000]}


async def main() -> None:
    from database.connection import init_db
    from processing import jobs, run_status
    from processing.scout_controller import scout_controller

    logger.info("Starting the HubDrive worker…")
    init_db()
    try:
        from vector_db.qdrant_store import qdrant_store
        qdrant_store.ensure_collections()
    except Exception as exc:
        logger.warning(f"Qdrant not reachable yet — runs will skip until it is: {exc}")

    scout_controller.on_change = run_status.save_record
    orphans = run_status.mark_orphans()
    recovered = jobs.recover_after_restart()
    logger.info(f"[Worker] recovered from the last stop: {recovered}, {orphans} orphaned run(s) closed")

    from worker import schedule
    scheduler = schedule.start()

    w = Worker()
    stop_event = asyncio.Event()
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    last_beat = last_flush = last_prune = 0.0
    while not stop_event.is_set():
        now = loop.time()
        try:
            w.tick()
            if now - last_flush >= FLUSH_S:
                for rec in scout_controller.active_records():
                    run_status.save_record(rec)
                last_flush = now
            if now - last_beat >= BEAT_S:
                jobs.beat(w.started_at, sum(1 for t in w.tasks.values() if not t.done()))
                last_beat = now
            if now - last_prune >= PRUNE_S:
                logger.info(f"[Worker] pruned {jobs.prune()} job(s), {run_status.prune()} run(s)")
                last_prune = now
        except Exception as exc:
            # The database restarting must not end the worker; try again next tick.
            logger.warning(f"[Worker] queue loop: {exc}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=POLL_S)
        except asyncio.TimeoutError:
            pass

    scheduler.shutdown(wait=False)
    await w.stop()


if __name__ == "__main__":
    asyncio.run(main())
