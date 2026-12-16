"""
Data-stewardship Review Inbox API (Phase S-3b).

Surfaces the staged reviews (field updates, possible duplicates, anomalies)
produced by the matcher/storage, and lets a human approve or reject them.
Nothing in the master DB changes except through an explicit approve here.

  GET    /reviews                 list pending (or filtered) reviews
  GET    /reviews/{id}            full side-by-side detail
  POST   /reviews/{id}/approve    field_update -> apply diff to master;
                                  duplicate/anomaly -> merge the two rows
  POST   /reviews/{id}/reject     discard + record suppression (no re-flagging)
  POST   /reviews/{id}/delete     permanently remove the master and/or incoming
                                  record — for "neither merge nor keep, just
                                  remove this data" (e.g. an out-of-scope
                                  company that should never have been stored)
  POST   /reviews/bulk-approve    approve N reviews in one call (Phase Q4)
  POST   /reviews/bulk-reject     reject N reviews in one call (Phase Q4)
  POST   /reviews/bulk-resolve-filtered   approve/reject EVERY review matching
                                  a filter, not just a loaded page (Phase Z-4)
  POST   /reviews/grouped/bulk-resolve    auto-pick the majority candidate for
                                  every field across every matching group,
                                  skipping any group with a true tie (Phase Z-4)
"""
import logging
from datetime import datetime
from typing import Any, List, Optional
from fastapi import APIRouter, HTTPException, Query, Depends, Request
from api.identity import require_reason
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from fastapi import Depends

from database.connection import get_db
from database.models import Startup, DuplicateReview, SuppressedMatch
from processing.storage import _sanitize_for_column
from processing.trust import not_a_judgement as _not_a_judgement

router = APIRouter()
logger = logging.getLogger(__name__)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _row_to_startup_dict(row: Startup) -> dict:
    """Flatten a Startup row into the dict shape the embedder/Qdrant expect."""
    raw = row.raw_data or {}
    return {
        "name": row.name,
        "one_liner": row.short_description,
        "description": row.description,
        "website": row.website,
        "industry": row.industry,
        "sub_industry": row.sub_industry,
        "tech_cluster": row.tech_cluster,
        "country": row.country,
        "city": row.city,
        "address": row.address,
        "funding_stage": row.funding_stage,
        "founded_year": row.founded_year,
        "employee_count": row.employee_count,
        "contact_info": row.contact_info,
        "founders": raw.get("founders") or [],
        "tags": row.tags or [],
    }


def _reindex(db, master: Startup) -> None:
    """Re-score and re-embed a master after its data changed (approved update/merge)."""
    from embeddings.embedder import embedder
    from vector_db.qdrant_store import qdrant_store
    from processing.scorer import compute_enrichment_score

    r = compute_enrichment_score(master)
    master.enrichment_score  = r.enrichment_score
    master.source_confidence = r.source_confidence
    master.score_tier        = r.score_tier
    master.score_breakdown   = r.score_breakdown
    master.last_enriched_at  = datetime.utcnow()
    flag_modified(master, "score_breakdown")
    db.commit()

    sd = _row_to_startup_dict(master)
    vec = embedder.embed(embedder.build_startup_text(sd))
    qdrant_store.upsert_startup(str(master.id), vec, {
        **sd,
        "id": str(master.id),
        "fingerprint": master.fingerprint,
        "source": master.source,
        "source_url": master.source_url,
        "extracted_at": master.extracted_at.isoformat() if master.extracted_at else None,
        "enrichment_score": master.enrichment_score or 0.0,
        "source_confidence": master.source_confidence or 0.0,
        "score_tier": master.score_tier or "WEAK_SIGNAL",
        "verification_status": master.verification_status or "unverified",
        # Phase Q1/Q3: this is the SINGLE reindex path every update flows
        # through (edits, mark-interest, reclassify, recheck, web-verify) —
        # keep semantic-search results (rendered straight from this Qdrant
        # payload) as accurate as Browse's SQL reads.
        "business_model": master.business_model,
        "is_gmbh": master.is_gmbh,
        "interest_status": master.interest_status,
    })


def _apply_field_updates(db, master: Startup, proposed: dict) -> None:
    """
    Apply an approved field_update diff to the master. Never lets one
    malformed field abort the whole approve — skips it (logged) and keeps
    applying the rest, since the alternative (a 500 on approve) blocks a
    human from applying every OTHER, perfectly good field in the same
    review too.
    """
    from processing.change_log import changes_from
    from processing.field_policy import safe_string_list

    touched: set = set()
    _ctx = changes_from("review", detail=f"approved review for '{master.name}'")
    _ctx.__enter__()
    for field, change in (proposed or {}).items():
        new_val = change.get("new")
        if field == "founders":
            raw = dict(master.raw_data or {})
            raw["founders"] = safe_string_list(new_val)
            master.raw_data = raw
            flag_modified(master, "raw_data")
        elif field == "tags":
            master.tags = safe_string_list(new_val)
        else:
            ok, cleaned = _sanitize_for_column(field, new_val)
            if not ok:
                logger.warning(
                    f"[Reviews] Skipping field '{field}' on approve for "
                    f"'{master.name}': value doesn't fit the column ({new_val!r})"
                )
                continue
            setattr(master, field, cleaned)
            touched.add(field)

    # Approving a website fill changes the record's identity anchor. Without
    # this the fingerprint stays NULL and the record can never again be
    # recognised as an exact re-sighting — see
    # storage.refresh_identity_fingerprint for what that cost.
    if "website" in touched:
        from processing.storage import refresh_identity_fingerprint
        refresh_identity_fingerprint(master)

    master.extracted_at = datetime.utcnow()
    master.updated_at = datetime.utcnow()
    db.flush()                      # inside the block, so the change is attributed
    _ctx.__exit__(None, None, None)


def _merge_records(db, keeper: Startup, loser: Startup, incoming_data: dict) -> None:
    """Merge loser into keeper (fill blanks + union history), delete loser."""
    from processing.storage import _fill_empty_fields
    from vector_db.qdrant_store import qdrant_store

    _fill_empty_fields(keeper, incoming_data or (loser.raw_data or {}))

    hist = list(keeper.source_history or [])
    known = {e.get("url") for e in hist}
    for e in (loser.source_history or []):
        if e.get("url") not in known:
            hist.append(e)
            known.add(e.get("url"))
    keeper.source_history = hist
    flag_modified(keeper, "source_history")
    keeper.updated_at = datetime.utcnow()

    try:
        qdrant_store.delete_startup(str(loser.id))
    except Exception as exc:
        logger.warning(f"[Reviews] Qdrant delete failed for loser {loser.id}: {exc}")
    db.delete(loser)
    db.commit()


# ── Routes ────────────────────────────────────────────────────────────────────

def _filtered_reviews(db, *, status, review_type, risk_level, q, run_id, evidence_level):
    """
    The shared Review-Inbox filter chain. Factored out (Phase Y-1, 5 Aug) so
    GET /reviews and GET /reviews/grouped can never drift apart in what they
    consider "matching" — the grouped view is the same queue, just collapsed
    to one entry per startup.
    """
    from sqlalchemy import or_, cast
    from sqlalchemy.dialects.postgresql import JSONB

    query = db.query(DuplicateReview)
    if status:
        query = query.filter(DuplicateReview.status == status)
    if review_type:
        query = query.filter(DuplicateReview.review_type == review_type)
    if risk_level:
        query = query.filter(DuplicateReview.risk_level == risk_level)
    if run_id:
        query = query.filter(DuplicateReview.run_id == run_id)
    if evidence_level:
        # DuplicateReview.evidence is a plain JSON column (not JSONB), and
        # only JSONB's comparator exposes .astext — the same 500 this
        # codebase already hit twice on Startup.verification_evidence
        # (api/routes/verification.py, processing/web_verifier.py). Same
        # fix: cast to JSONB at query time, no column migration needed.
        query = query.filter(
            cast(DuplicateReview.evidence, JSONB)["evidence_level"].astext == evidence_level
        )
    if q:
        like = f"%{q}%"
        query = query.filter(or_(
            DuplicateReview.master_name.ilike(like),
            DuplicateReview.incoming_name.ilike(like),
        ))
    return query


