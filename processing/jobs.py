"""
The job queue between the API and the worker (Phase 3, Nov 2026).

The API calls enqueue() and returns at once; worker/main.py claims queued jobs,
runs them (worker/handlers.py) and records the outcome. The queue is the
`jobs` table — see database/models.py::Job for why it exists. Postgres is the
only moving part: no broker, nothing new to install or keep alive.

Claiming uses SELECT ... FOR UPDATE SKIP LOCKED, so even two workers could
never take the same job. There is one worker today; ordering between the jobs
it runs is still decided by the GPU lock, exactly as before the split.
"""
import logging
import os
from datetime import datetime, timedelta
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

# Every kind the worker knows how to run, with the label the dashboard shows.
# The API validates against this, so a typo fails at the button, not at 3 am.
KINDS = {
    # Started from the dashboard (and some also by the schedule)
    "rss":                  "RSS feeds",
    "scrape":               "Web source",
    "scrape_accelerators":  "Accelerator sweep",
    "scrape_universities":  "University sweep",
    "newsletters":          "Gmail newsletters",
    "run_all":              "Full sweep",
    "targeted":             "Targeted run",
    "recheck":              "Verification recheck",
    "web_verify":           "Web verification",
    "recheck_selected":     "Recheck (selected)",
    "web_verify_selected":  "Web verification (selected)",
    "reclassify":           "Reclassification",
    "profile_sources":      "Profile all sources",
    "onepager_batch":       "One-pagers from the database",
    "ai_analysis":          "AI analysis of an added startup",
    "use_case_breakdown":   "Ask HubDrive: reading the request",
    "use_case_analyse":     "Ask HubDrive: searching our startups",
    "use_case_web_plan":    "Ask HubDrive: writing web searches",
    "use_case_web":         "Ask HubDrive: searching the web",
    "contact_find":         "Finding contact emails",
    # Started by the schedule only
    "gmail_topup":          "Gmail top-up",
    "nightly_backup":       "Nightly backup",
    "review_resolve":       "Review resolver",
    "review_research":      "Review research",
    "owner_digest":         "Daily digest",
    "llm_explain":          "Review explanations",
    "legitimacy_check":     "Is-it-a-startup check",
    "standing_search":      "Ask HubDrive: nightly search for new startups",
    "site_watch":           "Website and news watch",
    "review_cleanup":       "Review Inbox: clear up with ChatGPT",
    "full_check":           "Full check of every startup and duplicate (ChatGPT)",
    "founding_years":       "Founding years: find and prove",
    "inbox_agent":          "Review Inbox: ChatGPT agent researches and settles questions",
}

UNFINISHED = ("queued", "running")
FINISHED = ("done", "failed", "cancelled")

# A job the worker was running when it died is retried this many times in
# total, then marked failed — so a job that crashes the worker can't loop.
MAX_ATTEMPTS = 2

# Jobs whose requested_by starts with this are the test suite's. The worker
# never claims them and nothing sweeping "all jobs" touches them; tests pass
# their own tag and touch nothing else — the suite runs against the live
# database (tests/conftest.py), next to a live worker.
TEST_TAG = "PYTEST"


def _scope(q, requested_by: Optional[str]):
    from database.models import Job
    if requested_by is None:
        return q.filter(~Job.requested_by.like(f"{TEST_TAG}%"))
    return q.filter(Job.requested_by == requested_by)


def _session():
    from database.connection import SessionLocal
    return SessionLocal()


def to_dict(job) -> dict:
    return {
        "id": str(job.id), "kind": job.kind, "label": KINDS.get(job.kind, job.kind),
        "params": job.params or {}, "status": job.status, "requested_by": job.requested_by,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "attempts": job.attempts or 0, "cancel_requested": bool(job.cancel_requested),
        "progress": job.progress, "result": job.result, "error": job.error,
    }


