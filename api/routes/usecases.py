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

U2 — look further on the web (never automatic, never the pasted text):
  POST   /usecases/{id}/web/{n}/plan      write and check the queries for need n (a job)
  PUT    /usecases/{id}/web/{n}/queries   {queries} — edited queries, checked again
  POST   /usecases/{id}/web/{n}/search    {paid} — send the allowed queries (a job)
  POST   /usecases/{id}/candidates/{c}/add  a web find → HubDrive (normal checks)

U3 — the board:
  PATCH  /usecases/{id}/candidates/{c}    {stage?, pinned?, note?, next_step?, next_step_at?}
  GET    /usecases/{id}/events            the timeline
  GET    /usecases/{id}/export.csv        the list as CSV
  GET    /usecases/startups/{sid}         the use cases, contact and news of one startup

U4 — contacts and drafts (HubDrive never sends):
  POST   /usecases/{id}/contacts          {candidate_ids?} — find published role addresses (a job)
  GET    /usecases/{id}/candidates/{c}/draft?lang=de&name_partner=false
  PUT    /usecases/{id}/outreach          {templates: {de|en: {subject, body}}}
  PUT    /usecases/startups/{sid}/contact {email} — typed by a person
  DELETE /usecases/startups/{sid}/contact remove it; the finder never fills it again