@router.get("")
def list_reviews(
    status: str = Query("pending"),
    review_type: Optional[str] = None,
    risk_level: Optional[str] = None,
    q: Optional[str] = None,       # company name filter — matches master_name or incoming_name
    run_id: Optional[str] = None,  # Phase Q2: filter to one bulk-verify/recheck batch's results
    evidence_level: Optional[str] = None,  # Phase J-2 (4 Aug): "minimal" | "normal" — see storage._create_review
    limit: int = 100,
    offset: int = 0,  # Phase Z-4 (12 Aug): content past the first `limit` rows was unreachable — no offset existed at all
    db: Session = Depends(get_db),
):
    """List reviews (pending by default). The dashboard Review Inbox reads this."""
    query = _filtered_reviews(
        db, status=status, review_type=review_type, risk_level=risk_level,
        q=q, run_id=run_id, evidence_level=evidence_level,
    )
    # `total` must be the real count of everything matching the filters, not
    # len(rows) — that was capped by `limit` (200 from the sidebar badge poll,
    # app.js), so once the true pending count passed 200 the badge/KPI froze
    # at 200 forever regardless of how many reviews got resolved (found live
    # 29 Jul — the "pending count never changes" report, true count was 594).
    total = query.count()
    rows = query.order_by(DuplicateReview.created_at.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "reviews": [
            {
                "id": str(r.id),
                "review_type": r.review_type,
                "risk_level": r.risk_level,
                "master_id": str(r.master_id) if r.master_id else None,
                "master_name": r.master_name,
                "incoming_name": r.incoming_name,
                "changed_fields": list((r.proposed_changes or {}).keys()),
                "confidence": r.confidence,
                "source": r.source,
                "run_id": r.run_id,
                "evidence_level": (r.evidence or {}).get("evidence_level"),
                "llm_explanation": r.llm_explanation,
                "status": r.status,
                "created_at": r.created_at,
            }
            for r in rows
        ],
    }


# NOTE: this route MUST stay declared BEFORE @router.get("/{review_id}") too,
# same reason as /grouped below.
@router.get("/counts")
def review_counts(status: str = Query("pending"), db: Session = Depends(get_db)):
    """
    Risk-level breakdown by real SQL aggregation (Phase Z-4, 12 Aug 2026) —
    fixes the KPI strip's risk tiles disagreeing with the Pending tile on a
    large queue. loadCounts() used to fetch `limit: 500` reviews and tally
    risk_level client-side while the Pending tile used the accurate
    query.count() — once the true pending count passed 500 the two numbers
    visibly stopped summing to each other. GROUP BY doesn't have that
    problem: it's exact regardless of queue size.
    """
    rows = (
        db.query(DuplicateReview.risk_level, func.count())
        .filter(DuplicateReview.status == status)
        .group_by(DuplicateReview.risk_level)
        .all()
    )
    by_risk = {level or "none": n for level, n in rows}
    by_type = dict(
        db.query(DuplicateReview.review_type, func.count())
        .filter(DuplicateReview.status == status)
        .group_by(DuplicateReview.review_type)
        .all()
    )
    return {"total": sum(by_risk.values()), "by_risk_level": by_risk, "by_review_type": by_type}


@router.get("/resolver/last-run")
def resolver_last_run(db: Session = Depends(get_db)):
    """
    The most recent ResolverRun of each kind — Phase 4, plans/
    REVIEW_INBOX_AUTONOMY_PLAN.md. Feeds the Review Inbox's "last night"
    card. `settings.resolver_enabled` isn't checked here: if it's off there
    simply are no rows, and the card renders its own empty state for that.
    """
    from database.models import ResolverRun

    out = {}
    for kind in ("resolve", "research", "auto_merge", "backup"):
        row = (db.query(ResolverRun)
               .filter(ResolverRun.kind == kind)
               .order_by(ResolverRun.started_at.desc()).first())
        if row:
            out[kind] = {
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                "judged": row.judged,
                "auto_closed": row.auto_closed,
                "left_pending": row.left_pending,
                "unavailable": row.unavailable,
                "searches_used": row.searches_used,
                "error": row.error,
                "stats": row.stats if kind in ("auto_merge", "backup") else None,
            }
    return out


# NOTE: declared BEFORE @router.get("/{review_id}"), which would otherwise swallow it.
@router.get("/cleanup")
def cleanup_status(db: Session = Depends(get_db)):
    """The last "Clear up with ChatGPT" run: running or not, its progress, and
    what it settled — plus whether it can run now and how many are open."""
    from processing import jobs
    from processing.review_cleanup import pending_counts, ready
    ok, why = ready()
    return {"ready": ok, "why_not": why or None, "pending": pending_counts(db),
            "last": jobs.latest("review_cleanup")}


@router.post("/cleanup")
def cleanup_start(request: Request):
    """Queue a clear-up (processing/review_cleanup.py) in the worker. Admins
    only: it merges duplicates and applies researched values (each undoable).
    One at a time."""
    from api.identity import require_admin
    from processing import actor, jobs
    from processing.review_cleanup import ready
    require_admin(request)
    ok, why = ready()
    if not ok:
        raise HTTPException(status_code=409, detail=f"Can't clear up now: {why}.")
    if jobs.unfinished("review_cleanup"):
        raise HTTPException(status_code=409, detail="A clear-up is already running.")
    job_id = jobs.enqueue("review_cleanup", {}, requested_by=actor.who_or_automatic())
    return {"status": "queued", "job_id": job_id}


@router.get("/full-check")
def full_check_status():
    """The last full check of every startup (processing/full_check.py)."""
    from processing import jobs
    from processing.full_check import ready
    ok, why = ready()
    return {"ready": ok, "why_not": why or None, "last": jobs.latest("full_check")}


class FullCheckRequest(BaseModel):
    apply: bool = False


@router.post("/full-check")
def full_check_start(request: Request, body: FullCheckRequest = FullCheckRequest()):
    """Queue a full check — report only unless apply. Admins only: apply moves
    clear non-startups to Kept out and merges duplicates (each restorable)."""
    from api.identity import require_admin
    from processing import actor, jobs
    from processing.full_check import ready
    require_admin(request)
    ok, why = ready()
    if not ok:
        raise HTTPException(status_code=409, detail=f"Can't run the full check now: {why}.")
    if jobs.unfinished("full_check"):
        raise HTTPException(status_code=409, detail="A full check is already running.")
    job_id = jobs.enqueue("full_check", {"apply": bool(body.apply)}, requested_by=actor.who_or_automatic())
    return {"status": "queued", "job_id": job_id}


# ── "What ChatGPT did": the inbox agent's actions, Undo, self-stop (A5) ──────

@router.get("/agent")
def agent_card(db: Session = Depends(get_db), kind: Optional[str] = None, limit: int = Query(200, le=500)):
    """The inbox agent's last runs, its last actions (each with proof and
    Undo), and which kinds the self-stop has paused."""
    from config import settings
    from database.models import ResolverRun
    from processing.inbox_agent import ledger
    runs = (db.query(ResolverRun).filter(ResolverRun.kind == "inbox_agent")
            .order_by(ResolverRun.started_at.desc()).limit(5).all())
    return {
        "runs": [{"started_at": r.started_at.isoformat() if r.started_at else None,
                  "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                  "stats": {k: v for k, v in (r.stats or {}).items() if k != "report"}} for r in runs],
        "actions": ledger.listing(db, limit=limit, kind=kind),
        "kinds": ledger.kind_stats(db),
        "nightly": {"enabled": settings.agent_nightly_enabled, "usd": settings.agent_nightly_usd},
        "run_usd": settings.agent_run_usd,
        "stop_rule": {"rate": settings.agent_undo_stop_rate, "window": settings.agent_undo_window},
    }


@router.post("/agent/{action_id}/undo")
def agent_undo(action_id: str, db: Session = Depends(get_db)):
    """Take one of the agent's actions back. Counts against the agent in the
    self-stop; the question goes back to a person for good."""
    from processing import actor
    from processing.inbox_agent import ledger
    try:
        return ledger.undo(db, action_id, by=actor.who_or_automatic())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ledger.UndoConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc))


class AgentResumeRequest(BaseModel):
    kind: str


@router.post("/agent/resume")
def agent_resume(request: Request, body: AgentResumeRequest, db: Session = Depends(get_db)):
    """Turn a paused kind back on (admins only); only actions after this count."""
    from api.identity import require_admin
    from processing import actor
    from processing.inbox_agent import ledger
    require_admin(request)
    try:
        ledger.resume(db, body.kind, by=actor.who_or_automatic())
    except LookupError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"status": "resumed", "kinds": ledger.kind_stats(db)}


@router.get("/autonomy")
def autonomy(db: Session = Depends(get_db)):
    """
    What is automated, and the evidence for it (A4). Per field: how often
    humans agreed with the model's high-confidence picks, over how many
    distinct decisions, and whether that currently earns auto-apply. Empty
    `fields` means no human has yet settled a review the model judged — the
    ledger only fills as people work the queue, and nothing is automated
    until it does.
    """
    from config import settings
    from processing.trust import autonomy_report

    return {
        "fields": autonomy_report(db),
        "resolver_enabled": settings.resolver_enabled,
        "auto_merge_enabled": settings.auto_merge_enabled,
        "min_decisions": settings.trust_min_decisions,
        "min_agreement": settings.trust_min_agreement,
    }