def enqueue(kind: str, params: Optional[dict] = None, *, requested_by: str = "dashboard",
            unique: bool = False) -> str:
    """
    Queue a job and return its id. unique=True returns the id of an unfinished
    job of the same kind instead of queueing a second one — what the schedule
    uses, so a nightly job that is still running when its next turn comes is
    not stacked (the old scheduler's max_instances=1).
    """
    from database.models import Job

    if kind not in KINDS:
        raise ValueError(f"unknown job kind '{kind}'")
    db = _session()
    try:
        if unique:
            mine = requested_by if requested_by.startswith(TEST_TAG) else None
            existing = (_scope(db.query(Job), mine)
                        .filter(Job.kind == kind, Job.status.in_(UNFINISHED))
                        .order_by(Job.created_at).first())
            if existing is not None:
                return str(existing.id)
        job = Job(kind=kind, params=params or {}, requested_by=requested_by, status="queued")
        db.add(job)
        db.commit()
        logger.info(f"[Jobs] queued {kind} ({job.id}) by {requested_by}")
        return str(job.id)
    finally:
        db.close()


def get(job_id: str) -> Optional[dict]:
    from database.models import Job

    db = _session()
    try:
        job = db.get(Job, job_id)
        return to_dict(job) if job else None
    finally:
        db.close()


def latest(kind: str) -> Optional[dict]:
    """The most recent job of a kind — what a batch status endpoint shows."""
    from database.models import Job

    db = _session()
    try:
        job = db.query(Job).filter(Job.kind == kind).order_by(Job.created_at.desc()).first()
        return to_dict(job) if job else None
    finally:
        db.close()


def unfinished(kind: Optional[str] = None, requested_by: Optional[str] = None) -> list:
    from database.models import Job

    db = _session()
    try:
        q = _scope(db.query(Job), requested_by).filter(Job.status.in_(UNFINISHED))
        if kind:
            q = q.filter(Job.kind == kind)
        return [to_dict(j) for j in q.order_by(Job.created_at).all()]
    finally:
        db.close()


def claim(limit: int = 10, requested_by: Optional[str] = None) -> list:
    """Worker side: take queued jobs, oldest first, and mark them running."""
    from database.models import Job

    db = _session()
    try:
        rows = (_scope(db.query(Job), requested_by).filter(Job.status == "queued")
                .order_by(Job.created_at)
                .with_for_update(skip_locked=True).limit(limit).all())
        now = datetime.utcnow()
        for job in rows:
            job.status, job.started_at = "running", now
            job.attempts = (job.attempts or 0) + 1
        db.commit()
        return [to_dict(j) for j in rows]
    finally:
        db.close()


def finish(job_id: str, status: str, *, result=None, error: Optional[str] = None) -> None:
    from database.models import Job

    assert status in FINISHED, status
    db = _session()
    try:
        job = db.get(Job, job_id)
        if job is None:
            return
        job.status, job.finished_at = status, datetime.utcnow()
        job.result, job.error = result, error
        db.commit()
    finally:
        db.close()


def set_progress(job_id: str, progress: dict) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    from database.models import Job

    db = _session()
    try:
        job = db.get(Job, job_id)
        if job is not None:
            job.progress = progress
            flag_modified(job, "progress")
            db.commit()
    finally:
        db.close()


def request_cancel(job_id: str) -> bool:
    """
    Stop a job. A queued one is cancelled on the spot; a running one is flagged
    and the worker cancels it within a second or two. False if it had already
    finished (or doesn't exist).
    """
    from database.models import Job

    db = _session()
    try:
        job = db.query(Job).filter(Job.id == job_id).with_for_update().first()
        if job is None or job.status not in UNFINISHED:
            return False
        if job.status == "queued":
            job.status, job.finished_at, job.error = "cancelled", datetime.utcnow(), "Stopped by user"
        else:
            job.cancel_requested = True
        db.commit()
        return True
    finally:
        db.close()


