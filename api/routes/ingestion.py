import logging
from typing import Optional, List
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()
logger = logging.getLogger(__name__)


# ── Request Models ────────────────────────────────────────────────────────────

class RSSIngestionRequest(BaseModel):
    feed_urls: Optional[List[str]] = None  # reserved; controller runs all default feeds
    max_entries: int = 50


class ScrapeRequest(BaseModel):
    url: str
    source_type: str = "accelerator"  # accelerator | incubator | university | general


class TargetedRequest(BaseModel):
    """
    The agent's lever (Phase 4). Provide exactly one target:
      - kind="rss" or kind="newsletter" for those whole-source sweeps, OR
      - source_id matching a config/source_registry entry, OR
      - url for an ad-hoc web scrape.
    """
    kind:        Optional[str] = None        # "rss" | "newsletter"
    source_id:   Optional[str] = None        # registry source_id
    url:         Optional[str] = None         # ad-hoc URL
    source_type: str = "general"


# ── Routes ────────────────────────────────────────────────────────────────────
# Every ingestion path is a job for the worker process (processing/jobs.py,
# worker/handlers.py), which runs it through scout_controller so the GPU mutex
# still serializes all heavy LLM work. The endpoint returns as soon as the job
# is queued; restarting the API no longer touches a running sweep.

def _queue(kind: str, params: Optional[dict] = None) -> str:
    from processing import jobs
    return jobs.enqueue(kind, params or {}, requested_by="dashboard")

@router.post("/rss")
async def ingest_rss_feeds(request: RSSIngestionRequest):
    """
    Trigger RSS ingestion through the controller (queues on the GPU mutex).

    Chained (Phase AR-1, 12 Aug 2026): whatever this run extracts is
    followed immediately by a local-only recheck (H-3, no search call, no
    external quota) — same-day verification instead of waiting for the
    03:00 nightly job.
    """
    job_id = _queue("rss", {"max_entries": request.max_entries})
    return {"status": "started", "job_id": job_id, "message": "RSS ingestion queued via controller"}


@router.post("/scrape")
async def scrape_website(request: ScrapeRequest):
    """Scrape a single source URL through the controller."""
    # Chained (Phase X-4): name-only stubs this scrape produces are web-verified
    # immediately after it finishes, rather than waiting for the nightly job.
    job_id = _queue("scrape", {"url": request.url, "source_type": request.source_type})
    return {
        "status": "started", "job_id": job_id,
        "message": f"Scraping {request.url} as '{request.source_type}' (queued via controller)",
    }


@router.post("/scrape-accelerators")
async def scrape_all_accelerators():
    """Scrape all HIGH-priority accelerator/incubator/hub pages, sequentially."""
    job_id = _queue("scrape_accelerators")
    return {"status": "started", "job_id": job_id, "message": "Accelerator/hub sweep queued via controller"}


@router.post("/scrape-universities")
async def scrape_universities():
    """Scrape all HIGH-priority university hub pages, sequentially."""
    job_id = _queue("scrape_universities")
    return {"status": "started", "job_id": job_id, "message": "University hub sweep queued via controller"}


@router.post("/newsletters")
async def ingest_newsletters(days: int = 90, max_messages: int = 50):
    """
    Trigger Gmail newsletter ingestion through the controller.

    days=90 (default, raised from 14 on 16 Aug 2026). The 14-day window was
    silently losing mail: measured live that day, the mailbox held 103
    messages spanning June-August but only 32 were reachable at days=14, and
    all 29 June newsletters had never been ingested at all. Newsletters are
    the richest source this pipeline has, so that was the worst place for a
    quiet drop.

    90 days is affordable because the already-seen check now happens before
    any body fetch or LLM call — the ingestor resolves Message-IDs with one
    header-only pass and skips known ones — so a wider window costs a cheap
    header fetch, not a re-ingestion.

    Pass a larger value (e.g. days=3650) to sweep the whole mailbox. Safe to
    re-run at any size; already-ingested messages are always skipped, now by
    stable Message-ID rather than a mailbox-scoped IMAP UID.
    """
    # Chained (Phase AR-1, 12 Aug 2026) — same reasoning as /ingestion/rss above.
    job_id = _queue("newsletters", {"max_messages": max_messages, "days": days})
    window = f"routine {days}-day" if days <= 90 else f"backfill, {days}-day"
    return {"status": "started", "job_id": job_id, "message": f"Gmail newsletter ingestion queued ({window} window)"}


@router.post("/run-all")
async def run_full_ingestion():
    """Run the big sweep: RSS → accelerators → universities → newsletters."""
    job_id = _queue("run_all")
    return {"status": "started", "job_id": job_id, "message": "Full ingestion sweep queued via controller"}


@router.post("/targeted")
async def ingest_targeted(request: TargetedRequest):
    """
    The agent's command lever: run ONE focused ingestion under the mutex and
    return a run_id. Poll GET /ingestion/status?run_id=<id> until it finishes.

    The run_id is chosen here and handed to the worker, and a queued
    placeholder is written at once, so polling works from the first second.
    """
    from uuid import uuid4
    from processing import run_status
    from processing.scout_controller import ScoutController

    try:
        ScoutController.check_targeted(request.kind, request.source_id, request.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    run_id = str(uuid4())
    job_id = _queue("targeted", {"kind": request.kind, "source_id": request.source_id,
                                 "url": request.url, "source_type": request.source_type,
                                 "run_id": run_id})
    run_status.save({"run_id": run_id, "kind": request.kind or "web",
                     "source": request.url or request.source_id or request.kind, "status": "queued",
                     "started_at": None, "ended_at": None, "error": None, "metrics": {},
                     "batch_id": None, "batch_index": None, "batch_total": None}, job_id)
    return {"status": "started", "run_id": run_id, "job_id": job_id}


@router.post("/stop")
async def stop_ingestion(run_id: Optional[str] = None):
    """
    Cancel the currently-running ingestion (or a specific run_id). Best-effort
    — see ScoutController.stop_run's docstring for the honest limitation
    around an Ollama call already in flight. Returns 409 if there was
    nothing to stop (already finished, or nothing running).

    Stops the whole JOB the run belongs to, as stop_run always did: a sweep's
    sources share one task, so stopping one source stops the sweep.
    """
    from processing import jobs, run_status

    target = run_id or run_status.current_run_id()
    job_id = run_status.job_of(target) if target else None
    if not job_id or not jobs.request_cancel(job_id):
        raise HTTPException(status_code=409, detail="No run in progress to stop")
    return {"status": "stopping"}


@router.get("/status")
async def ingestion_status(run_id: Optional[str] = None):
    """
    Controller state: current run, last finished run, recent history, and GPU
    mutex state. Pass ?run_id=<id> to fetch a single run (for polling targeted
    requests). Also includes the current vector-DB startup count, the queue,
    and whether the worker is alive — without it nothing queued will run.
    """
    from processing import jobs, run_status

    payload = run_status.status(run_id=run_id)

    if run_id is None:
        payload["worker"] = jobs.worker_state()
        payload["queued_jobs"] = [
            {"id": j["id"], "label": j["label"], "status": j["status"], "created_at": j["created_at"]}
            for j in jobs.unfinished()]
        try:
            from vector_db.qdrant_store import qdrant_store
            payload["startups_in_vector_db"] = qdrant_store.get_startup_count()
        except Exception as exc:
            payload["startups_in_vector_db"] = None
            payload["vector_db_error"] = str(exc)

    return payload