# NOTE: this route MUST stay declared BEFORE @router.get("/{review_id}") —
# FastAPI matches in declaration order, so a later /grouped would be swallowed
# by the path-param route and 404 as "review 'grouped' not found".
@router.get("/grouped")
def list_reviews_grouped(
    status: str = Query("pending"),
    risk_level: Optional[str] = None,
    q: Optional[str] = None,
    run_id: Optional[str] = None,
    evidence_level: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,  # Phase Z-4 (12 Aug): groups past the first `limit` were unreachable
    db: Session = Depends(get_db),
):
    """
    The Review Inbox collapsed to ONE ENTRY PER STARTUP (Phase Y-1, 5 Aug).

    Measured on the live queue that day: 1,090 pending field_update reviews
    covering only 355 distinct startups — 223 startups appeared more than
    once (Bliro 11×, Omegga/Alqem 18×), because each ingestion run re-crawling
    the same page stages its own review with slightly reworded LLM output.
    A human triaging that sees the same company over and over.

    Grouping is DISPLAY-ONLY: no review row is merged, deleted or mutated
    here, so the per-run audit trail (and each row's run_id) stays intact —
    the S-3b contract. The underlying rows remain individually resolvable
    through the existing endpoints.

    Only `field_update` reviews group. A possible_duplicate/anomaly is a
    genuine distinct pair and is deliberately left alone.
    """
    from collections import defaultdict

    query = _filtered_reviews(
        db, status=status, review_type="field_update", risk_level=risk_level,
        q=q, run_id=run_id, evidence_level=evidence_level,
    )
    rows = query.order_by(DuplicateReview.created_at.desc()).all()

    by_master = defaultdict(list)
    for r in rows:
        by_master[str(r.master_id)].append(r)

    # One query for every master in the page, not one per group.
    master_ids = list(by_master.keys())
    masters = {}
    if master_ids:
        for m in db.query(Startup).filter(Startup.id.in_(master_ids)).all():
            masters[str(m.id)] = m

    groups = []
    for mid, members in by_master.items():
        master = masters.get(mid)
        # Candidates per field, deduped by exact value. Of 2,986 field
        # proposals live, 470 were exact duplicates — pure noise this
        # collapses for free, while `count`/`review_ids` keep it auditable.
        fields = defaultdict(dict)
        for r in members:                      # already newest-first
            # A review stays pending while it still has undecided fields, so
            # skip the ones already settled by a per-field resolve — otherwise
            # a decided field keeps reappearing as a live choice and a second
            # decision would re-suppress candidates already suppressed.
            already_decided = set((r.evidence or {}).get("resolved_fields") or {})
            for field, change in (r.proposed_changes or {}).items():
                if field in already_decided:
                    continue
                value = change.get("new")
                key = str(value)
                cand = fields[field].get(key)
                if cand is None:
                    fields[field][key] = {
                        "value": value,
                        "count": 1,
                        "review_ids": [str(r.id)],
                        "sources": [{
                            "source": change.get("incoming_source"),
                            "at": change.get("incoming_extracted_at"),
                        }],
                    }
                else:
                    cand["count"] += 1
                    cand["review_ids"].append(str(r.id))
                    cand["sources"].append({
                        "source": change.get("incoming_source"),
                        "at": change.get("incoming_extracted_at"),
                    })

        # Every field already settled per-field — nothing left to show. Can
        # only happen transiently (a review closes once all its fields are
        # decided), but an empty card in the queue would be confusing.
        if not fields:
            continue

        # `current` comes from the LIVE master row, never from any review's
        # stored `old`. Siblings hold `old` snapshots taken at different
        # times, so once grouped they disagree with each other and with
        # reality — showing one of them as "current" would mislead the human
        # into approving against a value that no longer exists.
        current = {}
        for field in fields:
            if master is None:
                current[field] = None
            elif field == "founders":
                current[field] = (master.raw_data or {}).get("founders")
            else:
                current[field] = getattr(master, field, None)

        created = [r.created_at for r in members if r.created_at]
        groups.append({
            "master_id": mid,
            "master_name": members[0].master_name,
            "review_ids": [str(r.id) for r in members],
            "review_count": len(members),
            # Worst risk across the group — a single high-risk overwrite
            # buried among low-risk blank-fills must not read as low.
            "risk_level": "high" if any(r.risk_level == "high" for r in members) else members[0].risk_level,
            "first_seen": min(created) if created else None,
            "last_seen": max(created) if created else None,
            "fields": {f: list(cands.values()) for f, cands in fields.items()},
            "current": current,
            "master_missing": master is None,
        })

    groups.sort(key=lambda g: g["last_seen"] or "", reverse=True)
    return {
        "total_groups": len(groups),
        "total_reviews": len(rows),
        "groups": groups[offset:offset + limit],
    }


# ── Duplicates, one entry per company (27 Oct 2026) ─────────────────────────
# See processing/duplicate_groups.py. Declared before /{review_id} for the
# same reason as /grouped above.