"""
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.identity import require_reason
from database.connection import get_db
from database.models import CandidateEvent, Startup, StartupNews, UseCase, UseCaseCandidate
from processing import actor, jobs, use_case, use_case_board

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_TEXT = 20000


class NewUseCase(BaseModel):
    text: str
    title: Optional[str] = None
    partner: Optional[str] = None
    no_partner: bool = False         # G3: "this request names no partner or other company"


class EditUseCase(BaseModel):
    title: Optional[str] = None
    partner: Optional[str] = None
    partner_sector: Optional[str] = None
    breakdown: Optional[dict] = None
    status: Optional[str] = None        # "closed" | "open"


class Queries(BaseModel):
    queries: list


class WebSearch(BaseModel):
    paid: bool = False


class CandidateEdit(BaseModel):
    stage: Optional[str] = None
    pinned: Optional[bool] = None
    note: Optional[str] = None
    next_step: Optional[str] = None
    next_step_at: Optional[str] = None


class Contacts(BaseModel):
    candidate_ids: Optional[list] = None


class Outreach(BaseModel):
    templates: dict


class ContactEmail(BaseModel):
    email: str


def _get(db, uc_id: str) -> UseCase:
    try:
        uc = db.get(UseCase, uc_id)
    except Exception:
        uc = None
    if uc is None:
        raise HTTPException(status_code=404, detail="This request no longer exists")
    return uc


def _job_view(job_id) -> Optional[dict]:
    job = jobs.get(job_id) if job_id else None
    if not job:
        return None
    return {k: job[k] for k in ("id", "kind", "status", "progress", "error", "started_at", "finished_at")}


def _job(uc) -> Optional[dict]:
    return _job_view(uc.job_id)


def _running(job_id) -> bool:
    job = _job_view(job_id)
    return bool(job and job["status"] in jobs.UNFINISHED)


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


def _stages(db, ids) -> dict:
    out = {}
    if not ids:
        return out
    soon = datetime.utcnow() + timedelta(days=1)
    for uc_id, stage, pinned, at in db.query(UseCaseCandidate.use_case_id, UseCaseCandidate.stage,
                                             UseCaseCandidate.pinned, UseCaseCandidate.next_step_at).filter(
            UseCaseCandidate.use_case_id.in_(ids)).all():
        c = out.setdefault(str(uc_id), {"stages": {}, "pinned": 0, "due": 0})
        c["stages"][stage or "found"] = c["stages"].get(stage or "found", 0) + 1
        c["pinned"] += 1 if pinned else 0
        c["due"] += 1 if at and at <= soon else 0
    return out


def _summary(uc, counts: dict, board: Optional[dict] = None) -> dict:
    bd = uc.breakdown or {}
    board = board or {"stages": {}, "pinned": 0, "due": 0}
    return {
        "id": str(uc.id), "title": uc.title, "partner": uc.partner, "status": uc.status,
        "partner_sector": uc.partner_sector, "closed": uc.status == "closed",
        "stages": board["stages"], "pinned": board["pinned"], "due": board["due"],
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
    partner = (body.partner or "").strip()[:200] or None
    if not partner and not body.no_partner:
        raise HTTPException(status_code=422, detail="Enter the partner's name, or tick that the request names none — "
                                                    "it is removed before any AI reads the request")
    uc = UseCase(title=(body.title or "").strip()[:300] or None, partner=partner, no_partner=bool(body.no_partner and not partner),
                 raw_text=text, status="new", created_by=actor.who_or_automatic())
    db.add(uc)
    db.flush()
    db.add(CandidateEvent(use_case_id=uc.id, kind="created", detail={}, by=actor.who_or_automatic()))
    _queue(db, uc, "use_case_breakdown")
    return detail(str(uc.id), db)


@router.get("")
def list_use_cases(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.query(UseCase).order_by(UseCase.created_at.desc(), UseCase.id).limit(min(limit, 200)).all()
    counts, board = _counts(db, [r.id for r in rows]), _stages(db, [r.id for r in rows])
    return {"use_cases": [_summary(r, counts.get(str(r.id), {}), board.get(str(r.id))) for r in rows],
            "stages": [{"key": k, "label": use_case_board.STAGE_LABEL[k]} for k in use_case_board.STAGES]}


def _web_view(uc) -> dict:
    out = {}
    for k, entry in (uc.web or {}).items():
        out[k] = {**{x: entry.get(x) for x in ("queries", "status", "error", "planned_at", "planned_by",
                                               "searched_at", "searched_by", "paid", "pages", "found",
                                               "left_out", "area_title")},
                  "job": _job_view(entry.get("job_id"))}
    return out


def _one_pagers() -> dict:
    """The one-pager drafts on disk, findable by record id, name and domain,
    plus the startups whose one-pager is being made right now."""
    from api.routes import onepager
    from processing import jobs
    from processing.startup_search import fold

    by = {"id": {}, "name": {}, "domain": {}, "making": set()}
    try:
        drafts = onepager._list_drafts()
    except Exception as exc:                       # never break the results page
        logger.warning(f"[UseCase] one-pager list unavailable: {exc}")
        drafts = []
    for d in drafts:
        lead = d["versions"].get(onepager._FINAL_LANG) or next(iter(d["versions"].values()))
        rid = (lead.get("source_record") or {}).get("id")
        if rid:
            by["id"][str(rid)] = d["slug"]
        if d.get("name"):
            by["name"].setdefault(fold(d["name"]), d["slug"])
        dom = _domain(lead.get("website"))
        if dom:
            by["domain"].setdefault(dom, d["slug"])
    job = jobs.latest(onepager._BATCH_JOB)
    if job and job["status"] in jobs.UNFINISHED:
        batch = job["progress"] or job["params"].get("batch") or {}
        by["making"] = {i["id"] for i in batch.get("items", [])
                        if i.get("status") in ("queued", "waiting", "running")}
    return by


def _domain(url) -> str:
    u = re.sub(r"^https?://", "", (url or "").strip().lower())
    return re.sub(r"^www\.", "", u.split("/")[0])


def _one_pager_for(pages: dict, sid: str, name, website) -> dict:
    from processing.startup_search import fold

    if sid in pages["making"]:
        return {"status": "making", "slug": None}
    slug = (pages["id"].get(sid) or pages["domain"].get(_domain(website))
            or pages["name"].get(fold(name or "")))
    return {"status": "ready", "slug": slug} if slug else {"status": "none", "slug": None}


@router.get("/{uc_id}")
def detail(uc_id: str, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    bd = uc.breakdown or {}
    cands = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
    info, news = {}, {}
    ids = [c.startup_id for c in cands if c.startup_id]
    if ids:
        pages = _one_pagers()
        for s in db.query(Startup.id, Startup.name, Startup.city, Startup.country, Startup.website,
                          Startup.short_description, Startup.founded_year, Startup.contact_email,
                          Startup.contact_source_url, Startup.contact_status, Startup.website_status,
                          Startup.website_fail_streak, Startup.industry, Startup.employee_count,
                          Startup.funding_stage, Startup.total_funding_usd,
                          Startup.business_model).filter(Startup.id.in_(ids)).all():
            info[str(s.id)] = {"city": s.city, "country": s.country, "website": s.website,
                               "short_description": s.short_description, "founded_year": s.founded_year,
                               # Enough to judge a startup without leaving the page.
                               "industry": s.industry, "employee_count": s.employee_count,
                               "funding_stage": s.funding_stage, "total_funding_usd": s.total_funding_usd,
                               "business_model": s.business_model,
                               "one_pager": _one_pager_for(pages, str(s.id), s.name, s.website),
                               "contact_email": s.contact_email, "contact_source_url": s.contact_source_url,
                               "contact_status": s.contact_status, "website_status": s.website_status,
                               "website_failed_once": bool(s.website_fail_streak) and s.website_status != "dead"}
        for n in (db.query(StartupNews).filter(StartupNews.startup_id.in_(ids))
                  .order_by(StartupNews.found_at.desc()).all()):
            lst = news.setdefault(str(n.startup_id), [])
            if len(lst) < 3:
                lst.append({"title": n.title, "url": n.url, "kind": n.kind,
                            "found_at": n.found_at.isoformat() if n.found_at else None})
    week = datetime.utcnow() - timedelta(days=7)
    areas = [{"title": a["title"], "candidates": []} for a in bd.get("areas") or []]
    for c in sorted(cands, key=lambda c: use_case.sort_key({"fit": c.fit, "score": c.score})):
        web = c.web_data or {}
        row = {"id": str(c.id), "startup_id": str(c.startup_id) if c.startup_id else None, "name": c.name,
               "fit": c.fit, "reason": c.reason, "quote": c.quote, "grounded": c.grounded,
               "usp_line": c.usp_line, "score": c.score, "signals": c.signals or [], "stage": c.stage or "found",
               "origin": c.origin or "search", "source_url": c.source_url, "pinned": bool(c.pinned),
               "note": c.note, "next_step": c.next_step,
               "next_step_at": c.next_step_at.date().isoformat() if c.next_step_at else None,
               "is_new": (c.origin == "nightly" and c.found_at is not None and c.found_at >= week),
               "in_hubdrive": str(c.startup_id) in info, "news": news.get(str(c.startup_id), []),
               # A web find not in HubDrive yet shows what was read on the page.
               "city": web.get("city"), "country": web.get("country"), "website": web.get("website") or c.web_url,
               "short_description": web.get("short_description"), "founded_year": web.get("founded_year"),
               **info.get(str(c.startup_id), {})}
        if 0 <= (c.area or 0) < len(areas):
            areas[c.area]["candidates"].append(row)
    last = (db.query(CandidateEvent).filter(CandidateEvent.use_case_id == uc.id, CandidateEvent.kind == "searched")
            .order_by(CandidateEvent.at.desc()).first())
    out = uc.outreach or {}
    return {
        **_summary(uc, _counts(db, [uc.id]).get(str(uc.id), {}), _stages(db, [uc.id]).get(str(uc.id))),
        "text": uc.raw_text,
        "text_forgotten": uc.raw_text_deleted_at.isoformat() if uc.raw_text_deleted_at else None,
        "breakdown": {"areas": bd.get("areas") or [], "criteria": bd.get("criteria") or {},
                      # The names themselves stay out of the page; they are
                      # only used to keep them out of web searches (U2).
                      "private_terms": len(bd.get("private_terms") or [])},
        "results": areas, "error": uc.error, "job": _job(uc),
        "last_search": (last.detail or {}) if last else None,
        "web": _web_view(uc),
        "contact_job": _job_view(out.get("contact_job_id")),
        "stage_list": [{"key": k, "label": use_case_board.STAGE_LABEL[k]} for k in use_case_board.STAGES],
    }


@router.patch("/{uc_id}")
def edit(uc_id: str, body: EditUseCase, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    if body.title is not None:
        old_title = uc.title
        uc.title = body.title.strip()[:300] or use_case.default_title(uc.breakdown or {})
        if old_title and old_title != uc.title:
            use_case_board.rename_tags(db, uc, old_title)
    if body.partner is not None:
        uc.partner = body.partner.strip()[:200] or None
    if body.partner_sector is not None:
        uc.partner_sector = body.partner_sector.strip()[:200] or None
    if body.status is not None:
        if body.status not in ("closed", "open"):
            raise HTTPException(status_code=422, detail="status is “closed” or “open”")
        if body.status == "closed" and _busy(uc):
            raise HTTPException(status_code=409, detail="Wait until the current search has finished")
        has_results = uc.searched_at or db.query(UseCaseCandidate.id).filter(
            UseCaseCandidate.use_case_id == uc.id).first() is not None
        new = "closed" if body.status == "closed" else ("done" if has_results else "understood")
        if new != uc.status:
            uc.status = new
            db.add(CandidateEvent(use_case_id=uc.id, kind=body.status, detail={}, by=actor.who_or_automatic()))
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
    for c in cands:
        if c.startup_id and (c.stage or "found") != "found":
            use_case_board._set_tag(db, c.startup_id, use_case_board.tag_for(uc), False)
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


# ── U2: look further on the web ─────────────────────────────────────────────

def _area(uc, n: int) -> dict:
    areas = (uc.breakdown or {}).get("areas") or []
    if not 0 <= n < len(areas):
        raise HTTPException(status_code=404, detail="That need no longer exists")
    return areas[n]


def _web_busy(uc, n: int) -> bool:
    return _running(((uc.web or {}).get(str(n)) or {}).get("job_id"))


def _queue_web(db, uc, n: int, kind: str, **params) -> None:
    from sqlalchemy.orm.attributes import flag_modified

    job_id = jobs.enqueue(kind, {"use_case_id": str(uc.id), "area": n, "by": actor.who(), **params},
                          requested_by=actor.who() or "dashboard")
    web = dict(uc.web or {})
    web[str(n)] = {**(web.get(str(n)) or {}), "job_id": job_id,
                   "status": "planning" if kind == "use_case_web_plan" else "searching", "error": None}
    uc.web = web
    flag_modified(uc, "web")
    db.commit()


@router.post("/{uc_id}/web/{n}/plan")
def web_plan(uc_id: str, n: int, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    _area(uc, n)
    if _web_busy(uc, n):
        raise HTTPException(status_code=409, detail="HubDrive is already working on the web search for this need")
    _queue_web(db, uc, n, "use_case_web_plan")
    return detail(uc_id, db)


@router.put("/{uc_id}/web/{n}/queries")
def web_queries(uc_id: str, n: int, body: Queries, db: Session = Depends(get_db)):
    from sqlalchemy.orm.attributes import flag_modified
    from processing.use_case_web import set_queries

    uc = _get(db, uc_id)
    area = _area(uc, n)
    if _web_busy(uc, n):
        raise HTTPException(status_code=409, detail="Wait until the web search for this need has finished")
    queries = [str(q) for q in (body.queries or []) if str(q or "").strip()][:8]
    if not queries:
        raise HTTPException(status_code=422, detail="Keep at least one query")
    set_queries(uc, n, queries, area_title=area["title"], status="planned", edited_by=actor.who_or_automatic())
    flag_modified(uc, "web")
    db.commit()
    return detail(uc_id, db)


@router.post("/{uc_id}/web/{n}/search")
def web_search(uc_id: str, n: int, body: WebSearch, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    _area(uc, n)
    entry = (uc.web or {}).get(str(n)) or {}
    if not any(q.get("ok") for q in entry.get("queries") or []):
        raise HTTPException(status_code=409, detail="No query may be sent — write or edit the queries first")
    if _web_busy(uc, n):
        raise HTTPException(status_code=409, detail="HubDrive is already searching the web for this need")
    _queue_web(db, uc, n, "use_case_web", paid=bool(body.paid))
    return detail(uc_id, db)


def _cand(db, uc, cand_id: str) -> UseCaseCandidate:
    try:
        c = db.get(UseCaseCandidate, cand_id)
    except Exception:
        c = None
    if c is None or c.use_case_id != uc.id:
        raise HTTPException(status_code=404, detail="That startup is no longer on this list")
    return c


@router.post("/{uc_id}/candidates/{cand_id}/add")
def add_web_find(uc_id: str, cand_id: str, db: Session = Depends(get_db)):
    from processing.use_case_web import add_to_hubdrive

    uc = _get(db, uc_id)
    c = _cand(db, uc, cand_id)
    if c.startup_id:
        raise HTTPException(status_code=409, detail="Already in HubDrive")
    from processing import scope
    if not scope.in_scope((c.web_data or {}).get("country"), (c.web_data or {}).get("city")):
        raise HTTPException(status_code=422,
                            detail="HubDrive only keeps startups from Germany, Austria and Switzerland")
    record_id, status = add_to_hubdrive(db, c)
    if record_id is None:
        raise HTTPException(status_code=422 if status == "rejected" else 503,
                            detail="HubDrive's “is it a startup?” check kept it out — see Review Inbox"
                            if status == "rejected" else "Could not add it right now — try again in a minute")
    c.startup_id = record_id
    c.changed_by = actor.who_or_automatic()
    db.add(CandidateEvent(use_case_id=uc.id, candidate_id=c.id, kind="added_to_hubdrive",
                          detail={"name": c.name, "status": status}, by=actor.who_or_automatic()))
    use_case_board.sync_tag(db, uc, c)
    db.commit()
    return detail(uc_id, db)


# ── U3: the board ───────────────────────────────────────────────────────────

@router.patch("/{uc_id}/candidates/{cand_id}")
def edit_candidate(uc_id: str, cand_id: str, body: CandidateEdit, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    c = _cand(db, uc, cand_id)
    try:
        use_case_board.update(db, uc, c, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    db.commit()
    return detail(uc_id, db)


@router.get("/{uc_id}/events")
def events(uc_id: str, limit: int = 200, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    rows = (db.query(CandidateEvent).filter(CandidateEvent.use_case_id == uc.id)
            .order_by(CandidateEvent.at.desc()).limit(min(limit, 500)).all())
    return {"events": [{"kind": e.kind, "detail": e.detail or {}, "by": e.by,
                        "candidate_id": str(e.candidate_id) if e.candidate_id else None,
                        "at": e.at.isoformat() if e.at else None} for e in rows]}


@router.get("/{uc_id}/export.csv")
def export_csv(uc_id: str, db: Session = Depends(get_db)):
    uc = _get(db, uc_id)
    name = re.sub(r"[^\w-]+", "_", (uc.title or "use_case"))[:60].strip("_") or "use_case"
    return Response(use_case_board.export_csv(db, uc), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@router.get("/startups/{sid}")
def for_startup(sid: str, db: Session = Depends(get_db)):
    try:
        s = db.get(Startup, sid)
    except Exception:
        s = None
    if s is None:
        raise HTTPException(status_code=404, detail="Startup not found")
    news = (db.query(StartupNews).filter(StartupNews.startup_id == s.id)
            .order_by(StartupNews.found_at.desc()).limit(10).all())
    return {
        "use_cases": use_case_board.for_startup(db, s.id),
        "contact": {"email": s.contact_email, "source_url": s.contact_source_url, "status": s.contact_status,
                    "checked_at": s.contact_checked_at.isoformat() if s.contact_checked_at else None},
        "website": {"status": s.website_status, "failed_once": bool(s.website_fail_streak) and s.website_status != "dead",
                    "checked_at": s.website_checked_at.isoformat() if s.website_checked_at else None},
        "news": [{"title": n.title, "url": n.url, "kind": n.kind, "snippet": n.snippet,
                  "found_at": n.found_at.isoformat() if n.found_at else None} for n in news],
    }


# ── U4: contacts and drafts ─────────────────────────────────────────────────

@router.post("/{uc_id}/contacts")
def find_contacts(uc_id: str, body: Contacts, db: Session = Depends(get_db)):
    from sqlalchemy.orm.attributes import flag_modified

    uc = _get(db, uc_id)
    out = dict(uc.outreach or {})
    if _running(out.get("contact_job_id")):
        raise HTTPException(status_code=409, detail="Already looking for contact emails")
    q = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id,
                                          UseCaseCandidate.startup_id.isnot(None))
    if body.candidate_ids:
        q = q.filter(UseCaseCandidate.id.in_(body.candidate_ids))
    else:
        q = q.filter((UseCaseCandidate.stage != "found") | (UseCaseCandidate.pinned.is_(True)))
    ids = list(dict.fromkeys(str(c.startup_id) for c in q.all()))
    if not ids:
        raise HTTPException(status_code=409, detail="Shortlist or pin a startup first — contacts are found for those")
    out["contact_job_id"] = jobs.enqueue("contact_find", {"startup_ids": ids[:60], "by": actor.who()},
                                         requested_by=actor.who() or "dashboard")
    uc.outreach = out
    flag_modified(uc, "outreach")
    db.add(CandidateEvent(use_case_id=uc.id, kind="contacts_requested", detail={"startups": len(ids[:60])},
                          by=actor.who_or_automatic()))
    db.commit()
    return detail(uc_id, db)


@router.get("/{uc_id}/candidates/{cand_id}/draft")
def outreach_draft(uc_id: str, cand_id: str, lang: str = "de", name_partner: bool = False,
                   db: Session = Depends(get_db)):
    from processing import outreach

    uc = _get(db, uc_id)
    c = _cand(db, uc, cand_id)
    s = db.get(Startup, c.startup_id) if c.startup_id else None
    return outreach.draft(uc, c, s, lang=lang, name_partner=name_partner)


@router.put("/{uc_id}/outreach")
def save_outreach(uc_id: str, body: Outreach, db: Session = Depends(get_db)):
    from sqlalchemy.orm.attributes import flag_modified
    from processing.outreach import LANGS

    uc = _get(db, uc_id)
    out = dict(uc.outreach or {})
    templates = dict(out.get("templates") or {})
    for lang, t in (body.templates or {}).items():
        if lang in LANGS and isinstance(t, dict):
            templates[lang] = {"subject": str(t.get("subject") or "")[:300], "body": str(t.get("body") or "")[:6000]}
    out["templates"] = templates
    uc.outreach = out
    flag_modified(uc, "outreach")
    db.commit()
    return {"templates": templates}


_ROLE_OK = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)*\.[a-z]{2,}$", re.I)


@router.put("/startups/{sid}/contact")
def set_contact(sid: str, body: ContactEmail, db: Session = Depends(get_db)):
    s = db.get(Startup, sid)
    if s is None:
        raise HTTPException(status_code=404, detail="Startup not found")
    email = body.email.strip().lower()
    if not _ROLE_OK.match(email):
        raise HTTPException(status_code=422, detail="That isn't an email address")
    s.contact_email, s.contact_source_url, s.contact_status = email, None, "manual"
    s.contact_checked_at = datetime.utcnow()
    db.commit()
    return for_startup(sid, db)


@router.delete("/startups/{sid}/contact", dependencies=[Depends(require_reason)])
def remove_contact(sid: str, db: Session = Depends(get_db)):
    s = db.get(Startup, sid)
    if s is None:
        raise HTTPException(status_code=404, detail="Startup not found")
    s.contact_email, s.contact_source_url, s.contact_status = None, None, "removed"
    s.contact_checked_at = datetime.utcnow()
    db.commit()
    return for_startup(sid, db)