def cancel_requested(job_ids: Iterable[str]) -> set:
    from database.models import Job

    ids = list(job_ids)
    if not ids:
        return set()
    db = _session()
    try:
        rows = db.query(Job.id).filter(Job.id.in_(ids), Job.cancel_requested.is_(True)).all()
        return {str(r[0]) for r in rows}
    finally:
        db.close()


def requeue(job_ids: Iterable[str]) -> int:
    """
    The worker is shutting down on purpose (a deploy): put its running jobs
    back in the queue without counting the attempt, so the next worker resumes
    them. A job that was asked to stop stays stopped.
    """
    from database.models import Job

    ids = list(job_ids)
    if not ids:
        return 0
    db = _session()
    try:
        n = 0
        for job in db.query(Job).filter(Job.id.in_(ids), Job.status == "running").all():
            if job.cancel_requested:
                job.status, job.finished_at, job.error = "cancelled", datetime.utcnow(), "Stopped by user"
                continue
            job.status, job.started_at = "queued", None
            job.attempts = max(0, (job.attempts or 1) - 1)
            n += 1
        db.commit()
        return n
    finally:
        db.close()


def recover_after_restart(requested_by: Optional[str] = None) -> dict:
    """
    Worker start-up: a job still marked running belonged to a worker that died
    without shutting down. Queue it again, or give up after MAX_ATTEMPTS.
    """
    from database.models import Job

    db = _session()
    try:
        requeued = failed = 0
        for job in _scope(db.query(Job), requested_by).filter(Job.status == "running").all():
            if job.cancel_requested:
                job.status, job.finished_at, job.error = "cancelled", datetime.utcnow(), "Stopped by user"
            elif (job.attempts or 0) >= MAX_ATTEMPTS:
                job.status, job.finished_at = "failed", datetime.utcnow()
                job.error = f"The worker stopped while running this job {job.attempts} times — not retried again."
                failed += 1
            else:
                job.status, job.started_at = "queued", None
                requeued += 1
        db.commit()
        return {"requeued": requeued, "failed": failed}
    finally:
        db.close()


def prune(days: int = 30) -> int:
    """Finished jobs older than `days` — the queue is not an archive."""
    from database.models import Job

    db = _session()
    try:
        n = (_scope(db.query(Job), None).filter(Job.status.in_(FINISHED),
                                  Job.finished_at < datetime.utcnow() - timedelta(days=days))
             .delete(synchronize_session=False))
        db.commit()
        return n
    finally:
        db.close()


# ── Worker heartbeat ─────────────────────────────────────────────────────────

WORKER_ID = "main"
# The worker beats every few seconds; this much silence means it is not running.
ALIVE_WITHIN_S = 30


def beat(started_at: datetime, running_jobs: int) -> None:
    from database.models import WorkerHeartbeat

    db = _session()
    try:
        row = db.get(WorkerHeartbeat, WORKER_ID) or WorkerHeartbeat(worker_id=WORKER_ID)
        row.pid, row.started_at, row.beat_at = os.getpid(), started_at, datetime.utcnow()
        row.running_jobs = running_jobs
        db.merge(row)
        db.commit()
    finally:
        db.close()


def worker_state() -> dict:
    """What the API says about the worker: alive or not, and since when."""
    from database.models import WorkerHeartbeat

    db = _session()
    try:
        row = db.get(WorkerHeartbeat, WORKER_ID)
        if row is None or row.beat_at is None:
            return {"alive": False, "beat_at": None, "seconds_since_beat": None, "running_jobs": 0}
        age = (datetime.utcnow() - row.beat_at).total_seconds()
        return {"alive": age <= ALIVE_WITHIN_S, "beat_at": row.beat_at.isoformat() + "Z",
                "seconds_since_beat": round(age), "running_jobs": row.running_jobs or 0,
                "started_at": row.started_at.isoformat() + "Z" if row.started_at else None}
    finally:
        db.close()
