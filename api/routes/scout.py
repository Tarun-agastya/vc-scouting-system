import logging
from typing import Optional, List
from urllib.parse import urlparse
from fastapi import APIRouter, Depends, HTTPException
from api.identity import require_reason
from sqlalchemy.orm import Session
from pydantic import BaseModel, HttpUrl
from database.connection import get_db
from database.models import Startup, ScoutingSession
from processing.deduplicator import name_to_stable_uuid

router = APIRouter()
logger = logging.getLogger(__name__)


# ── Request / Response Models ─────────────────────────────────────────────────

class ScoutRequest(BaseModel):
    query: str
    country: Optional[str] = None
    place: Optional[str] = None      # "dach" | "none" | a country name, like /scout/list
    industry: Optional[str] = None
    funding_stage: Optional[str] = None
    limit: int = 15
    # Phase 16 Sep 2026: split the fast half of a semantic search from the
    # slow half. The vector lookup is ~60ms; the investor-report synthesis is
    # a 14B call that additionally waits on the GPU mutex, so during an
    # ingestion run a single search legitimately blocks for minutes. The
    # dashboard now asks for synthesize=false first to paint the matches
    # immediately, then asks again with synthesize=true to fill in the
    # report. Defaults to True so every existing API caller is unaffected.
    synthesize: bool = True


class StartupAddRequest(BaseModel):
    name: str
    description: str
    industry: Optional[str] = None
    sub_industry: Optional[str] = None
    country: Optional[str] = None
    city: Optional[str] = None
    funding_stage: Optional[str] = None
    website: Optional[str] = None
    source: Optional[str] = "manual"
    tags: Optional[List[str]] = None


class MarkInterestRequest(BaseModel):
    ids: List[str]
    status: Optional[str] = None  # "interested" | "not_interested" | None (clears it back to unset)


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post("/search")
async def search_startups(request: ScoutRequest, db: Session = Depends(get_db)):
    """
    Semantic search over the startup database.
    Returns AI-synthesized investor report + raw startup list.

    `synthesize=false` returns the matches WITHOUT the report and without
    touching Ollama or the GPU mutex — the fast half, ~60ms. The dashboard
    calls it that way first so results appear immediately, then calls again
    with synthesize=true for the report. Default stays true.

    Both the embedding call and the reasoning-model synthesis are synchronous
    (blocking) Ollama calls — dispatched via run_in_executor so they never
    block FastAPI's event loop (previously a single search request would
    freeze the ENTIRE API — every other request, including simple keyword
    search and ingestion-status polling — for up to 120s). The synthesis
    call additionally acquires the GPU mutex so it never fights a concurrent
    ingestion run for the same Ollama backend — it politely waits its turn
    instead of racing and timing out.
    """
    import asyncio
    from embeddings.embedder import embedder
    from vector_db.qdrant_store import qdrant_store
    from reasoning.qwen_client import qwen_client
    from processing.scout_controller import scout_controller

    loop = asyncio.get_event_loop()

    try:
        query_vector = await loop.run_in_executor(None, embedder.embed, request.query)

        filters: dict = {}
        if request.country:
            filters["country"] = request.country
        elif request.place:
            filters["country"] = _stored_countries(db, request.place)
        if request.industry:
            filters["industry"] = request.industry
        if request.funding_stage:
            filters["funding_stage"] = request.funding_stage

        results = qdrant_store.search_startups(
            query_vector=query_vector,
            limit=request.limit,
            filters=filters if filters else None,
        )

        startups = [r.payload for r in results]

        if startups and not request.synthesize:
            # Fast path: matches only. Deliberately does not touch Ollama or
            # the GPU mutex at all, so it stays responsive mid-ingestion.
            ai_analysis = None
        elif startups:
            async with scout_controller.gpu_mutex:
                ai_analysis = await loop.run_in_executor(
                    None, qwen_client.synthesize_scout_results, request.query, startups
                )
        else:
            ai_analysis = (
                "No matching startups found in the database. "
                "Try running /ingestion/rss or /ingestion/run-all to populate the database first."
            )

        # Log session. Only the synthesizing call is logged: the dashboard
        # issues two requests per search (fast matches, then the report) and
        # logging both would double-count every dashboard search in the
        # session history.
        if not request.synthesize:
            return {
                "query": request.query,
                "total_found": len(startups),
                "startups": startups,
                "ai_analysis": None,
            }

        session = ScoutingSession(
            query=request.query,
            filters=filters or {},
            results=startups[:5],  # Save only top-5 to avoid bloating DB
            result_count=len(startups),
            source="api",
        )
        db.add(session)
        db.commit()

        return {
            "query": request.query,
            "total_found": len(startups),
            "startups": startups,
            "ai_analysis": ai_analysis,
        }

    except Exception as exc:
        logger.error(f"[Scout] Search failed: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/add-startup")
