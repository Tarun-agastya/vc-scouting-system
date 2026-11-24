"""
Live source registry API — Phase S (dynamic sources).

Lets non-technical staff add or remove intelligence sources without touching
a file or writing code. Every write goes through config/source_loader.py, which
validates the entry and appends it to config/sources.yaml using a
comment-preserving round-trip — the next ingestion run picks it up with no
restart needed.

Phase R-2 (31 Jul) adds the SiteProfile endpoints below: what the adaptive
pipeline's structural inspector has LEARNED about each source, kept separate
from the human-authored registry above (probing must never silently overwrite
a hand edit). Nothing in the live crawl path reads these yet — that's R-4 —
so today they only power the dashboard's Shape/Recall columns and the manual
Re-inspect / pin / batch-profile actions.
"""
import logging
from typing import List, Optional
from fastapi import APIRouter, HTTPException, Depends
from api.identity import require_reason
from pydantic import BaseModel

from config.source_loader import (
    SourceType,
    CrawlStrategy,
    Priority,
    add_rss_feed,
    add_web_source,
    delete_source,
    get_rss_feeds,
    get_web_sources,
    get_newsletter_senders,
    get_newsletter_search_terms,
)
from processing.site_profile_store import (
    list_profiles,
    probe_and_store,
    set_pinned,
)

router = APIRouter()
logger = logging.getLogger(__name__)


# ── Request Models ────────────────────────────────────────────────────────────

class RSSFeedRequest(BaseModel):
    name: str
    url: str
    region: str = "europe"
    type: str = "news"


class WebSourceRequest(BaseModel):
    source_id:       str
    source_name:     str
    source_type:     SourceType
    location:        str = "Global"
    primary_url:     str
    crawl_strategy:  CrawlStrategy = CrawlStrategy.WEBSITE_SCRAPE
    crawl_frequency: str = "weekly"
    priority:        Priority = Priority.MEDIUM


class ReinspectRequest(BaseModel):
    source_id: Optional[str] = None
    url: Optional[str] = None


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("")
def list_sources():
    """
    Everything currently in config/sources.yaml — read fresh on every call.
    Powers the dashboard's source-management page.
    """
    return {
        "rss_feeds": get_rss_feeds(),
        "web_sources": [s.model_dump(mode="json") for s in get_web_sources()],
        "newsletter_senders": get_newsletter_senders(),
        "newsletter_search_terms": get_newsletter_search_terms(),
    }


@router.post("/rss")
def add_rss_feed_route(request: RSSFeedRequest):
    """Add a new RSS feed to config/sources.yaml."""
    try:
        entry = add_rss_feed(request.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"status": "ok", "feed": entry.model_dump()}