@router.get("/duplicate-groups")
def list_duplicate_groups(
    q: Optional[str] = None,
    risk_level: Optional[str] = None,
    evidence_level: Optional[str] = None,
    run_id: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """Pending possible duplicates collapsed to one entry per company, every copy listed."""
    from processing.duplicate_groups import list_groups

    groups = list_groups(db, q=q, risk_level=risk_level, evidence_level=evidence_level, run_id=run_id)
    return {"total_groups": len(groups),
            "total_reviews": sum(g["review_count"] for g in groups),
            "groups": groups[offset:offset + limit]}


@router.get("/duplicate-groups/{group_id}/preview")
def duplicate_group_preview(group_id: str, db: Session = Depends(get_db)):
    """Every copy as a column, each field's value per copy, and the default pick."""
    from processing.duplicate_groups import preview

    pv = preview(db, group_id)
    if pv is None:
        raise HTTPException(status_code=404, detail="No pending duplicates for this company any more")
    return pv


class DuplicateGroupMerge(BaseModel):
    picks: Optional[dict] = None      # {field: [record_id, ...]}; absent field = default
    separate: List[str] = []          # copies that are a different company
    delete: List[str] = []            # junk copies: delete, don't merge


@router.post("/duplicate-groups/{group_id}/merge")
def merge_duplicate_group(group_id: str, body: DuplicateGroupMerge, db: Session = Depends(get_db),
                          http: Request = None):
    """Merge every copy into the oldest record in one step; each merge is undoable.
    Copies listed under `delete` go to the trash — that needs a reason."""
    from processing.duplicate_groups import merge_group

    if body.delete and http is not None:   # None: called in-process, not over HTTP
        require_reason(http)

    try:
        res = merge_group(db, group_id, picks=body.picks, separate=body.separate, delete=body.delete)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if res is None:
        raise HTTPException(status_code=404, detail="No pending duplicates for this company any more")
    keeper = db.query(Startup).filter(Startup.id == res["keeper_id"]).first()
    if keeper is not None and res["merged"]:
        _reindex(db, keeper)
    return {"status": "ok", **res}


class InboxEntry(BaseModel):
    kind: str                         # "single" | "group" (field changes) | "dupgroup"
    id: str                           # review id | master id | group id
    review_ids: List[str] = []


class InboxBulk(BaseModel):
    action: str                       # "approve" | "reject" | "delete"
    entries: List[InboxEntry]


@router.post("/entries/bulk")
@_not_a_judgement
async def bulk_inbox_entries(body: InboxBulk, db: Session = Depends(get_db), http: Request = None):
    """
    The Review Inbox's bulk toolbar, for every kind of row it shows:

                  approve                  reject                 delete
      single      approve the pair         keep both separate     delete the incoming copy
      dupgroup    merge all copies         keep all separate      delete the copies, keep the original
      group       apply each field's       discard the changes    delete the startup
                  majority value (ties
                  stay for you)

    Each entry is done on its own; one failure never stops the rest.
    """
    from processing import exclusions
    from processing.duplicate_groups import load_group, merge_group

    if body.action not in ("approve", "reject", "delete"):
        raise HTTPException(status_code=422, detail="action must be approve, reject or delete")
    if body.action == "delete" and http is not None:   # None: called in-process, not over HTTP
        require_reason(http)
    if not body.entries:
        raise HTTPException(status_code=422, detail="nothing selected")

    done, failed, skipped = 0, [], []
    group_approvals = []
    for e in body.entries:
        try:
            if e.kind == "single":
                r = db.query(DuplicateReview).filter(DuplicateReview.id == e.id).first()
                if r is None or r.status != "pending":
                    skipped.append({"id": e.id, "why": "already settled"})
                    continue
                if body.action == "approve":
                    _do_approve(db, r)
                elif body.action == "reject":
                    _do_reject(db, r)
                else:
                    if not r.incoming_id:
                        skipped.append({"id": e.id, "why": "no separate copy to delete"})
                        continue
                    exclusions.remove_startup(db, r.incoming_id, block=False, keep_review_id=r.id,
                                              reason="Duplicate copy — deleted from the Review Inbox")
                    r.status, r.resolved_at = "deleted", datetime.utcnow()
                    db.commit()
            elif e.kind == "dupgroup":
                records, _ = load_group(db, e.id)
                if not records:
                    skipped.append({"id": e.id, "why": "no pending duplicates any more"})
                    continue
                copies = [str(s.id) for s in records[1:]]
                res = merge_group(db, e.id, separate=copies if body.action == "reject" else (),
                                  delete=copies if body.action == "delete" else ())
                if res and res["merged"]:
                    keeper = db.query(Startup).filter(Startup.id == res["keeper_id"]).first()
                    if keeper is not None:
                        _reindex(db, keeper)
            elif e.kind == "group":
                if body.action == "approve":
                    group_approvals.append(e.id)
                    continue
                if body.action == "reject":
                    for rid in e.review_ids:
                        r = db.query(DuplicateReview).filter(DuplicateReview.id == rid).first()
                        if r is not None and r.status == "pending":
                            _do_reject(db, r)
                else:
                    if exclusions.remove_startup(db, e.id, block=False,
                                                 reason="Deleted from the Review Inbox") is None:
                        skipped.append({"id": e.id, "why": "already gone"})
                        continue
            else:
                failed.append({"id": e.id, "error": f"unknown kind {e.kind!r}"})
                continue
            done += 1
        except HTTPException as exc:
            db.rollback()
            failed.append({"id": e.id, "error": exc.detail})
        except Exception as exc:
            db.rollback()
            logger.error(f"[Reviews] bulk {body.action} failed for {e.kind} {e.id}: {exc}")
            failed.append({"id": e.id, "error": str(exc)})

    if group_approvals:
        res = await bulk_resolve_grouped(
            GroupedBulkResolveRequest(master_ids=group_approvals, dry_run=False), db)
        done += res.get("groups_resolved", 0)
        tied = len(group_approvals) - res.get("groups_resolved", 0) - len(res.get("errors") or [])
        if tied > 0:
            skipped.append({"id": None, "why": f"{tied} startup(s) have a tie between proposals — pick by hand"})
        failed += [{"id": x.get("master_id"), "error": x.get("error")} for x in res.get("errors") or []]

    return {"action": body.action, "done": done, "failed": failed, "skipped": skipped,
            "total": len(body.entries)}


class GroupResolveRequest(BaseModel):
    selections: dict  # {field: chosen_value}; a field simply absent = reject all its candidates


@router.post("/grouped/{master_id}/resolve")
def resolve_grouped_reviews(master_id: str, request: GroupResolveRequest, db: Session = Depends(get_db)):
    """
    Apply one pick per field across ALL of a startup's pending field_update
    reviews, in one action (Phase Y-2, 5 Aug) — the other half of GET
    /reviews/grouped. Reuses _apply_field_updates/_reindex/_do_reject
    UNCHANGED, so approving through the grouped view behaves identically to
    approving one review, just aggregated: one write to the master, one
    _reindex (not one per constituent review — Bliro's 11 pending reviews
    used to cost 11 embeds + 11 Qdrant upserts, all but the last thrown
    away), and every constituent review still individually resolved with
    its own audit trail (approved if its value was picked, rejected +
    suppressed otherwise) rather than merged away.
    """
    master = db.query(Startup).filter(Startup.id == master_id).first()
    if not master:
        raise HTTPException(status_code=404, detail="Startup not found")

    members = (
        db.query(DuplicateReview)
        .filter(
            DuplicateReview.master_id == master_id,
            DuplicateReview.review_type == "field_update",
            DuplicateReview.status == "pending",
        )
        .all()
    )
    if not members:
        raise HTTPException(status_code=404, detail="No pending field_update reviews for this startup")

    selections = request.selections or {}

    # Build ONE synthetic proposed_changes dict from the picks and reuse
    # _apply_field_updates exactly as approve_review does — never a second
    # implementation of what "apply a field" means.
    to_apply = {}
    for field, value in selections.items():
        if value is None:
            continue
        source_meta = None
        for r in members:
            change = (r.proposed_changes or {}).get(field)
            if change is not None and change.get("new") == value:
                source_meta = change
                break
        to_apply[field] = {
            "old": getattr(master, field, None),
            "new": value,
            "incoming_source": (source_meta or {}).get("incoming_source"),
            "incoming_extracted_at": (source_meta or {}).get("incoming_extracted_at"),
        }

    if to_apply:
        _apply_field_updates(db, master, to_apply)
        db.commit()
        _reindex(db, master)  # commits internally — the ONE reindex for this whole group

    # Resolve every constituent review. A review is "approved" if EVERY field
    # it proposed matches what was picked for that field (value + review),
    # so a review proposing 3 fields where only 2 were picked correctly
    # shows as rejected on its own un-picked field, not silently approved.
    approved_ids, rejected_ids = [], []
    now = datetime.utcnow()
    for r in members:
        proposed = r.proposed_changes or {}
        member_approved = bool(proposed) and all(
            selections.get(field) == change.get("new") for field, change in proposed.items()
        )
        if member_approved:
            r.status = "approved"
            approved_ids.append(str(r.id))
        else:
            # Same contract as _do_reject: suppress each proposed value so a
            # future re-extraction doesn't re-stage the same rejected wording.
            for field, change in proposed.items():
                db.add(SuppressedMatch(
                    kind="rejected_value", master_id=r.master_id,
                    field=field, value=str(change.get("new")),
                ))
            r.status = "rejected"
            rejected_ids.append(str(r.id))
        r.resolved_at = now

    db.commit()

    logger.info(
        f"[Reviews] Grouped resolve for '{master.name}' ({master_id}): "
        f"{len(approved_ids)} review(s) approved, {len(rejected_ids)} rejected, "
        f"{len(to_apply)} field(s) applied"
    )
    return {
        "status": "resolved",
        "master_id": master_id,
        "applied_fields": list(to_apply.keys()),
        "approved_review_ids": approved_ids,
        "rejected_review_ids": rejected_ids,
    }


class FieldResolveRequest(BaseModel):
    value: Optional[Any] = None   # the candidate to apply
    reject: bool = False          # true = keep the current value, suppress every candidate


def _decided_fields(review) -> dict:
    """Fields of this review already settled by a per-field decision."""
    return dict((review.evidence or {}).get("resolved_fields") or {})


@router.post("/grouped/{master_id}/field/{field}/resolve")
def resolve_single_field(master_id: str, field: str,
                               request: FieldResolveRequest,
                               db: Session = Depends(get_db)):
    """
    Settle ONE field across a startup's pending field_update reviews, and
    leave every other field of those reviews pending.

    Why this exists alongside the grouped resolve above: that endpoint is
    all-or-nothing — it decides every field at once and closes all of the
    startup's reviews. A reviewer who is sure about `city` but wants to
    think about `sub_industry` had no way to bank the first decision.

    The bookkeeping problem this solves: a single review row can propose
    several fields, so deciding one of them must NOT close the row. Each
    decision is recorded in evidence["resolved_fields"][field]; a review is
    only closed once every field it proposed appears there. Its
    proposed_changes is never mutated, so the audit trail of what was
    originally proposed stays intact.

    Suppression is per-field and matches the rest of the codebase's reject
    contract (a rejected_value row per rejected candidate) — deliberately
    NOT processing.review_actions.record_rejection, which suppresses every
    field of a review and would over-suppress fields this call never looked
    at. Same reasoning as scripts/adjudicate_field_changes.py; see
    review_actions.py's docstring.
    """
    master = db.query(Startup).filter(Startup.id == master_id).first()
    if not master:
        raise HTTPException(status_code=404, detail="Startup not found")

    members = [
        r for r in db.query(DuplicateReview).filter(
            DuplicateReview.master_id == master_id,
            DuplicateReview.review_type == "field_update",
            DuplicateReview.status == "pending",
        ).all()
        if field in (r.proposed_changes or {})
    ]
    if not members:
        raise HTTPException(status_code=404,
                            detail=f"No pending review proposes '{field}' for this startup")

    applied = False
    if not request.reject and request.value is not None:
        source_meta = None
        for r in members:
            change = (r.proposed_changes or {}).get(field)
            if change is not None and change.get("new") == request.value:
                source_meta = change
                break
        # Re-read the live value here, never a review's frozen `old` — the
        # same rule the resolver follows, for the same reason (12 Aug).
        _apply_field_updates(db, master, {field: {
            "old": getattr(master, field, None),
            "new": request.value,
            "incoming_source": (source_meta or {}).get("incoming_source"),
            "incoming_extracted_at": (source_meta or {}).get("incoming_extracted_at"),
        }})
        db.commit()
        _reindex(db, master)   # commits internally
        applied = True

    now = datetime.utcnow()
    closed_approved, closed_rejected, still_open = [], [], []

    for r in members:
        change = (r.proposed_changes or {}).get(field) or {}
        candidate = change.get("new")
        picked = applied and candidate == request.value

        # Suppress every candidate that did NOT win, so a re-crawl doesn't
        # re-propose it. A rejected field suppresses all of its candidates.
        if not picked:
            db.add(SuppressedMatch(
                kind="rejected_value", master_id=master_id,
                field=field, value=str(candidate),
            ))

        ev = dict(r.evidence or {})
        decided = dict(ev.get("resolved_fields") or {})
        decided[field] = {
            "decision": "applied" if picked else "rejected",
            "value": request.value if picked else None,
            "at": now.isoformat(timespec="seconds"),
        }
        ev["resolved_fields"] = decided
        r.evidence = ev
        flag_modified(r, "evidence")

        proposed_fields = set(r.proposed_changes or {})
        if proposed_fields <= set(decided):
            # Every field this review proposed has now been decided. Approved
            # only if ALL of them were applied — the same whole-review rule
            # the grouped resolve uses, so a review isn't recorded as approved
            # on the strength of one field out of three.
            all_applied = all(d.get("decision") == "applied" for d in decided.values())
            r.status = "approved" if all_applied else "rejected"
            r.resolved_at = now
            (closed_approved if all_applied else closed_rejected).append(str(r.id))
        else:
            still_open.append(str(r.id))

    db.commit()

    logger.info(
        f"[Reviews] Per-field resolve '{field}' for '{master.name}' ({master_id}): "
        f"{'applied' if applied else 'rejected'}; "
        f"{len(closed_approved)} approved, {len(closed_rejected)} rejected, "
        f"{len(still_open)} review(s) still pending other fields"
    )
    return {
        "status": "resolved",
        "master_id": master_id,
        "field": field,
        "applied": applied,
        "value": request.value if applied else None,
        "approved_review_ids": closed_approved,
        "rejected_review_ids": closed_rejected,
        "still_pending_review_ids": still_open,
    }


# NOTE: declared BEFORE @router.get("/{review_id}"), which would otherwise swallow it.
@router.get("/rejected-candidates")
def list_rejected_candidates(q: Optional[str] = None, limit: int = 200, offset: int = 0,
                                   db: Session = Depends(get_db)):
    """Names the check kept out of the startups table, newest first."""
    from database.models import RejectedCandidate

    query = db.query(RejectedCandidate).filter(RejectedCandidate.status == "rejected")
    if q:
        query = query.filter(RejectedCandidate.name.ilike(f"%{q.strip()}%"))
    total = query.count()
    rows = (query.order_by(RejectedCandidate.last_seen.desc(), RejectedCandidate.id)
            .offset(max(0, offset)).limit(max(1, min(limit, 500))).all())
    return {"total": total, "items": [{
        "id": str(c.id), "name": c.name, "kind": c.kind, "score": c.score,
        "reasons": [x for x in (c.reasons or []) if (x.get("weight") or 0) < 0],
        "description": (c.data or {}).get("one_liner") or (c.data or {}).get("description"),
        "excerpt": (c.source_excerpt or "")[:600], "source": c.source_name or c.source,
        "source_url": c.source_url, "seen_count": c.seen_count,
        "first_seen": c.first_seen, "last_seen": c.last_seen,
    } for c in rows]}


@router.get("/{review_id}")
def get_review(review_id: str, db: Session = Depends(get_db)):
    """Full side-by-side detail for one review."""
    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Review not found")
    master = db.query(Startup).filter(Startup.id == r.master_id).first() if r.master_id else None
    return {
        "id": str(r.id),
        "review_type": r.review_type,
        "risk_level": r.risk_level,
        "status": r.status,
        "confidence": r.confidence,
        "evidence": r.evidence,
        "llm_explanation": r.llm_explanation,
        "source": r.source,
        "run_id": r.run_id,
        "created_at": r.created_at,
        "master": _row_to_startup_dict(master) if master else None,
        "master_excerpt": (master.source_excerpt or "")[:1500] if master else None,
        "master_id": str(r.master_id) if r.master_id else None,
        "incoming": r.incoming_data,
        "incoming_id": str(r.incoming_id) if r.incoming_id else None,
        "proposed_changes": r.proposed_changes,
    }


def _do_approve(db, r: DuplicateReview) -> dict:
    """
    Shared by the single-item and bulk approve endpoints.
    field_update       → apply the proposed changes to the master.
    duplicate/anomaly  → merge the incoming row into the master (one canonical id).
    Raises HTTPException on invalid state — caller decides whether that
    aborts the whole request (single) or is caught per-item (bulk).
    """
    if r.status != "pending":
        raise HTTPException(status_code=409, detail=f"Review already {r.status}")

    master = db.query(Startup).filter(Startup.id == r.master_id).first()
    if not master:
        raise HTTPException(status_code=410, detail="Master record no longer exists")

    if r.review_type == "field_update":
        _apply_field_updates(db, master, r.proposed_changes)
        _reindex(db, master)
        result = {"applied_fields": list((r.proposed_changes or {}).keys())}
    elif r.review_type == "legitimacy_check":
        # "Keep — it is a startup." Remembered on the record so nothing asks again.
        from sqlalchemy.orm.attributes import flag_modified
        raw = dict(master.raw_data or {})
        raw["_legitimacy"] = {**(raw.get("_legitimacy") or {}), "settled": "kept by a person"}
        master.raw_data = raw
        flag_modified(master, "raw_data")
        result = {"kept": str(master.id)}
    else:  # possible_duplicate | anomaly
        loser = db.query(Startup).filter(Startup.id == r.incoming_id).first()
        if loser and str(loser.id) != str(master.id):
            _merge_records(db, master, loser, r.incoming_data)
            _reindex(db, master)
            result = {"merged_into": str(master.id), "deleted": str(r.incoming_id)}
        else:
            result = {"note": "incoming row missing or same as master — nothing to merge"}

    r.status = "approved"
    r.resolved_at = datetime.utcnow()
    db.commit()
    return {"status": "approved", "review_type": r.review_type, **result}


@router.post("/{review_id}/approve")
def approve_review(review_id: str, db: Session = Depends(get_db)):
    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Review not found")
    return _do_approve(db, r)


@router.post("/{review_id}/undo-merge")
def undo_merge(review_id: str, db: Session = Depends(get_db)):
    """
    Reverse an approved possible_duplicate/anomaly merge: reinsert the
    deleted "incoming" row from the review's own incoming_data snapshot
    (kept even after approval, specifically for this) under its original
    deterministic id, re-embed it to Qdrant, then flip the review back to
    rejected + record a known-different suppression so it won't be
    re-flagged the next time this source is re-ingested.

    The master it was merged into is left untouched — _fill_empty_fields
    only ever fills fields that were blank, so the merge could not have
    overwritten already-populated master data; there's nothing to revert
    there. This mirrors the manual recovery done live 29 Jul for an
    accidental Swiss Founders Fund / BLP Digital merge.

    Best-effort, disclosed limits: the original source_url/source_name
    aren't preserved in incoming_data (never were), so the restored row's
    provenance says "restored via undo" rather than the true original
    source; source_excerpt is only recoverable for merges that happened
    after this endpoint shipped (earlier snapshots never captured it) —
    older restores come back "unverified, no excerpt on file", same as any
    pre-H-1 legacy record.
    """
    # A field-level merge (Phase 3) CAN overwrite populated master fields, so
    # the reasoning above — "nothing to revert on the master" — no longer
    # holds for one. If this review was resolved that way there is a snapshot
    # recording exactly which keeper fields changed and what they were, and
    # only that path can put them back. Delegating is not a convenience here:
    # falling through would restore the deleted row while silently leaving the
    # master's overwritten values in place, which is a quieter and worse
    # failure than refusing.
    from database.models import MergeSnapshot
    from processing.field_merge import undo_merge as _undo_field_merge

    snap = (db.query(MergeSnapshot)
            .filter(MergeSnapshot.review_id == review_id,
                    MergeSnapshot.undone_at.is_(None))
            .order_by(MergeSnapshot.created_at.desc()).first())
    if snap is not None:
        result = _undo_field_merge(db, snap.id)
        if result.get("status") == "conflict":
            raise HTTPException(status_code=409, detail=result["detail"])
        r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
        if r is not None:
            r.status = "rejected"
            r.resolved_at = datetime.utcnow()
            if r.master_id and r.incoming_id:
                db.add(SuppressedMatch(kind="known_different",
                                       master_id=r.master_id, other_id=r.incoming_id))
            db.commit()
        return {"status": "undone", "via": "field_merge_snapshot", **result}

    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Review not found")
    if r.review_type not in ("possible_duplicate", "anomaly"):
        raise HTTPException(status_code=400, detail="Only a possible-duplicate/anomaly merge can be undone")
    if r.status != "approved":
        raise HTTPException(status_code=409, detail=f"Review is {r.status}, not approved — nothing to undo")
    if not r.incoming_id or not r.incoming_data:
        raise HTTPException(status_code=422, detail="This review has no recoverable incoming-record data")

    if db.query(Startup).filter(Startup.id == r.incoming_id).first() is not None:
        raise HTTPException(
            status_code=409,
            detail="The incoming record still exists — approving this review didn't merge/delete anything, so there's nothing to undo",
        )
    master = db.query(Startup).filter(Startup.id == r.master_id).first()
    if master is None:
        raise HTTPException(status_code=410, detail="The record this was merged into no longer exists — can't safely undo")

    from processing.deduplicator import extract_domain, generate_fingerprint, name_to_stable_uuid
    from processing.storage import _insert_master, _score_and_index
    from embeddings.embedder import embedder
    from vector_db.qdrant_store import qdrant_store

    startup = dict(r.incoming_data)
    name = (startup.get("name") or r.incoming_name or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="Incoming data has no name — can't reinsert")

    website = startup.get("website") or ""
    domain = extract_domain(website)
    fingerprint = generate_fingerprint(name, website) if domain else None
    stable_id = name_to_stable_uuid(name, website)
    if not stable_id:
        raise HTTPException(status_code=422, detail="Could not derive an identity for the incoming record")
    if db.query(Startup).filter(Startup.id == stable_id).first() is not None:
        raise HTTPException(status_code=409, detail="A record with this identity already exists — can't safely reinsert")
    if str(stable_id) != str(r.incoming_id):
        logger.warning(
            f"[Reviews] Undo-merge id mismatch for '{name}': incoming_data now "
            f"derives {stable_id}, review recorded {r.incoming_id} — reinserting "
            f"under the freshly-derived id."
        )

    now = datetime.utcnow()
    source = r.source or "manual"
    source_entry = {
        "source": source,
        "source_name": None,
        "url": "",
        "date": now.isoformat(),
        "extracted_at": r.created_at.isoformat() if r.created_at else now.isoformat(),
        "run_id": r.run_id,
        "note": "Restored via Undo merge — original source_url wasn't preserved in the review snapshot",
    }
    published_date = startup.get("published_date")

    incoming_vector = embedder.embed(embedder.build_startup_text(startup))
    row = _insert_master(db, startup, name, website, fingerprint, stable_id,
                          source, "", source_entry, published_date, now)
    row.created_at = r.created_at or now
    row.extracted_at = r.created_at or now
    db.commit()
    _score_and_index(row, startup, incoming_vector, fingerprint, source, "",
                      published_date, db, qdrant_store, flag_modified)

    db.add(SuppressedMatch(kind="known_different", master_id=r.master_id, other_id=row.id))
    r.status = "rejected"
    r.resolved_at = datetime.utcnow()
    db.commit()

    return {
        "status": "undone",
        "restored_id": str(row.id),
        "restored_name": name,
        "review_status": r.status,
    }


def _do_reject(db, r: DuplicateReview) -> dict:
    """
    Shared by the single-item and bulk reject endpoints. Discard and
    remember the decision so the same thing is not re-flagged:
      field_update       → suppress each (master_id, field, rejected value)
      duplicate/anomaly  → record the (master_id, incoming_id) known-different pair

    The status check stays here (not in the shared contract) because only
    an API caller can turn it into the right HTTP response — see
    processing/review_actions.record_rejection's docstring for why it
    doesn't raise on this itself.
    """
    if r.status != "pending":
        raise HTTPException(status_code=409, detail=f"Review already {r.status}")

    if r.review_type == "legitimacy_check":
        # "Not a startup" — out of the startups table, into Rejected (restorable).
        from processing import legitimacy
        reasons = list(((r.evidence or {}).get("legitimacy") or {}).get("reasons") or [])
        reasons.append({"signal": "person_said_not_a_startup", "weight": -9, "detail": "a person said: not a startup"})
        cid = legitimacy.move_out(db, str(r.master_id), reasons=reasons,
                                  kind=((r.evidence or {}).get("judge") or {}).get("entity_type"), by="a person")
        # (r itself is gone — remove_startup deletes the reviews naming the record)
        return {"status": "rejected", "review_type": "legitimacy_check", "rejected_candidate": cid}

    from processing.review_actions import record_rejection
    return record_rejection(db, r)


@router.post("/{review_id}/reject")
def reject_review(review_id: str, db: Session = Depends(get_db)):
    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Review not found")
    return _do_reject(db, r)


class BulkReviewRequest(BaseModel):
    ids: List[str]


@router.post("/bulk-approve")
@_not_a_judgement
async def bulk_approve_reviews(request: BulkReviewRequest, db: Session = Depends(get_db)):
    """
    Approve a human-selected set of reviews in one call (Phase Q4, 29 Jul —
    built after the queue hit 1,010 pending; a bulk-select toolbar in the
    Review Inbox calls this). Still 100% human-triggered — nothing here
    auto-approves anything the human didn't explicitly select; this is a
    click-count reduction, not a change to the "human approves everything"
    rule. One bad id never aborts the rest: each review is approved
    independently and its own failure is reported, not raised.
    """
    if not request.ids:
        raise HTTPException(status_code=422, detail="ids must not be empty")

    approved, failed = [], []
    for review_id in request.ids:
        r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
        if not r:
            failed.append({"id": review_id, "error": "not found"})
            continue
        try:
            _do_approve(db, r)
            approved.append(review_id)
        except HTTPException as exc:
            db.rollback()
            failed.append({"id": review_id, "error": exc.detail})
        except Exception as exc:
            db.rollback()
            logger.error(f"[Reviews] bulk-approve failed for {review_id}: {exc}")
            failed.append({"id": review_id, "error": str(exc)})

    return {"approved": len(approved), "failed": failed, "total": len(request.ids)}


@router.post("/bulk-reject")
@_not_a_judgement
async def bulk_reject_reviews(request: BulkReviewRequest, db: Session = Depends(get_db)):
    """Same shape as bulk-approve, for reject. See its docstring."""
    if not request.ids:
        raise HTTPException(status_code=422, detail="ids must not be empty")

    rejected, failed = [], []
    for review_id in request.ids:
        r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
        if not r:
            failed.append({"id": review_id, "error": "not found"})
            continue
        try:
            _do_reject(db, r)
            rejected.append(review_id)
        except HTTPException as exc:
            db.rollback()
            failed.append({"id": review_id, "error": exc.detail})
        except Exception as exc:
            db.rollback()
            logger.error(f"[Reviews] bulk-reject failed for {review_id}: {exc}")
            failed.append({"id": review_id, "error": str(exc)})

    return {"rejected": len(rejected), "failed": failed, "total": len(request.ids)}


class BulkResolveFilteredRequest(BaseModel):
    action: str                       # "approve" | "reject"
    status: Optional[str] = "pending"
    review_type: Optional[str] = None
    risk_level: Optional[str] = None
    q: Optional[str] = None
    run_id: Optional[str] = None
    evidence_level: Optional[str] = None
    dry_run: bool = True


@router.post("/bulk-resolve-filtered")
@_not_a_judgement
async def bulk_resolve_filtered(request: BulkResolveFilteredRequest, db: Session = Depends(get_db)):
    """
    Approve or reject EVERY review matching a filter, not just what's
    loaded in the UI (Phase Z-4, 12 Aug 2026) — the flat-list counterpart
    to bulk-approve/bulk-reject's id-list, for a queue too large to
    select-then-click through in pages of <=200. Same filter surface as
    GET /reviews (_filtered_reviews), so "resolve everything matching what
    I'm looking at" is the whole feature.

    dry_run=True (the default — this project's standing convention after
    the 12 Aug review-queue incident) writes nothing and returns the count
    that WOULD be affected. The dashboard button calls this first and shows
    the real number in a confirm dialog before ever passing dry_run=false.

    Reuses _do_approve/_do_reject exactly, one review at a time — no new
    resolution logic, just a different way of selecting which reviews to
    run it on. One bad row never aborts the rest, same as bulk-approve/
    bulk-reject.
    """
    if request.action not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail="action must be 'approve' or 'reject'")

    query = _filtered_reviews(
        db, status=request.status, review_type=request.review_type,
        risk_level=request.risk_level, q=request.q, run_id=request.run_id,
        evidence_level=request.evidence_level,
    )
    matched = query.all()

    if request.dry_run:
        by_type: dict = {}
        for r in matched:
            by_type[r.review_type] = by_type.get(r.review_type, 0) + 1
        return {"dry_run": True, "matched": len(matched), "by_review_type": by_type}

    do = _do_approve if request.action == "approve" else _do_reject
    resolved, failed = [], []
    for r in matched:
        try:
            if request.action == "approve" and r.review_type == "field_update":
                # Multi-candidate safety guard (Phase Z, 12 Aug 2026 incident —
                # see _has_conflicting_pending_fill's docstring). A filter can
                # sweep in several pending reviews that each propose a
                # DIFFERENT value for the same (master, field); applying them
                # one at a time via _do_approve trusts each review's own
                # frozen snapshot and lets the last one processed silently
                # win, exactly like the incident this guard exists to
                # prevent. Refuse and leave pending rather than guess — the
                # dashboard's grouped bulk-resolve (majority vote, whole-
                # group-or-nothing) or a human is what should decide.
                from processing.storage import _has_conflicting_pending_fill
                conflicting_field = next(
                    (field for field, change in (r.proposed_changes or {}).items()
                     if _has_conflicting_pending_fill(db, r.master_id, field, change.get("new"))),
                    None,
                )
                if conflicting_field:
                    failed.append({
                        "id": str(r.id),
                        "error": (
                            f"Skipped — another pending review proposes a different "
                            f"value for '{conflicting_field}'; resolve via grouped "
                            f"bulk-resolve or manually"
                        ),
                    })
                    continue

            do(db, r)
            resolved.append(str(r.id))
        except HTTPException as exc:
            db.rollback()
            failed.append({"id": str(r.id), "error": exc.detail})
        except Exception as exc:
            db.rollback()
            logger.error(f"[Reviews] bulk-resolve-filtered failed for {r.id}: {exc}")
            failed.append({"id": str(r.id), "error": str(exc)})

    logger.info(f"[Reviews] bulk-resolve-filtered({request.action}): "
                f"{len(resolved)} resolved, {len(failed)} failed, of {len(matched)} matched")
    return {"dry_run": False, "action": request.action,
            "resolved": len(resolved), "failed": failed, "total": len(matched)}