def add_startup(
    request: StartupAddRequest,
):
    """
    Manually add a startup to PostgreSQL and Qdrant.

    Uses the same deduplication pipeline as automated ingestion:
      fingerprint = sha256(normalized_name | domain)
      stable UUID  = uuid5(NAMESPACE_URL, fingerprint)

    If the startup already exists, its record is enriched and
    source_history is extended rather than creating a duplicate row.
    AI analysis runs in the worker after the response is returned.
    """
    from processing.storage import upsert_startup

    # Derive the stable ID up-front so we can return it in error responses too
    stable_id = name_to_stable_uuid(request.name, request.website or "")
    if not stable_id:
        raise HTTPException(status_code=422, detail="Startup name is required")
    from processing import scope
    if not scope.in_scope(request.country, request.city):
        raise HTTPException(status_code=422, detail="HubDrive only keeps startups from Germany, Austria and "
                                                    "Switzerland. Correct the country if this one is based there.")

    try:
        record_id, _ = upsert_startup(
            startup=request.model_dump(),
            source=request.source or "manual",
            source_url=request.website or "",
        )
    except Exception as exc:
        logger.error(f"[Scout] /add-startup failed for '{request.name}': {exc}")
        raise HTTPException(status_code=500, detail=str(exc))

    if record_id is None:
        # upsert_startup returns None when the embedder (Ollama) is unreachable
        raise HTTPException(
            status_code=503,
            detail="Could not store startup — is Ollama running?",
        )

    # AI analysis in the worker (does not block the response, and is not lost
    # if the API restarts before it finishes — it used to be a FastAPI
    # background task in this process).
    from processing import jobs
    jobs.enqueue("ai_analysis", {"startup_id": str(record_id)})

    return {
        "status": "ok",
        "id": record_id,
        "message": "Startup saved. AI analysis running in background.",
    }


