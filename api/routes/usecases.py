"""
Ask HubDrive (processing/use_case.py): paste a request, see which of our
startups fit each need. The API only stores and queues; the worker reads the
request and runs the search.

  POST   /usecases                 {text, title?, partner?} — store it, start reading it
  GET    /usecases                 earlier requests, newest first, with counts
  GET    /usecases/{id}            the request, its needs and rules, the results, the job
  PATCH  /usecases/{id}            {title?, partner?, breakdown?} — edit the needs and rules
  POST   /usecases/{id}/reread     read the pasted text again
  POST   /usecases/{id}/search     search our database for every need (a job)
  POST   /usecases/{id}/stop       stop a running search
  DELETE /usecases/{id}            to the Trash, with a reason
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.identity import require_reason
from database.connection import get_db
from database.models import CandidateEvent, Startup, UseCase, UseCaseCandidate
from processing import actor, jobs, use_case

router = APIRouter()

MAX_TEXT = 20000


class NewUseCase(BaseModel):
    text: str
    title: Optional[str] = None
    partner: Optional[str] = None


class EditUseCase(BaseModel):
    title: Optional[str] = None
    partner: Optional[str] = None
    breakdown: Optional[dict] = None


def _get(db, uc_id: str) -> UseCase:
    try:
        uc = db.get(UseCase, uc_id)
    except Exception:
        uc = None
    if uc is None:
        raise HTTPException(status_code=404, detail="This request no longer exists")
    return uc


def _job(uc) -> Optional[dict]:
    job = jobs.get(uc.job_id) if uc.job_id else None
    if not job:
        return None
    return {k: job[k] for k in ("id", "kind", "status", "progress", "error", "started_at", "finished_at")}


def _busy(uc) -> bool:
    job = _job(uc)
    return bool(job and job["status"] in jobs.UNFINISHED)


def _queue(db, uc, kind: str) -> None:
    uc.job_id = jobs.enqueue(kind, {"use_case_id": str(uc.id), "by": actor.who()},
                             requested_by=actor.who() or "dashboard")
    db.commit()


def _counts(db, ids) -> dict:
    out = {}
    if not ids:
        return out
    for uc_id, fit in db.query(UseCaseCandidate.use_case_id, UseCaseCandidate.fit).filter(
            UseCaseCandidate.use_case_id.in_(ids)).all():
        c = out.setdefault(str(uc_id), {})
        c[fit] = c.get(fit, 0) + 1
    return out


def _summary(uc, counts: dict) -> dict:
    bd = uc.breakdown or {}
    return {
        "id": str(uc.id), "title": uc.title, "partner": uc.partner, "status": uc.status,
        "created_by": uc.created_by, "created_at": uc.created_at.isoformat() if uc.created_at else None,
        "searched_at": uc.searched_at.isoformat() if uc.searched_at else None,
        "areas": [a.get("title") for a in bd.get("areas") or []],
        "counts": counts, "startups": sum(v for k, v in counts.items() if k in ("strong", "partial")),
    }


@router.post("")
def create(body: NewUseCase, db: Session = Depends(get_db)):
    text = (body.text or "").strip()
    if len(text) < 3:
        raise HTTPException(status_code=422, detail="Paste the request or describe what the partner needs")
    if len(text) > MAX_TEXT:
        raise HTTPException(status_code=422, detail=f"That's longer than {MAX_TEXT:,} characters — paste the part that describes the need")
    uc = UseCase(title=(body.title or "").strip()[:300] or None, partner=(body.partner or "").strip()[:200] or None,
                 raw_text=text, status="new", created_by=actor.who_or_automatic())
    db.add(uc)
    db.flush()
    db.add(CandidateEvent(use_case_id=uc.id, kind="created", detail={}, by=actor.who_or_automatic()))
    _queue(db, uc, "use_case_breakdown")
    return detail(str(uc.id), db)


@router.get("")
def list_use_cases(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.query(UseCase).order_by(UseCase.created_at.desc(), UseCase.id).limit(min(limit, 200)).all()
    counts = _counts(db, [r.id for r in rows])
    return {"use_cases": [_summary(r, counts.get(str(r.id), {})) for r in rows]}


@router.get("/{uc_id}")
def detail(uc_id: str, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    bd = uc.breakdown or {}
    cands = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
    info = {}
    ids = [c.startup_id for c in cands if c.startup_id]
    if ids:
        for s in db.query(Startup.id, Startup.city, Startup.country, Startup.website,
                          Startup.short_description, Startup.founded_year).filter(Startup.id.in_(ids)).all():
            info[str(s.id)] = {"city": s.city, "country": s.country, "website": s.website,
                               "short_description": s.short_description, "founded_year": s.founded_year}
    areas = [{"title": a["title"], "candidates": []} for a in bd.get("areas") or []]
    for c in sorted(cands, key=lambda c: use_case.sort_key({"fit": c.fit, "score": c.score})):
        row = {"id": str(c.id), "startup_id": str(c.startup_id) if c.startup_id else None, "name": c.name,
               "fit": c.fit, "reason": c.reason, "quote": c.quote, "grounded": c.grounded,
               "usp_line": c.usp_line, "score": c.score, "signals": c.signals or [], "stage": c.stage,
               "in_hubdrive": str(c.startup_id) in info, **info.get(str(c.startup_id), {})}
        if 0 <= (c.area or 0) < len(areas):
            areas[c.area]["candidates"].append(row)
    last = (db.query(CandidateEvent).filter(CandidateEvent.use_case_id == uc.id, CandidateEvent.kind == "searched")
            .order_by(CandidateEvent.at.desc()).first())
    return {
        **_summary(uc, _counts(db, [uc.id]).get(str(uc.id), {})),
        "text": uc.raw_text,
        "text_forgotten": uc.raw_text_deleted_at.isoformat() if uc.raw_text_deleted_at else None,
        "breakdown": {"areas": bd.get("areas") or [], "criteria": bd.get("criteria") or {},
                      # The names themselves stay out of the page; they are
                      # only used to keep them out of web searches (U2).
                      "private_terms": len(bd.get("private_terms") or [])},
        "results": areas, "error": uc.error, "job": _job(uc),
        "last_search": (last.detail or {}) if last else None,
    }


@router.patch("/{uc_id}")
def edit(uc_id: str, body: EditUseCase, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    if body.title is not None:
        uc.title = body.title.strip()[:300] or use_case.default_title(uc.breakdown or {})
    if body.partner is not None:
        uc.partner = body.partner.strip()[:200] or None
    if body.breakdown is not None:
        if _busy(uc):
            raise HTTPException(status_code=409, detail="Wait until the current search has finished")
        bd = use_case.validate({**body.breakdown,
                                "private_terms": (uc.breakdown or {}).get("private_terms") or []})
        if not bd["areas"]:
            raise HTTPException(status_code=422, detail="Keep at least one need")
        uc.breakdown = bd
        if uc.status in ("new", "failed"):
            uc.status = "understood"
        db.add(CandidateEvent(use_case_id=uc.id, kind="edited", detail={"areas": len(bd["areas"])},
                              by=actor.who_or_automatic()))
    db.commit()
    return detail(uc_id, db)


@router.post("/{uc_id}/reread")
def reread(uc_id: str, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    if not uc.raw_text:
        raise HTTPException(status_code=409, detail="The pasted text was already deleted (kept 90 days)")
    if _busy(uc):
        raise HTTPException(status_code=409, detail="HubDrive is still working on this request")
    uc.status, uc.error = "new", None
    _queue(db, uc, "use_case_breakdown")
    return detail(uc_id, db)


@router.post("/{uc_id}/search")
def search(uc_id: str, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    if not (uc.breakdown or {}).get("areas"):
        raise HTTPException(status_code=409, detail="HubDrive hasn't understood the request yet")
    if _busy(uc):
        raise HTTPException(status_code=409, detail="HubDrive is still working on this request")
    uc.status, uc.error = "searching", None
    _queue(db, uc, "use_case_analyse")
    return detail(uc_id, db)


@router.post("/{uc_id}/stop")
def stop(uc_id: str, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    if uc.job_id and _busy(uc):
        jobs.request_cancel(uc.job_id)
    return detail(uc_id, db)


@router.delete("/{uc_id}", dependencies=[Depends(require_reason)])
def delete(uc_id: str, db: Session = Depends(get_db)):
    from processing import trash

    uc = _get(db, uc_id)
    if uc.job_id and _busy(uc):
        jobs.request_cancel(uc.job_id)
    cands = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
    events = db.query(CandidateEvent).filter(CandidateEvent.use_case_id == uc.id).all()
    item = trash.put(db, "use_case", uc.id, uc.title or "Request", trash.row_data(uc),
                     extra={"candidates": [trash.row_data(c) for c in cands],
                            "events": [trash.row_data(e) for e in events]})
    for c in cands:
        db.delete(c)
    for e in events:
        db.delete(e)
    db.delete(uc)
    db.commit()
    return {"status": "trashed", "trash_id": str(item.id), "deleted_at": datetime.utcnow().isoformat()}