class GroupedBulkResolveRequest(BaseModel):
    master_ids: Optional[List[str]] = None   # only these startups (the inbox's selected rows)
    q: Optional[str] = None
    risk_level: Optional[str] = None
    run_id: Optional[str] = None
    evidence_level: Optional[str] = None
    dry_run: bool = True


@router.post("/grouped/bulk-resolve")
@_not_a_judgement
async def bulk_resolve_grouped(request: GroupedBulkResolveRequest, db: Session = Depends(get_db)):
    """
    Auto-pick the majority candidate for every field across every pending
    startup group matching a filter (Phase Z-4, 12 Aug 2026), applying it
    through the exact same machinery POST /reviews/grouped/{id}/resolve
    uses per group (_apply_field_updates + one _reindex + per-review
    approve/suppress-reject) — this just computes `selections` from vote
    counts instead of a human's explicit picks.

    SAFETY RULE, non-negotiable after the 12 Aug multi-candidate clobber
    incident (see scripts/revert_multi_candidate_clobbers.py's post-
    mortem): a group is resolved ONLY IF every field it proposes has a
    clear majority winner (strictly more votes than the runner-up). If
    EVEN ONE field in the group is a true tie, the ENTIRE group is skipped
    and left fully pending — never partially resolved. A single review can
    propose several fields at once; closing it over its majority-decided
    fields while leaving a tied field dangling would silently destroy that
    tied field's candidate evidence, since the review carrying that vote
    would no longer be pending anywhere. Whole-group-or-nothing costs some
    otherwise-resolvable fields sitting pending alongside a genuine tie —
    an acceptable trade given what got clobbered the last time this
    shortcut was taken.

    dry_run=True (default) writes nothing — returns counts only.
    """
    from collections import defaultdict

    query = _filtered_reviews(
        db, status="pending", review_type="field_update", risk_level=request.risk_level,
        q=request.q, run_id=request.run_id, evidence_level=request.evidence_level,
    )
    if request.master_ids is not None:
        query = query.filter(DuplicateReview.master_id.in_(request.master_ids))
    rows = query.all()

    by_master = defaultdict(list)
    for r in rows:
        by_master[str(r.master_id)].append(r)

    resolvable, skipped_tie = [], []
    for mid, members in by_master.items():
        fields = defaultdict(lambda: defaultdict(int))
        for r in members:
            for field, change in (r.proposed_changes or {}).items():
                fields[field][str(change.get("new"))] += 1

        has_tie = False
        winners = {}
        for field, counts in fields.items():
            ordered = sorted(counts.items(), key=lambda kv: -kv[1])
            if len(ordered) > 1 and ordered[0][1] == ordered[1][1]:
                has_tie = True
                break
            winners[field] = ordered[0][0]

        (skipped_tie if has_tie else resolvable).append((mid, members, winners))

    if request.dry_run:
        fields_would_apply = sum(len(w) for _, _, w in resolvable)
        return {
            "dry_run": True,
            "groups_matched": len(by_master),
            "groups_resolvable": len(resolvable),
            "groups_skipped_tie": len(skipped_tie),
            "fields_would_apply": fields_would_apply,
        }

    resolved_masters, errors = [], []
    for mid, members, winners in resolvable:
        try:
            master = db.query(Startup).filter(Startup.id == mid).first()
            if not master:
                errors.append({"master_id": mid, "error": "master no longer exists"})
                continue

            to_apply = {}
            for field, value in winners.items():
                source_meta = None
                for r in members:
                    change = (r.proposed_changes or {}).get(field)
                    if change is not None and change.get("new") == value:
                        source_meta = change
                        break
                to_apply[field] = {
                    "old": getattr(master, field, None), "new": value,
                    "incoming_source": (source_meta or {}).get("incoming_source"),
                    "incoming_extracted_at": (source_meta or {}).get("incoming_extracted_at"),
                }

            _apply_field_updates(db, master, to_apply)
            db.commit()
            _reindex(db, master)  # commits internally — one reindex per group

            now = datetime.utcnow()
            approved_ids, rejected_ids = [], []
            for r in members:
                proposed = r.proposed_changes or {}
                member_approved = bool(proposed) and all(
                    winners.get(field) == change.get("new") for field, change in proposed.items()
                )
                if member_approved:
                    r.status = "approved"
                    approved_ids.append(str(r.id))
                else:
                    for field, change in proposed.items():
                        db.add(SuppressedMatch(
                            kind="rejected_value", master_id=r.master_id,
                            field=field, value=str(change.get("new")),
                        ))
                    r.status = "rejected"
                    rejected_ids.append(str(r.id))
                r.resolved_at = now
            db.commit()
            resolved_masters.append(mid)
        except Exception as exc:
            db.rollback()
            logger.error(f"[Reviews] grouped bulk-resolve failed for master {mid}: {exc}")
            errors.append({"master_id": mid, "error": str(exc)})

    logger.info(f"[Reviews] grouped bulk-resolve: {len(resolved_masters)} groups resolved, "
                f"{len(skipped_tie)} skipped (tie), {len(errors)} errors")
    return {
        "dry_run": False,
        "groups_resolved": len(resolved_masters),
        "groups_skipped_tie": len(skipped_tie),
        "errors": errors,
    }


