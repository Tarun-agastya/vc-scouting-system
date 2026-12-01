"""
Ask HubDrive U3: work a use case like a CRM.

  STAGES                  found → shortlisted → contacted → replied → meeting
                          → presented (to the partner) → won / declined
  update(...)             stage, note, Top 3 pin, next step and its date on
                          one candidate. Every change is a candidate_events row
                          with who and when — the timeline.
  tag_for(uc)             "UC: <title>". A startup carries its use case's tag
                          while it is past "found" (shortlisted or further,
                          declined included: it was worked for this use case),
                          replacing hand-made tags like "Top-Match CO2-Bau".
  standing_search(db)     nightly, no model: the day's new startups ranked
                          against every open use case's needs. One that would
                          have made the need's list is added as "found",
                          marked new, not yet judged.
  for_startup(db, id)     every use case a startup is in — the drawer's
                          "Use cases" section.
  export_csv(db, uc)      the list as CSV.
"""
import csv
import io
import logging
from datetime import datetime, timedelta
from typing import Optional

from processing import actor

logger = logging.getLogger(__name__)

STAGES = ("found", "shortlisted", "contacted", "replied", "meeting", "presented", "won", "declined")
STAGE_LABEL = {"found": "Found", "shortlisted": "Shortlisted", "contacted": "Contacted", "replied": "Replied",
               "meeting": "Meeting", "presented": "Presented to partner", "won": "Won", "declined": "Declined"}
MAX_PINS = 3
_TAG_PREFIX = "UC: "


def tag_for(uc) -> str:
    return (_TAG_PREFIX + " ".join((uc.title or "Use case").split()))[:120]


def _set_tag(db, startup_id, tag: str, on: bool, old_tag: Optional[str] = None) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    from database.models import Startup

    if not startup_id:
        return
    s = db.get(Startup, startup_id)
    if s is None:
        return
    tags = [t for t in (s.tags or []) if t not in (tag, old_tag)]
    if on:
        tags.append(tag)
    if tags != list(s.tags or []):
        s.tags = tags
        flag_modified(s, "tags")


def sync_tag(db, uc, cand, old_tag: Optional[str] = None) -> None:
    """Tag on while the candidate is past "found", off otherwise. Another
    candidate row of the same startup in the same use case (a second need)
    keeps the tag on."""
    from database.models import UseCaseCandidate

    if not cand.startup_id:
        return
    worked = db.query(UseCaseCandidate).filter(
        UseCaseCandidate.use_case_id == uc.id, UseCaseCandidate.startup_id == cand.startup_id,
        UseCaseCandidate.id != cand.id, UseCaseCandidate.stage != "found").count() > 0 or (cand.stage or "found") != "found"
    _set_tag(db, cand.startup_id, tag_for(uc), worked, old_tag)


def rename_tags(db, uc, old_title: str) -> None:
    """The use case was renamed: move its tag on every worked startup."""
    from database.models import UseCaseCandidate

    class _Old:
        title = old_title
    old = tag_for(_Old)
    if old == tag_for(uc):
        return
    for c in db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id,
                                               UseCaseCandidate.stage != "found").all():
        _set_tag(db, c.startup_id, tag_for(uc), True, old)


def _event(db, uc, cand, kind: str, detail: dict) -> None:
    from database.models import CandidateEvent
    db.add(CandidateEvent(use_case_id=uc.id, candidate_id=cand.id if cand else None, kind=kind,
                          detail=detail, by=actor.who_or_automatic()))


def _date(v) -> Optional[datetime]:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v)[:10])


def update(db, uc, cand, changes: dict) -> list:
    """Apply the changes the person made; returns what changed. Raises
    ValueError with a message for the page."""
    from database.models import UseCaseCandidate

    done = []
    if "stage" in changes and changes["stage"] != (cand.stage or "found"):
        stage = changes["stage"]
        if stage not in STAGES:
            raise ValueError(f"Unknown stage “{stage}”")
        old = cand.stage or "found"
        cand.stage = stage
        _event(db, uc, cand, "stage", {"name": cand.name, "from": old, "to": stage})
        sync_tag(db, uc, cand)
        done.append("stage")
    if "pinned" in changes and bool(changes["pinned"]) != bool(cand.pinned):
        if changes["pinned"]:
            pins = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id,
                                                     UseCaseCandidate.pinned.is_(True)).count()
            if pins >= MAX_PINS:
                raise ValueError(f"Top {MAX_PINS} is full — unpin one first")
        cand.pinned = bool(changes["pinned"])
        _event(db, uc, cand, "pinned" if cand.pinned else "unpinned", {"name": cand.name})
        done.append("pinned")
    if "note" in changes:
        note = (changes["note"] or "").strip()[:4000] or None
        if note != cand.note:
            cand.note = note
            _event(db, uc, cand, "note", {"name": cand.name, "note": note})
            done.append("note")
    if "next_step" in changes or "next_step_at" in changes:
        step = (changes.get("next_step", cand.next_step) or "").strip()[:300] or None
        try:
            at = _date(changes.get("next_step_at", cand.next_step_at))
        except ValueError:
            raise ValueError("The next-step date isn't a date")
        if (step, at) != (cand.next_step, cand.next_step_at):
            cand.next_step, cand.next_step_at = step, at
            _event(db, uc, cand, "next_step", {"name": cand.name, "step": step,
                                              "at": at.date().isoformat() if at else None})
            done.append("next_step")
    if done:
        cand.changed_by = actor.who_or_automatic()
    return done


