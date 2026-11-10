"""
Run history in Postgres, so the API can show what the worker is doing
(Phase 3, Nov 2026).

The worker hands every ScoutController RunRecord to save() when it is created,
when its status changes and every couple of seconds while it runs (live
counters). status() rebuilds, from those rows, the exact payload
ScoutController.status() used to return in-process — GET /ingestion/status and
every dashboard view that reads it see no difference.
"""
import logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

# Rows kept. The dashboard shows 10; the rest is headroom for looking back.
KEEP = 500
_FINISHED = ("completed", "failed", "skipped", "cancelled")


def _session():
    from database.connection import SessionLocal
    return SessionLocal()


def save(payload: dict, job_id: Optional[str] = None) -> None:
    """Insert or update one run (payload = RunRecord.to_dict()). Never raises."""
    from database.models import PipelineRun

    try:
        db = _session()
        try:
            row = db.get(PipelineRun, payload["run_id"])
            if row is None:
                row = PipelineRun(run_id=payload["run_id"], created_at=datetime.utcnow())
                db.add(row)
            row.job_id = job_id or row.job_id
            row.kind, row.status = payload.get("kind"), payload.get("status")
            row.payload, row.updated_at = payload, datetime.utcnow()
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning(f"[RunStatus] could not save run {payload.get('run_id')}: {exc}")


def save_record(rec) -> None:
    """ScoutController's on_change hook (installed by the worker)."""
    save(rec.to_dict(), getattr(rec, "job_id", None))


def mark_orphans(reason: str = "The worker restarted while this was running.",
                 run_id_prefix: Optional[str] = None) -> int:
    """
    Worker start-up: runs left queued or running belonged to the previous
    worker process. Marked failed so the dashboard never shows a run that will
    not finish; the job itself is queued again by jobs.recover_after_restart().
    """
    from database.models import PipelineRun

    db = _session()
    try:
        q = db.query(PipelineRun).filter(PipelineRun.status.in_(("queued", "running")))
        # The test suite's runs (run_id "PYTEST…") are its own business.
        q = (q.filter(PipelineRun.run_id.like(f"{run_id_prefix}%")) if run_id_prefix
             else q.filter(~PipelineRun.run_id.like("PYTEST%")))
        rows = q.all()
        now = datetime.utcnow().isoformat()
        for row in rows:
            p = dict(row.payload or {})
            p.update(status="failed", error=reason, ended_at=p.get("ended_at") or now)
            row.payload, row.status, row.updated_at = p, "failed", datetime.utcnow()
        db.commit()
        return len(rows)
    finally:
        db.close()


def job_of(run_id: str) -> Optional[str]:
    from database.models import PipelineRun

    db = _session()
    try:
        row = db.get(PipelineRun, run_id)
        return str(row.job_id) if row is not None and row.job_id else None
    finally:
        db.close()


def current_run_id() -> Optional[str]:
    from database.models import PipelineRun

    db = _session()
    try:
        row = (db.query(PipelineRun).filter(PipelineRun.status == "running")
               .order_by(PipelineRun.created_at.desc()).first())
        return row.run_id if row is not None else None
    finally:
        db.close()


def status(run_id: Optional[str] = None) -> dict:
    """Same shape as ScoutController.status()."""
    from database.models import PipelineRun
    from processing.gpu_lock import gpu_lock

    db = _session()
    try:
        if run_id is not None:
            row = db.get(PipelineRun, run_id)
            return {"run": row.payload if row is not None else None}
        current = (db.query(PipelineRun).filter(PipelineRun.status == "running")
                   .order_by(PipelineRun.created_at.desc()).first())
        # Latest-CREATED finished run, as the in-memory history ordered it.
        last = (db.query(PipelineRun).filter(PipelineRun.status.in_(_FINISHED))
                .order_by(PipelineRun.created_at.desc()).first())
        recent = db.query(PipelineRun).order_by(PipelineRun.created_at.desc()).limit(10).all()
        return {
            "gpu_locked":  gpu_lock.locked(),
            "current_run": current.payload if current is not None else None,
            "last_run":    last.payload if last is not None else None,
            "history":     [r.payload for r in recent],
        }
    finally:
        db.close()


def prune(keep: int = KEEP) -> int:
    from database.models import PipelineRun

    db = _session()
    try:
        cutoff = (db.query(PipelineRun.created_at).order_by(PipelineRun.created_at.desc())
                  .offset(keep).limit(1).scalar())
        if cutoff is None:
            return 0
        n = (db.query(PipelineRun).filter(PipelineRun.created_at <= cutoff,
                                          PipelineRun.status.in_(_FINISHED))
             .delete(synchronize_session=False))
        db.commit()
        return n
    finally:
        db.close()