@router.post("/grouped/{master_id}/delete", dependencies=[Depends(require_reason)])
def delete_grouped_startup(master_id: str, block: bool = Query(True), db: Session = Depends(get_db)):
    """
    Delete the startup a grouped Review Inbox entry is about — "this is not a
    startup" (DZ.S, 14 Oct 2026). All its pending changes go with it. With
    block=true (default) its name and domain are also put on the block list so
    the next crawl does not bring it back.
    """
    from processing import exclusions
    done = exclusions.remove_startup(db, master_id, block=block,
                                     reason="Not a startup — deleted from the Review Inbox")
    if done is None:
        raise HTTPException(status_code=410, detail="That record is already gone")
    return {"status": "deleted", **done}


@router.post("/{review_id}/delete", dependencies=[Depends(require_reason)])
def delete_review_data(
    review_id: str,
    target: str = Query(..., description='"incoming" | "master" | "both"'),
    block: bool = Query(False, description="also stop the deleted record(s) being ingested again"),
    db: Session = Depends(get_db),
):
    """
    Permanently remove the master and/or incoming record tied to this
    review — the third outcome besides approve (merge) and reject (keep
    both, remember they're different): sometimes a reviewer wants neither —
    the data itself is wrong or out of scope (e.g. a non-European company
    an extraction pulled in by mistake) and should just be gone.

    target="incoming": delete only the incoming record (the common case —
      an out-of-scope/bad extraction flagged against an otherwise-fine
      master). Only valid for possible_duplicate/anomaly, which have a
      separate incoming row; field_update has none (incoming_id is always
      NULL there — see DuplicateReview's docstring).
    target="master": delete only the master.
    target="both": delete both records.

    Any OTHER pending review whose subject just got deleted is cleaned up
    too (it would otherwise dangle on a vanished record). This review is
    marked "deleted" — distinct from "rejected", so the audit trail is
    honest about what actually happened.
    """
    if target not in ("incoming", "master", "both"):
        raise HTTPException(status_code=422, detail='target must be "incoming", "master", or "both"')

    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Review not found")
    if r.status != "pending":
        raise HTTPException(status_code=409, detail=f"Review already {r.status}")

    if target in ("incoming", "both") and not r.incoming_id:
        raise HTTPException(
            status_code=422,
            detail="This review has no separate incoming record to delete "
                   "(field_update reviews only have a master) — use target=master",
        )

    from processing import exclusions
    why = "Not a startup — deleted from the Review Inbox"
    deleted = []
    if target in ("incoming", "both"):
        d = exclusions.remove_startup(db, r.incoming_id, block=block, reason=why, keep_review_id=review_id)
        if d:
            deleted.append({"role": "incoming", **d})
    if target in ("master", "both") and r.master_id:
        d = exclusions.remove_startup(db, r.master_id, block=block, reason=why, keep_review_id=review_id)
        if d:
            deleted.append({"role": "master", **d})

    if not deleted:
        raise HTTPException(status_code=410, detail="Nothing left to delete — record(s) already gone")

    r.status = "deleted"
    r.resolved_at = datetime.utcnow()
    db.commit()
    return {"status": "deleted", "review_type": r.review_type, "deleted": deleted}