# ── Nightly standing search ─────────────────────────────────────────────────

def _new_pool(db, crit: dict, since: datetime) -> list:
    from database.models import Startup
    from processing.use_case import _passes
    from vector_db.qdrant_store import qdrant_store

    cols = (Startup.id, Startup.name, Startup.short_description, Startup.description, Startup.industry,
            Startup.tech_cluster, Startup.country, Startup.city, Startup.founded_year, Startup.funding_stage,
            Startup.website, Startup.tags)
    pool = []
    for r in db.query(*cols).filter(Startup.created_at >= since).all():
        row = dict(zip(("id", "name", "short_description", "description", "industry", "tech_cluster",
                        "country", "city", "founded_year", "funding_stage", "website", "tags"), r))
        row["id"] = str(row["id"])
        if _passes(row, crit) is None:
            pool.append(row)
    vectors = qdrant_store.get_vectors([p["id"] for p in pool]) if pool else {}
    for p in pool:
        p["vector"] = vectors.get(p["id"])
    return pool


def standing_search(db, hours: int = 26, use_case_ids: Optional[list] = None) -> dict:
    """Add the day's new startups to every open use case whose need they would
    have made the list for (score at least the weakest one on that list).
    use_case_ids limits it (the tests use their own use case only)."""
    from database.models import UseCase, UseCaseCandidate
    from processing.thesis_matcher import rank_against
    from processing.use_case import _area_thesis, validate

    since = datetime.utcnow() - timedelta(hours=hours)
    out = {"use_cases": 0, "added": 0}
    q = db.query(UseCase).filter(UseCase.status == "done")
    if use_case_ids is not None:
        q = q.filter(UseCase.id.in_(use_case_ids))
    for uc in q.all():
        bd = validate(uc.breakdown or {})
        if not bd["areas"]:
            continue
        pool = _new_pool(db, bd["criteria"], since)
        if not pool:
            continue
        out["use_cases"] += 1
        rows = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
        have = {(str(c.startup_id), c.area_title) for c in rows}
        added = 0
        for ai, area in enumerate(bd["areas"]):
            scores = [c.score for c in rows if c.area_title == area["title"]
                      and (c.origin or "search") == "search" and c.score]
            if not scores:
                continue
            bar = min(scores)
            for r in rank_against(_area_thesis(area), [dict(p) for p in pool]):
                if r["relevance_score"] < bar or (r["id"], area["title"]) in have:
                    continue
                db.add(UseCaseCandidate(
                    use_case_id=uc.id, area=ai, area_title=area["title"], startup_id=r["id"], name=r["name"],
                    origin="nightly", fit="unjudged", score=r["relevance_score"],
                    signals=r.get("matched_signals") or [], stage="found", found_at=datetime.utcnow(),
                    reason="New in HubDrive and close to this need — not judged yet. “Search again” judges it.",
                    quote="", grounded=False, usp_line="", changed_by=actor.who_or_automatic()))
                have.add((r["id"], area["title"]))
                added += 1
        if added:
            from database.models import CandidateEvent
            db.add(CandidateEvent(use_case_id=uc.id, kind="nightly_found", detail={"added": added}, by=actor.who_or_automatic()))
            out["added"] += added
    db.commit()
    return out


# ── Read-outs ───────────────────────────────────────────────────────────────

def for_startup(db, startup_id) -> list:
    from database.models import CandidateEvent, UseCase, UseCaseCandidate

    rows = (db.query(UseCaseCandidate, UseCase).join(UseCase, UseCase.id == UseCaseCandidate.use_case_id)
            .filter(UseCaseCandidate.startup_id == startup_id).all())
    out = []
    for c, uc in rows:
        contacted = (db.query(CandidateEvent.at).filter(CandidateEvent.candidate_id == c.id,
                                                        CandidateEvent.kind == "stage")
                     .order_by(CandidateEvent.at.desc()).all())
        last = next((at for (at,) in contacted), None)
        out.append({"use_case_id": str(uc.id), "title": uc.title, "partner": uc.partner,
                    "status": uc.status, "need": c.area_title, "fit": c.fit, "stage": c.stage or "found",
                    "pinned": bool(c.pinned), "last_change": last.isoformat() if last else None})
    out.sort(key=lambda r: STAGES.index(r["stage"]) if r["stage"] in STAGES else 0, reverse=True)
    return out


def export_csv(db, uc) -> str:
    from database.models import Startup, UseCaseCandidate

    rows = (db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id)
            .order_by(UseCaseCandidate.area, UseCaseCandidate.name).all())
    info = {}
    ids = [c.startup_id for c in rows if c.startup_id]
    if ids:
        for s in db.query(Startup).filter(Startup.id.in_(ids)).all():
            info[str(s.id)] = s
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Need", "Startup", "Website", "City", "Country", "Fit", "What makes it special", "Why",
                "Stage", "Top 3", "Next step", "Next step date", "Contact email", "Contact source", "Note"])
    for c in rows:
        s = info.get(str(c.startup_id))
        w.writerow([c.area_title, c.name, (s.website if s else c.web_url) or "", (s.city if s else "") or "",
                    (s.country if s else "") or "", c.fit, c.usp_line or "", c.quote or c.reason or "",
                    STAGE_LABEL.get(c.stage or "found", c.stage), "yes" if c.pinned else "",
                    c.next_step or "", c.next_step_at.date().isoformat() if c.next_step_at else "",
                    (s.contact_email if s else "") or "", (s.contact_source_url if s else "") or "", c.note or ""])
    return buf.getvalue()