@router.post("/web")
def add_web_source_route(request: WebSourceRequest):
    """
    Add a new web source (accelerator / incubator / university hub / etc.)
    to config/sources.yaml. source_id must be unique.
    """
    try:
        entry = add_web_source(request.model_dump(mode="json"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"status": "ok", "source": entry.model_dump(mode="json")}


@router.delete("/rss", dependencies=[Depends(require_reason)])
def delete_rss_feed_route(url: str):
    """Remove an RSS feed from config/sources.yaml by its URL (27 Oct 2026 —
    feeds could be added from the dashboard but never removed)."""
    from config.source_loader import delete_rss_feed, _read_document

    entry = next((e for e in (_read_document().get("rss_feeds") or []) if e.get("url") == url), None)
    if not delete_rss_feed(url):
        raise HTTPException(status_code=404, detail="No RSS feed with that URL")
    _to_trash("rss_feed", url, (entry or {}).get("name") or url, entry or {"url": url})
    return {"status": "ok", "deleted": url}


def _to_trash(kind: str, item_id: str, name: str, entry: dict) -> None:
    """A removed config entry goes to the trash, so it can be put back."""
    from database.connection import SessionLocal
    from processing import trash

    db = SessionLocal()
    try:
        trash.put(db, kind, item_id, name, entry)
        db.commit()
    finally:
        db.close()


@router.delete("/web/{source_id}", dependencies=[Depends(require_reason)])
def delete_web_source_route(source_id: str):
    """Remove a web source from config/sources.yaml by its source_id — to the trash."""
    from config.source_loader import _read_document

    entry = next((e for e in (_read_document().get("web_sources") or []) if e.get("source_id") == source_id), None)
    removed = delete_source(source_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"source_id '{source_id}' not found")
    _to_trash("web_source", source_id, (entry or {}).get("source_name") or source_id, entry or {})
    return {"status": "ok", "deleted": source_id}


# ── SiteProfile routes (Phase R-2) ──────────────────────────────────────────

def _profile_to_dict(row) -> dict:
    return {
        "id": str(row.id),
        "domain": row.domain,
        "url_pattern": row.url_pattern,
        "source_id": row.source_id,
        "page_shape": row.page_shape,
        "text_extraction": row.text_extraction,
        "chunking_mode": row.chunking_mode,
        "needs_render": row.needs_render,
        "paginate": row.paginate,
        "follow_detail_links": row.follow_detail_links,
        "detail_link_pattern": row.detail_link_pattern,
        "bypass_candidate_filter": row.bypass_candidate_filter,
        "expected_entity_count": row.expected_entity_count,
        "strategy_source": row.strategy_source,
        "confidence": row.confidence,
        "reason": row.reason,
        "probe_version": row.probe_version,
        "probed_at": row.probed_at.isoformat() if row.probed_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "status": row.status,
        "flag_reason": row.flag_reason,
        "last_expected": row.last_expected,
        "last_extracted": row.last_extracted,
        "recall_ratio": row.recall_ratio,
        "consecutive_shortfalls": row.consecutive_shortfalls,
    }


@router.get("/profiles")
def list_site_profiles():
    """Every learned SiteProfile — powers the dashboard's Shape/Recall columns."""
    return {"profiles": [_profile_to_dict(r) for r in list_profiles()]}


@router.post("/profiles/reinspect")
async def reinspect_source(request: ReinspectRequest):
    """
    Force a fresh probe of one source (by registry source_id, or an ad-hoc
    URL) right now, bypassing the TTL/version cache. A pinned profile is
    left untouched — unpin it first to let a probe change its strategy.
    """
    url = request.url
    if not url and request.source_id:
        match = [s for s in get_web_sources() if s.source_id == request.source_id]
        if not match:
            raise HTTPException(status_code=404, detail=f"source_id '{request.source_id}' not found")
        url = match[0].primary_url
    if not url:
        raise HTTPException(status_code=422, detail="source_id or url is required")

    try:
        row = await probe_and_store(url, force=True)
    except Exception as exc:
        logger.error(f"[SiteProfile] re-inspect failed for {url}: {exc}")
        raise HTTPException(status_code=502, detail=f"probe failed: {exc}")
    return {"status": "ok", "profile": _profile_to_dict(row)}


@router.post("/profiles/{profile_id}/pin")
def pin_site_profile(profile_id: str):
    """Freeze a profile's strategy — never auto-re-probed or auto-overwritten.
    The dashboard equivalent of the old sources.yaml render_mode: 'always'."""
    row = set_pinned(profile_id, True)
    if row is None:
        raise HTTPException(status_code=404, detail="profile not found")
    return {"status": "ok", "profile": _profile_to_dict(row)}


@router.post("/profiles/{profile_id}/unpin")
def unpin_site_profile(profile_id: str):
    row = set_pinned(profile_id, False)
    if row is None:
        raise HTTPException(status_code=404, detail="profile not found")
    return {"status": "ok", "profile": _profile_to_dict(row)}


# In-memory progress for the batch-profile action — lightweight on purpose.
# This doesn't touch the GPU mutex (R-2 is deterministic-only, no LLM), so it
# doesn't need scout_controller's RunRecord machinery; the frontend polls
# batch-status the same way it polls /ingestion/status for a real run.
_IDLE_BATCH = {
    "running": False, "total": 0, "done": 0, "failed": 0,
    "current_url": None, "started_at": None, "finished_at": None,
}


@router.post("/profiles/batch")
def batch_profile_sources():
    """
    "Profile all sources" — probes every registered web source once, fire-
    and-forget. The cheapest possible generalization check: 22 real sources
    classified at zero extraction cost, no LLM, no GPU mutex.

    A job for the worker (worker/handlers.profile_sources) since the API/worker
    split, so restarting the API no longer abandons it half-way.
    """
    from processing import jobs

    if jobs.unfinished("profile_sources"):
        raise HTTPException(status_code=409, detail="A profiling batch is already running")
    urls = [s.primary_url for s in get_web_sources()]
    job_id = jobs.enqueue("profile_sources", {"urls": urls})
    return {"status": "started", "total": len(urls), "job_id": job_id}


@router.get("/profiles/batch-status")
def batch_profile_status():
    from processing import jobs

    job = jobs.latest("profile_sources")
    if job is None:
        return dict(_IDLE_BATCH)
    if job["progress"]:
        state = dict(job["progress"])
        # A job that ended without writing its last progress (failed, stopped)
        # must not read as running for ever.
        if job["status"] not in jobs.UNFINISHED:
            state["running"] = False
            state["finished_at"] = state.get("finished_at") or job["finished_at"]
        return state
    # Queued, not started yet: show it as running so the page starts polling.
    return dict(_IDLE_BATCH, running=job["status"] in jobs.UNFINISHED,
                total=len(job["params"].get("urls") or []), started_at=job["created_at"],
                finished_at=job["finished_at"])