# ── Field-level merge (Phase 3) ───────────────────────────────────────────────

@router.get("/{review_id}/merge-preview")
def merge_preview(review_id: str, db: Session = Depends(get_db)):
    """
    Field-by-field comparison for a possible_duplicate review.

    `differs` lets the UI collapse the fields where both records agree, so a
    human only reads the genuine conflicts.
    """
    from processing.field_merge import build_merge_preview

    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if r is None:
        raise HTTPException(status_code=404, detail="Review not found")
    keeper = db.query(Startup).filter(Startup.id == r.master_id).first()
    loser = db.query(Startup).filter(Startup.id == r.incoming_id).first() if r.incoming_id else None
    if keeper is None or loser is None:
        raise HTTPException(status_code=409,
                            detail="Both records must still exist to merge them")
    return {
        "review_id": str(r.id),
        "keeper": {"id": str(keeper.id), "name": keeper.name,
                   "created_at": keeper.created_at.isoformat() if keeper.created_at else None},
        "incoming": {"id": str(loser.id), "name": loser.name,
                     "created_at": loser.created_at.isoformat() if loser.created_at else None},
        "fields": build_merge_preview(keeper, loser),
    }


class MergeRequest(BaseModel):
    choices: dict = {}          # {field: "keeper" | "incoming"}