@router.get("/startup/{startup_id}")
def get_startup(startup_id: str, db: Session = Depends(get_db)):
    """Retrieve a single startup by ID (full record, for the detail/edit view)."""
    s = db.query(Startup).filter(Startup.id == startup_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Startup not found")
    return {
        "id": str(s.id),
        "name": s.name,
        "short_description": s.short_description,
        "description": s.description,
        "website": s.website,
        "industry": s.industry,
        "sub_industry": s.sub_industry,
        "tech_cluster": s.tech_cluster,
        "country": s.country,
        "city": s.city,
        "address": s.address,
        "funding_stage": s.funding_stage,
        "founded_year": s.founded_year,
        "founded_year_status": s.founded_year_status,
        "founded_year_source_url": s.founded_year_source_url,
        "founded_year_evidence": s.founded_year_evidence,
        "employee_count": s.employee_count,
        "contact_info": s.contact_info,
        "linkedin": s.linkedin,
        "tags": s.tags or [],
        "ai_summary": s.ai_summary,
        "enrichment_score": s.enrichment_score,
        "score_tier": s.score_tier,
        "source_confidence": s.source_confidence,
        "score_breakdown": s.score_breakdown,
        "source": s.source,
        "source_url": s.source_url,
        "source_history": s.source_history or [],
        "extracted_at": s.extracted_at,
        "created_at": s.created_at,
        "updated_at": s.updated_at,
        "verification_status": s.verification_status or "unverified",
        "verification_notes": s.verification_notes,
        "verification_evidence": s.verification_evidence,
        "verified_at": s.verified_at,
        "source_excerpt": s.source_excerpt,
    }


@router.patch("/startup/{startup_id}")
def edit_startup(startup_id: str, changes: dict, db: Session = Depends(get_db)):
    """
    Apply a manual staff edit directly to a startup (data-stewardship: a human
    editing IS the reviewer, so this applies immediately — unlike the pipeline,
    which stages). Records the edit in source_history and re-indexes Qdrant.
    Only whitelisted fields may be changed.
    """
    from sqlalchemy.orm.attributes import flag_modified
    from datetime import datetime

    s = db.query(Startup).filter(Startup.id == startup_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Startup not found")

    editable = {
        "name", "short_description", "description", "website", "industry",
        "sub_industry", "tech_cluster", "country", "city", "address",
        "funding_stage", "founded_year", "employee_count", "contact_info",
        "linkedin", "tags",
        "business_model", "is_gmbh",         # Phase Q1
        "interest_status",                    # Phase Q3 — single-record marking reuses this same apply-directly path
    }
    applied = {}
    for field, value in (changes or {}).items():
        if field not in editable:
            continue
        setattr(s, field, value)
        applied[field] = value
    if "founded_year" in applied:               # typed by a person: never overwritten
        s.founded_year_status = "manual" if s.founded_year else None

    if not applied:
        raise HTTPException(status_code=422, detail="No editable fields supplied")

    # Audit the manual edit in source_history
    history = list(s.source_history or [])
    history.append({
        "source": "manual-edit",
        "source_name": "Team edit (dashboard)",
        "fields": list(applied.keys()),
        "extracted_at": datetime.utcnow().isoformat(),
    })
    s.source_history = history
    flag_modified(s, "source_history")
    s.updated_at = datetime.utcnow()
    db.commit()

    # Re-index in Qdrant so search reflects the edit
    try:
        from api.routes.reviews import _reindex
        _reindex(db, s)
    except Exception as exc:
        logger.warning(f"[Scout] Re-index after edit failed for {startup_id}: {exc}")

    return {"status": "ok", "id": startup_id, "applied": applied}


@router.post("/startup/{startup_id}/web-verify")
def web_verify_startup(startup_id: str, db: Session = Depends(get_db)):
    """
    Browse's "Verify now" for ONE startup: queues a web check in the worker
    and returns at once. Until 24 Nov 2026 the check ran here, inside the
    request, for up to five minutes — so leaving the page threw the answer
    away, and while a sweep held the AI the request timed out before it was
    even started (Willidrop, tried several times on the 23 Nov sweep day).

    The worker runs the same path as "Web-verify selected"
    (processing/web_verifier.web_verify_ids): empty fields are filled with
    the value and its source, a value that contradicts a stored one goes to
    the Review Inbox. GET on this path reports progress and the outcome.
    """
    from processing import jobs

    if not db.query(Startup.id).filter(Startup.id == startup_id).first():
        raise HTTPException(status_code=404, detail="Startup not found")
    running = _web_check_job(startup_id, unfinished_only=True)
    if running:
        return {"status": running["status"], "job_id": running["id"]}
    job_id = jobs.enqueue("web_verify_selected", {"ids": [startup_id]})
    return {"status": "queued", "job_id": job_id}


@router.get("/startup/{startup_id}/web-verify")
def web_verify_status(startup_id: str, db: Session = Depends(get_db)):
    """The startup's latest web check: whether one is queued or running, and
    what the last finished one found — filled fields, changes waiting in the
    Review Inbox, the summary and the pages it read."""
    from database.models import DuplicateReview
    from processing.web_verifier import _WEB_VERIFIED_REASONS

    s = db.query(Startup).filter(Startup.id == startup_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Startup not found")
    job = _web_check_job(startup_id)
    ev = s.verification_evidence or {}
    result = None
    if ev.get("reason") in _WEB_VERIFIED_REASONS:
        verdict = ev.get("web_verdict") or {}
        waiting = (db.query(DuplicateReview)
                   .filter(DuplicateReview.master_id == s.id, DuplicateReview.status == "pending",
                           DuplicateReview.review_type == "field_update",
                           DuplicateReview.source == "web_verification").all())
        result = {
            "checked_at": s.verified_at.isoformat() if s.verified_at else None,
            "identity_match": verdict.get("identity_match", True),
            "summary": verdict.get("summary") or s.verification_notes or "",
            "filled": ev.get("auto_filled") or {},
            "waiting": {f: c for r in waiting for f, c in (r.proposed_changes or {}).items()},
            "sources": [{"title": r.get("title", ""), "url": r.get("url", ""), "own_site": bool(r.get("own_site"))}
                        for r in ev.get("search_results") or []],
        }
    return {"job": job and {k: job[k] for k in ("id", "status", "created_at", "started_at",
                                                 "finished_at", "error", "result")},
            "result": result}


def _web_check_job(startup_id: str, unfinished_only: bool = False):
    """The newest "Verify now" job for this one startup, if any (last 7 days)."""
    from datetime import datetime, timedelta
    from database.models import Job
    from processing import jobs
    from database.connection import SessionLocal

    db = SessionLocal()
    try:
        q = db.query(Job).filter(Job.kind == "web_verify_selected",
                                 Job.created_at > datetime.utcnow() - timedelta(days=7))
        if unfinished_only:
            q = q.filter(Job.status.in_(jobs.UNFINISHED))
        for j in q.order_by(Job.created_at.desc()).limit(200):
            if (j.params or {}).get("ids") == [startup_id]:
                return jobs.to_dict(j)
        return None
    finally:
        db.close()


def _compare_row_dict(s: Startup) -> dict:
    return {
        "id": str(s.id), "name": s.name, "industry": s.industry, "tech_cluster": s.tech_cluster,
        "city": s.city, "country": s.country, "funding_stage": s.funding_stage,
        "employee_count": s.employee_count, "enrichment_score": s.enrichment_score,
        "score_tier": s.score_tier, "verification_status": s.verification_status or "unverified",
        "website": s.website, "description": s.description, "short_description": s.short_description,
    }


@router.post("/startup/{startup_id}/compare")
async def compare_startup(startup_id: str, limit: int = 5, db: Session = Depends(get_db)):
    """
    Phase P-4: "compare similar startups" — for a target startup, find
    others in the database doing basically the same thing (vector-neighbour
    retrieval on the target's own embedding, the same primitive
    processing/matcher.py::_block_candidates uses for dedup blocking) plus a
    short AI verdict on which is the stronger candidate to suggest to a
    stakeholder. Computed on demand, never stored — same "always fresh"
    stance as thesis relevance (Phase V-3).

    Table is deterministic and always returned; the AI verdict degrades to
    a note (never blocks the response) if Ollama is unreachable.
    """
    import asyncio
    from vector_db.qdrant_store import qdrant_store
    from processing.scout_controller import scout_controller
    from reasoning.qwen_client import qwen_client

    target = db.query(Startup).filter(Startup.id == startup_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Startup not found")

    loop = asyncio.get_event_loop()
    vectors = await loop.run_in_executor(None, qdrant_store.get_vectors, [startup_id])
    target_vector = vectors.get(startup_id)
    if not target_vector:
        raise HTTPException(
            status_code=404,
            detail="No vector on file for this startup yet — it may not be indexed. Try again shortly.",
        )

    hits = await loop.run_in_executor(
        None, lambda: qdrant_store.search_startups(target_vector, limit=limit + 1)
    )
    # +1 above to absorb the target itself (always its own nearest neighbour,
    # cosine=1.0) — drop it here rather than ask Qdrant to exclude by id.
    neighbour_ids = [str(h.id) for h in hits if str(h.id) != str(target.id)][:limit]

    similar_rows = db.query(Startup).filter(Startup.id.in_(neighbour_ids)).all() if neighbour_ids else []
    order = {sid: i for i, sid in enumerate(neighbour_ids)}  # SQL IN() doesn't preserve similarity order
    similar_rows.sort(key=lambda s: order.get(str(s.id), len(neighbour_ids)))
    similar = [_compare_row_dict(s) for s in similar_rows]

    if not similar:
        return {
            "target": _compare_row_dict(target), "similar": [],
            "ai_verdict": "No similar startups found in the database yet.",
        }

    fallback_verdict = "AI verdict unavailable right now (Ollama busy or unreachable) — the table above is still accurate."
    try:
        async with scout_controller.gpu_mutex:
            ai_verdict = await loop.run_in_executor(
                None, qwen_client.compare_startups, _compare_row_dict(target), similar
            )
        # Found live 29 Jul: a too-tight max_tokens let the model exhaust its
        # whole budget inside <think>...</think> and return "" — no
        # exception, so this can't rely on the except block below. Treat an
        # empty result the same as a failure rather than showing a blank
        # verdict silently.
        if not (ai_verdict or "").strip():
            logger.warning(f"[Scout] Compare AI verdict was empty for '{target.name}' ({startup_id})")
            ai_verdict = fallback_verdict
    except Exception as exc:
        logger.warning(f"[Scout] Compare AI verdict failed for '{target.name}' ({startup_id}): {exc}")
        ai_verdict = fallback_verdict

    return {"target": _compare_row_dict(target), "similar": similar, "ai_verdict": ai_verdict}


@router.post("/mark-interest")
def mark_interest(request: MarkInterestRequest, db: Session = Depends(get_db)):
    """
    Phase Q3: bulk Interested/Not Interested marking from Browse's
    selection toolbar (single-record marking reuses PATCH /scout/startup/{id}
    instead — interest_status is just another editable field there).

    Always a direct write (no LLM, no staging, no GPU mutex — this is a
    human's explicit judgment call, cheap enough to apply inline) and never
    hides anything: a "not_interested" row stays fully visible/editable
    everywhere, only badged + filterable, same philosophy as every other
    priority/status signal in this pipeline.
    """
    from datetime import datetime
    from api.routes.reviews import _reindex

    if request.status not in (None, "interested", "not_interested"):
        raise HTTPException(
            status_code=422,
            detail="status must be 'interested', 'not_interested', or null",
        )
    if not request.ids:
        raise HTTPException(status_code=422, detail="ids must not be empty")

    rows = db.query(Startup).filter(Startup.id.in_(request.ids)).all()
    found_ids = {str(r.id) for r in rows}

    for r in rows:
        r.interest_status = request.status
        r.updated_at = datetime.utcnow()
    db.commit()

    for r in rows:
        try:
            _reindex(db, r)
        except Exception as exc:
            logger.warning(f"[Scout] Re-index after mark-interest failed for {r.id}: {exc}")

    missing = [i for i in request.ids if i not in found_ids]
    return {"status": "ok", "updated": len(rows), "missing": missing}


@router.get("/startup/{startup_id}/history")
def startup_history(startup_id: str, limit: int = 60, field: str = None,
                          db: Session = Depends(get_db)):
    """
    What changed about this record, newest first.

    Distinct from `source_history`, which says where the record was SEEN.
    This says what was altered, when, and by what — a crawl, an approved
    review, a merge, an undo. Empty for anything that has not changed since
    the change log shipped; there is no backfill, because the information to
    backfill it with was never kept.

    `field` narrows it to one column — what the Review Inbox's per-field
    history toggle reads, so a reviewer can see that field's own past
    without leaving the review screen.
    """
    from processing.change_log import history_for

    if not db.query(Startup).filter(Startup.id == startup_id).first():
        raise HTTPException(status_code=404, detail="Startup not found")
    return {"startup_id": startup_id, "field": field,
            "history": history_for(db, startup_id, limit, field=field)}


@router.get("/excluded")
def list_excluded(db: Session = Depends(get_db)):
    """Names/domains on the not-a-startup block list (processing/exclusions.py)."""
    from database.models import ExcludedEntity
    rows = db.query(ExcludedEntity).order_by(ExcludedEntity.created_at.desc()).all()
    return {"excluded": [{"id": str(r.id), "name": r.name, "domain": r.domain, "reason": r.reason,
                          "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]}


@router.delete("/excluded/{entity_id}", dependencies=[Depends(require_reason)])
def allow_again(entity_id: str, db: Session = Depends(get_db)):
    """Take an entry off the block list: it may be ingested again from the next crawl."""
    from database.models import ExcludedEntity
    r = db.query(ExcludedEntity).filter(ExcludedEntity.id == entity_id).first()
    if r is None:
        raise HTTPException(status_code=404, detail="Not on the block list")
    name = r.name
    db.delete(r)
    db.commit()
    return {"status": "allowed", "name": name}


@router.delete("/startup/{startup_id}", dependencies=[Depends(require_reason)])
def delete_startup(startup_id: str, confirm: bool = False, block: bool = False,
                         db: Session = Depends(get_db)):
    """
    Permanently delete a startup from PostgreSQL and Qdrant (manual, staff-driven).

    Safety: without ?confirm=true this returns the record for review instead of
    deleting. With confirm=true it removes the row + its Qdrant point, cleans up
    any related review/suppression rows, and logs the deletion.
    """
    s = db.query(Startup).filter(Startup.id == startup_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Startup not found")

    if not confirm:
        return {
            "status": "confirm_required",
            "message": "Pass ?confirm=true to permanently delete this startup.",
            "startup": {"id": str(s.id), "name": s.name, "website": s.website,
                        "industry": s.industry, "country": s.country},
        }

    from processing import exclusions
    done = exclusions.remove_startup(
        db, startup_id, block=block,
        reason="Not a startup — deleted from Browse" if block else "")
    logger.info(f"[Scout] DELETED startup '{s.name}' ({startup_id}) — manual/staff action, block={block}")
    return {"status": "deleted", "id": startup_id, "name": done["name"] if done else s.name, "blocked": block}


class BulkDelete(BaseModel):
    ids: List[str]
    block: bool = False          # also keep them from being ingested again ("not a startup")


MAX_BULK_DELETE = 500


@router.post("/startups/bulk-delete", dependencies=[Depends(require_reason)])
def bulk_delete_startups(body: BulkDelete, db: Session = Depends(get_db)):
    """
    Delete the startups a person ticked in Browse — the same removal as the
    single DELETE /startup/{id} (row, search-index point, reviews and
    suppressions; a copy of each record goes to backups/deletions), once per
    id. One failing record never stops the rest; the result lists both.
    """
    from processing import exclusions

    ids = list(dict.fromkeys(i.strip() for i in body.ids if i and i.strip()))
    if not ids:
        raise HTTPException(status_code=422, detail="Select at least one startup.")
    if len(ids) > MAX_BULK_DELETE:
        raise HTTPException(status_code=422, detail=f"At most {MAX_BULK_DELETE} at a time.")
    deleted, missing, failed = [], [], []
    for sid in ids:
        try:
            done = exclusions.remove_startup(
                db, sid, block=body.block,
                reason="Not a startup — deleted from Browse (selection)" if body.block else "")
        except Exception as exc:
            db.rollback()
            logger.error(f"[Scout] bulk delete {sid}: {type(exc).__name__}: {exc}")
            failed.append({"id": sid, "error": f"{type(exc).__name__}: {exc}"})
            continue
        if done is None:
            missing.append(sid)
        else:
            deleted.append({"id": sid, "name": done["name"]})
    logger.info(f"[Scout] BULK DELETED {len(deleted)} startup(s), block={body.block}, "
                f"{len(missing)} already gone, {len(failed)} failed")
    return {"status": "deleted", "deleted": deleted, "missing": missing, "failed": failed,
            "blocked": body.block}


def _host(url: Optional[str]) -> str:
    host = urlparse(url if url and "://" in url else f"https://{url or ''}").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _domain_label(source: Optional[str], source_url: Optional[str], website: Optional[str] = None) -> str:
    """
    Human-readable "which website" label for one startup: the registrable
    domain of source_url (e.g. "munich-startup.de") when there is a URL to
    parse, else the coarse source bucket (e.g. "newsletter", "manual") as a
    fallback for sources that were never a specific web page.

    A source_url on the startup's OWN website is not a source site: "Add
    startup" stores the company's homepage there, and until 24 Nov 2026 the
    dropdown listed anymize.ai, noreja.com, voliro.com … as sources with one
    record each. Those fall back to the bucket ("manual") like any other
    hand-added record.
    """
    if source_url and not source_url.startswith("gmail://"):
        host = _host(source_url)
        if not host:
            return source_url
        if not (website and host == _host(website)):
            return host
    return source or "unknown"


def _stored_countries(db: Session, place: str) -> list:
    """Every stored spelling that belongs to `place` (processing/scope.in_place)."""
    from processing import scope
    return [c for (c,) in db.query(Startup.country).distinct() if c is not None and scope.in_place(c, place)]


@router.get("/countries")
def list_countries(db: Session = Depends(get_db)):
    """Browse's country filter: DACH as one, each country once whatever its
    spelling, and the records with no country, each with its count."""
    from collections import Counter
    from sqlalchemy import func
    from processing import scope

    each, dach, none = Counter(), 0, 0
    for value, n in db.query(Startup.country, func.count(Startup.id)).group_by(Startup.country):
        names = scope.countries(value)
        none += 0 if names else n
        dach += n if scope.in_place(value, "dach") else 0
        for name in names:
            each[name] += n
    order = sorted(each, key=lambda c: (c not in scope.DACH_NAMES, -each[c], c))
    return {"dach": dach, "none": none, "countries": [{"name": c, "count": each[c]} for c in order]}


@router.get("/source-sites")
def list_source_sites(db: Session = Depends(get_db)):
    """
    Distinct source websites actually present in the database, with counts —
    NOT the configured registry (see GET /sources for that; a site can be
    configured but never have produced a stored record, or vice versa after
    a config edit). Powers Browse's "source website" filter dropdown, so a
    reviewer can work through one site's extractions at a time for manual
    verification instead of hunting for the right free-text filter value.
    """
    from collections import Counter

    rows = db.query(Startup.source, Startup.source_url, Startup.website).all()
    counts = Counter(_domain_label(source, source_url, website) for source, source_url, website in rows)

    return {
        "sites": [
            {"label": label, "count": count}
            for label, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
    }


@router.get("/suggest")
def suggest_startups(q: str, limit: int = 8, db: Session = Depends(get_db)):
    """Name type-ahead for the ⌘K palette: the best keyword/name matches, no
    meaning search, so it answers in a few milliseconds per keystroke."""
    from processing import startup_search

    if not q.strip():
        return {"results": []}
    return {"results": startup_search.suggest(db, q, limit=max(1, min(limit, 20)))}


@router.get("/overview-stats")
def overview_stats(db: Session = Depends(get_db)):
    """
    The Overview page's tiles and charts, as SQL aggregates over EVERY record.

    The page used to pull the newest 1,000 records (846 KB at 3,500 records)
    every 15 seconds and count them in the browser — so its tier, industry and
    country charts described the newest 1,000 only, and every refresh rebuilt
    the page from scratch. This answers the same questions in about 1 KB.
    """
    from datetime import datetime, timedelta
    from sqlalchemy import func

    now = datetime.utcnow()
    n = func.count(Startup.id)
    total = db.query(n).scalar() or 0
    new_7d = db.query(n).filter(Startup.created_at >= now - timedelta(days=7)).scalar() or 0
    tiers = {tier or "": count for tier, count in db.query(Startup.score_tier, n).group_by(Startup.score_tier)}
    day = func.date(Startup.created_at)
    since = datetime.combine((now - timedelta(days=13)).date(), datetime.min.time())
    by_day = {str(d): count for d, count in
              db.query(day, n).filter(Startup.created_at >= since).group_by(day) if d is not None}

    def top(col, k=6):
        rows = (db.query(col, n).filter(col.isnot(None), col != "")
                .group_by(col).order_by(n.desc(), col).limit(k))
        return [[value, count] for value, count in rows]

    newest = (db.query(Startup.name, Startup.industry, Startup.created_at)
              .order_by(Startup.created_at.desc().nullslast(), Startup.id.desc()).limit(6))
    return {
        "total": total,
        "new_7d": new_7d,
        "tiers": tiers,
        "by_day": by_day,
        "top_industries": top(Startup.industry),
        "top_countries": top(Startup.country),
        "newest": [{"name": name, "industry": industry,
                    "created_at": created.isoformat() if created else None}
                   for name, industry, created in newest],
    }


@router.get("/list")
async def list_startups(
    q: Optional[str] = None,               # keyword: name / summary / description / tags
    industry: Optional[str] = None,
    country: Optional[str] = None,
    place: Optional[str] = None,           # "dach" | "none" | a country name — any spelling (GET /scout/countries)
    city: Optional[str] = None,
    tech_cluster: Optional[str] = None,
    employee_count: Optional[str] = None,
    funding_stage: Optional[str] = None,
    score_tier: Optional[str] = None,
    source: Optional[str] = None,
    source_url: Optional[str] = None,      # filter by the specific site a record was extracted from
    verification_status: Optional[str] = None,   # unverified | verified | flagged (Phase H-2)
    interest_status: Optional[str] = None,       # interested | not_interested | "unset" (Phase Q3)
    business_model: Optional[str] = None,        # B2B | B2C | B2B2C | Unclear (Phase Q1)
    is_gmbh: Optional[bool] = None,               # Phase Q1
    founded_year_min: Optional[int] = None,
    founded_year_max: Optional[int] = None,
    founded: Optional[str] = None,         # missing | unproven | conflict | proven | too_old
    thesis: Optional[str] = None,          # Phase V-3: rank by relevance to this thesis id instead of `sort`
    sort: str = "created_at",              # created_at | extracted_at | name | score | priority | relevance (with q)
    order: str = "desc",                   # asc | desc
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """
    Browse/search startups with rich filters + keyword search (Phase D).
    Powers the team dashboard's Browse & Search page.

    `q` (27 Oct 2026): every word must appear somewhere in the record, umlaut-
    and case-folded, misspelt names still match, and records close in MEANING
    are added — processing/startup_search.py. sort=relevance orders by that
    match; any other sort orders the same matched set by its column. Each row
    carries `match`: name | keyword | fuzzy | related.

    `thesis`: when set, all other filters still apply as an SQL pre-filter,
    but the result order switches from `sort`/`order` to semantic+tag
    relevance against that thesis (Phase V-3) — see processing/thesis_matcher.
    """
    import asyncio
    from sqlalchemy import or_, cast, String

    query = db.query(Startup)
    has_other_filters = any(v not in (None, "") for v in (
        industry, country, place, city, tech_cluster, employee_count, funding_stage, score_tier, source,
        source_url, verification_status, interest_status, business_model, is_gmbh,
        founded_year_min, founded_year_max, founded))

    if industry:       query = query.filter(Startup.industry.ilike(f"%{industry}%"))
    if country:        query = query.filter(Startup.country.ilike(f"%{country}%"))
    if place:
        in_place = Startup.country.in_(_stored_countries(db, place))
        query = query.filter(or_(Startup.country.is_(None), in_place) if place == "none" else in_place)
    if city:           query = query.filter(Startup.city.ilike(f"%{city}%"))
    if tech_cluster:   query = query.filter(Startup.tech_cluster.ilike(f"%{tech_cluster}%"))
    if employee_count: query = query.filter(Startup.employee_count == employee_count)
    if funding_stage:  query = query.filter(Startup.funding_stage.ilike(f"%{funding_stage}%"))
    if score_tier:     query = query.filter(Startup.score_tier == score_tier)
    if source:         query = query.filter(Startup.source.ilike(f"%{source}%"))
    if source_url:
        # Matches both a real site domain ("munich-startup.de") AND a
        # fallback bucket label like "newsletter" (whose rows have no
        # crawlable source_url — see _domain_label) — the /source-sites
        # dropdown can hand back either kind of label.
        query = query.filter(or_(
            Startup.source_url.ilike(f"%{source_url}%"),
            Startup.source.ilike(f"%{source_url}%"),
        ))
    if verification_status: query = query.filter(Startup.verification_status == verification_status)
    if interest_status == "unset":
        query = query.filter(Startup.interest_status.is_(None))
    elif interest_status:
        query = query.filter(Startup.interest_status == interest_status)
    if business_model: query = query.filter(Startup.business_model == business_model)
    if is_gmbh is not None: query = query.filter(Startup.is_gmbh == is_gmbh)
    if founded_year_min is not None: query = query.filter(Startup.founded_year >= founded_year_min)
    if founded_year_max is not None: query = query.filter(Startup.founded_year <= founded_year_max)
    proven = Startup.founded_year_status.in_(("proven", "manual"))
    if founded == "missing":    query = query.filter(Startup.founded_year.is_(None))
    elif founded == "unproven": query = query.filter(Startup.founded_year.isnot(None),
                                                     or_(Startup.founded_year_status.is_(None), ~proven))
    elif founded == "conflict": query = query.filter(Startup.founded_year_status == "conflict")
    elif founded == "proven":   query = query.filter(Startup.founded_year.isnot(None), proven)
    elif founded == "too_old":
        from datetime import date
        from processing.founding_year import max_age_years
        query = query.filter(proven, Startup.founded_year <= date.today().year - max_age_years())

    ranked = None
    if q and q.strip():
        from processing import startup_search
        loop = asyncio.get_event_loop()
        try:
            # Embedding is a local Ollama call — capped, so a busy GPU can only
            # cost the "related" matches, never the page.
            sem = await asyncio.wait_for(
                loop.run_in_executor(None, startup_search.semantic_scores, q), timeout=2.5)
        except Exception:
            sem = {}
        allowed = {str(i) for (i,) in query.with_entities(Startup.id).all()} if has_other_filters else None
        ranked = startup_search.rank(db, q, allowed, sem=sem)
        query = query.filter(Startup.id.in_([i for i, _, _ in ranked] or ["00000000-0000-0000-0000-000000000000"]))

    total = len(ranked) if ranked is not None else query.count()

    # Phase P-1: cheap (mtime-cached) lookup, used to tag every returned row
    # with priority_match so Browse can show a ⭐ chip regardless of sort,
    # and to power the dedicated priority-first ordering below.
    from config.thesis_loader import get_priority_industries
    priority_industries = set(get_priority_industries())

    if thesis:
        from config.thesis_loader import get_thesis
        from processing.thesis_matcher import rank
        from vector_db.qdrant_store import qdrant_store

        if get_thesis(thesis) is None:
            raise HTTPException(status_code=404, detail=f"Unknown thesis id: {thesis!r}")

        # Relevance ranking needs the whole SQL-filtered set (not just one
        # page) so it can reorder before slicing — fine at current DB size
        # (hundreds-low-thousands of rows), same tradeoff already accepted
        # by the "no precomputed relevance, always fresh" V-3 design.
        # order_by(id) so ranking ties resolve the same way on every
        # request — see the pagination note below; without it a paged
        # thesis walk could repeat rows and skip others.
        matched = query.order_by(Startup.id).all()
        ids = [str(s.id) for s in matched]
        loop = asyncio.get_event_loop()
        # Both the Qdrant fetch and the thesis-summary embed are blocking
        # network/Ollama calls — dispatched off the event loop the same way
        # /scout/search already does, so a thesis-filtered Browse request
        # never freezes every other concurrent request (this exact class of
        # bug was fixed for semantic search in 9d802bc; don't reintroduce it).
        vectors = await loop.run_in_executor(None, qdrant_store.get_vectors, ids)
        candidates = [
            {
                "id": str(s.id),
                "name": s.name,
                "short_description": s.short_description,
                "description": s.description,
                "industry": s.industry,
                "tech_cluster": s.tech_cluster,
                "country": s.country,
                "city": s.city,
                "funding_stage": s.funding_stage,
                "employee_count": s.employee_count,
                "score_tier": s.score_tier,
                "enrichment_score": s.enrichment_score,
                "source": s.source,
                "source_url": s.source_url,
                "extracted_at": s.extracted_at,
                "created_at": s.created_at,
                "verification_status": s.verification_status or "unverified",
                "priority_match": s.industry in priority_industries,
                "interest_status": s.interest_status,
                "business_model": s.business_model,
                "is_gmbh": s.is_gmbh,
                # Added for the column picker: a column the caller can choose
                # but the API never sends renders as an empty stripe, which
                # looks like missing data rather than a missing field.
                "sub_industry": s.sub_industry,
                "founded_year": s.founded_year,
                "founded_year_status": s.founded_year_status,
                "website": s.website,
                "tags": s.tags or [],
                "total_funding_usd": s.total_funding_usd,
                "linkedin": s.linkedin,
                "vector": vectors.get(str(s.id)),
            }
            for s in matched
        ]
        try:
            ranked = await loop.run_in_executor(None, rank, thesis, candidates)
        except Exception as exc:
            logger.error(f"[Scout] Thesis ranking failed for '{thesis}': {exc}")
            raise HTTPException(
                status_code=503,
                detail=f"Thesis ranking unavailable — is Ollama running? ({exc})",
            )
        page = ranked[offset:offset + limit]
        for r in page:
            r.pop("vector", None)
            r.pop("description", None)
        return {"total": total, "offset": offset, "limit": limit, "startups": page}

    # Every ORDER BY below ends with Startup.id (16 Sep 2026). None of the
    # sort columns is unique — enrichment_score, extracted_at and the
    # priority score all have large tie groups — and Postgres is free to
    # order rows within a tie differently on each query. With LIMIT/OFFSET
    # that made a paged walk of Browse show some startups twice and others
    # NEVER AT ALL: measured 14 duplicates in the first 150 rows of
    # sort=score, 11 of sort=priority, 7 of sort=extracted_at. `name` and
    # `created_at` looked fine only because they happen to be near-unique.
    # A unique final key makes the total order deterministic across pages.
    if ranked is not None and sort == "relevance":
        page_ids = [i for i, _, _ in ranked[offset:offset + limit]]
        by_id = {str(s.id): s for s in db.query(Startup).filter(Startup.id.in_(page_ids)).all()}
        startups = [by_id[i] for i in page_ids if i in by_id]
    elif sort == "priority":
        # Phase P-1 + Q1: an additive compound priority score, not a strict
        # hierarchy — a startup matching MORE priority signals ranks higher,
        # rather than one signal always trumping the others regardless of
        # the rest (the owner introduced B2B/GmbH as their own priority
        # criteria without saying they outrank the per-stakeholder thesis
        # match, so treat all three as equally-weighted points rather than
        # presuming an order). enrichment_score is the final tiebreak.
        # `order` is ignored here (priority-first only makes sense one way);
        # ASC/DESC toggling stays meaningful for every other sort option.
        from sqlalchemy import case, literal
        priority_score = (
            case((Startup.industry.in_(priority_industries), 1), else_=0)
            if priority_industries else literal(0)
        )
        priority_score = priority_score + case((Startup.business_model == "B2B", 1), else_=0)
        # Region (owner, 7 Oct 2026): DACH is the top priority, then the EU.
        from sqlalchemy import func as _f
        from processing import scope as _scope
        _country = _f.lower(_f.coalesce(Startup.country, ""))
        priority_score = priority_score + case(
            (_country.in_(sorted(_scope.DACH | {"österreich"})), 2),
            (_country.in_(sorted(_scope.EU)), 1), else_=0)
        priority_score = priority_score + case((Startup.is_gmbh.is_(True), 1), else_=0)
        startups = (
            query.order_by(priority_score.desc(), Startup.enrichment_score.desc(),
                           Startup.id)
            .offset(offset).limit(limit).all()
        )
    else:
        # Every column the Browse header offers must be listed here. It used
        # to hold four keys while the UI made eight headers clickable, and an
        # unknown key fell back to created_at — so clicking "Score", "City" or
        # "Industry" put a sort arrow on that column and silently ordered by
        # date instead. Verified 23 Sep: sort=enrichment_score, sort=city and
        # sort=industry returned byte-identical pages. `enrichment_score` is
        # kept as an alias because that is the field name the API returns, and
        # sending it back as the sort key is the obvious thing for a caller to
        # do.
        sort_col = {
            "created_at": Startup.created_at,
            "extracted_at": Startup.extracted_at,
            "name": Startup.name,
            "score": Startup.enrichment_score,
            "enrichment_score": Startup.enrichment_score,
            "city": Startup.city,
            "country": Startup.country,
            "industry": Startup.industry,
            "sub_industry": Startup.sub_industry,
            "tech_cluster": Startup.tech_cluster,
            "funding_stage": Startup.funding_stage,
            "employee_count": Startup.employee_count,
            "founded_year": Startup.founded_year,
            "score_tier": Startup.score_tier,
            "verification_status": Startup.verification_status,
            "interest_status": Startup.interest_status,
            "business_model": Startup.business_model,
        }.get(sort, Startup.created_at)
        sort_col = sort_col.asc() if order == "asc" else sort_col.desc()
        startups = query.order_by(sort_col, Startup.id).offset(offset).limit(limit).all()

    how_by_id = {i: how for i, _, how in ranked} if ranked is not None else {}
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "startups": [
            {
                "id": str(s.id),
                "name": s.name,
                "short_description": s.short_description,
                "industry": s.industry,
                "tech_cluster": s.tech_cluster,
                "country": s.country,
                "city": s.city,
                "funding_stage": s.funding_stage,
                "employee_count": s.employee_count,
                "score_tier": s.score_tier,
                "enrichment_score": s.enrichment_score,
                "source": s.source,
                "source_url": s.source_url,
                "extracted_at": s.extracted_at,
                "created_at": s.created_at,
                "verification_status": s.verification_status or "unverified",
                "priority_match": s.industry in priority_industries,
                "interest_status": s.interest_status,
                "business_model": s.business_model,
                "is_gmbh": s.is_gmbh,
                # Added for the column picker: a column the caller can choose
                # but the API never sends renders as an empty stripe, which
                # looks like missing data rather than a missing field.
                "sub_industry": s.sub_industry,
                "founded_year": s.founded_year,
                "founded_year_status": s.founded_year_status,
                "website": s.website,
                "tags": s.tags or [],
                "total_funding_usd": s.total_funding_usd,
                "linkedin": s.linkedin,
                **({"match": how_by_id.get(str(s.id))} if ranked is not None else {}),
            }
            for s in startups
        ],
    }


@router.post("/sector-report")
async def sector_report(sector: str, db: Session = Depends(get_db)):
    """
    Generate a sector intelligence report from stored startups.

    generate_sector_report() makes a blocking Ollama call over up to 30
    startups' worth of context — dispatched via run_in_executor so it never
    freezes FastAPI's event loop, and under scout_controller's gpu_mutex so
    it never races a concurrent ingestion run for the same local Ollama
    backend (same fix already applied to /scout/search; this route made the
    identical blocking, unguarded call directly).
    """
    import asyncio
    from reasoning.analyzer import generate_sector_report
    from processing.scout_controller import scout_controller

    startups = (
        db.query(Startup)
        .filter(Startup.industry.ilike(f"%{sector}%"))
        .limit(30)
        .all()
    )

    if not startups:
        raise HTTPException(
            status_code=404,
            detail=f"No startups found for sector '{sector}'. Run ingestion first.",
        )

    startup_dicts = [
        {
            "name": s.name,
            "description": s.description,
            "country": s.country,
            "industry": s.industry,
            "funding_stage": s.funding_stage,
        }
        for s in startups
    ]

    loop = asyncio.get_event_loop()
    async with scout_controller.gpu_mutex:
        report = await loop.run_in_executor(None, generate_sector_report, sector, startup_dicts)
    return {"sector": sector, "startups_analyzed": len(startups), "report": report}