@router.post("/{review_id}/merge")
def merge_review(review_id: str, request: MergeRequest, db: Session = Depends(get_db)):
    """
    Apply a field-level merge and resolve the review.

    A snapshot is written before anything is touched — see
    processing/field_merge.py for why that is a precondition rather than a
    nicety. The response carries the snapshot id so the UI can offer undo
    immediately.
    """
    from processing.field_merge import merge_records

    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if r is None:
        raise HTTPException(status_code=404, detail="Review not found")
    if r.status != "pending":
        raise HTTPException(status_code=409, detail=f"Review already {r.status}")
    keeper = db.query(Startup).filter(Startup.id == r.master_id).first()
    loser = db.query(Startup).filter(Startup.id == r.incoming_id).first() if r.incoming_id else None
    if keeper is None or loser is None:
        raise HTTPException(status_code=409,
                            detail="Both records must still exist to merge them")

    result = merge_records(db, keeper, loser, request.choices or {}, review_id=r.id)
    r.status = "approved"
    r.resolved_at = datetime.utcnow()
    db.commit()
    _reindex(db, keeper)
    return {"status": "merged", **result}


@router.get("/merges/recent")
def recent_merges(limit: int = 30, db: Session = Depends(get_db)):
    """Recent merges, newest first, with whether each can still be undone."""
    from database.models import MergeSnapshot

    rows = (db.query(MergeSnapshot)
            .order_by(MergeSnapshot.created_at.desc())
            .limit(max(1, min(limit, 200))).all())
    # Which of these did the nightly job do, rather than a person? The audit
    # entry lives on the review the job merged through.
    review_ids = [m.review_id for m in rows if m.review_id]
    via = {r.id: (r.evidence or {}).get("auto_merge", {}).get("via", "nightly")
           for r in db.query(DuplicateReview).filter(DuplicateReview.id.in_(review_ids)).all()
           if "auto_merge" in (r.evidence or {})} if review_ids else {}
    return {"merges": [{
        "automatic": m.review_id in via,
        "via": via.get(m.review_id),          # "nightly" | "dedup-button" | None (a person's own merge)
        "id": str(m.id),
        "keeper_name": m.keeper_name,
        "loser_name": m.loser_name,
        "fields_taken": sorted(f for f, side in (m.choices or {}).items() if side == "incoming"),
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "undone_at": m.undone_at.isoformat() if m.undone_at else None,
        "can_undo": m.undone_at is None,
    } for m in rows]}


@router.post("/merges/{snapshot_id}/undo")
def undo_merge_route(snapshot_id: str, db: Session = Depends(get_db)):
    """Recreate the merged-away record and roll back the keeper's changed fields."""
    from processing.field_merge import undo_merge

    result = undo_merge(db, snapshot_id)
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail="No such merge")
    if result["status"] == "conflict":
        raise HTTPException(status_code=409, detail=result["detail"])
    return result



# ── "Is it a startup?" — rename a held record, and the Rejected list ─────────

class RenameRequest(BaseModel):
    name: str


@router.post("/{review_id}/rename")
def rename_and_keep(review_id: str, request: RenameRequest, db: Session = Depends(get_db)):
    """A held record whose name was a founder or a description: a person gives
    the real company name; the record is renamed and kept."""
    from processing.deduplicator import normalize_company_name

    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if not r or r.review_type != "legitimacy_check":
        raise HTTPException(status_code=404, detail="Not an 'is this a startup?' review")
    new = (request.name or "").strip()
    if len(new) < 2:
        raise HTTPException(status_code=422, detail="Give the company's name")
    master = db.query(Startup).filter(Startup.id == r.master_id).first()
    if not master:
        raise HTTPException(status_code=410, detail="Record no longer exists")
    old = master.name
    from processing.change_log import changes_from
    with changes_from("human", detail="renamed in 'Is this a startup?'"):
        master.name = new
        master.normalized_name = normalize_company_name(new)
        db.flush()
    r.master_name = new
    out = _do_approve(db, r)
    _reindex(db, master)
    return {**out, "renamed": {"from": old, "to": new}}


class RejectedBulkRequest(BaseModel):
    ids: List[str]
    action: str          # restore | delete


@router.post("/rejected-candidates/bulk")
def rejected_candidates_bulk(request: RejectedBulkRequest, db: Session = Depends(get_db), http: Request = None):
    """Restore (store as a startup) or delete (forget) rejected names."""
    from database.models import RejectedCandidate
    from processing import legitimacy

    if request.action not in ("restore", "delete"):
        raise HTTPException(status_code=422, detail="action must be restore or delete")
    if request.action == "delete" and http is not None:   # None: called in-process, not over HTTP
        require_reason(http)
    done, failed = [], []
    for cid in request.ids:
        try:
            if request.action == "restore":
                done.append(legitimacy.restore(db, cid))
            else:
                c = db.query(RejectedCandidate).filter(RejectedCandidate.id == cid).first()
                if c is None or c.status != "rejected":
                    raise LookupError("not a rejected candidate")
                c.status, c.resolved_at = "deleted", datetime.utcnow()
                db.commit()
                done.append({"id": cid, "name": c.name})
        except Exception as exc:
            db.rollback()
            failed.append({"id": cid, "error": str(exc)[:200]})
    return {"action": request.action, "done": done, "failed": failed}
