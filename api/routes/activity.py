"""
Who changed what (24 Nov 2026, owner): one feed of what people did.

  edited    a startup field, with old and new value (field_changes.changed_by)
  deleted   anything, with the reason given (trash_items)
  restored  from the trash
  removed for good

HubDrive's own nightly changes are left out unless automatic=true; they stay
in each startup's History. Every write request, technical, is in
GET /activity/requests (audit_events).

"New" is what OTHER people did since you last opened the page
(POST /activity/seen); the sidebar badge counts it.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from api import identity
from database.connection import get_db

router = APIRouter()

SOURCE_LABEL = {"manual": "edited by hand", "review": "approved in the Review Inbox", "merge": "merge",
                "undo": "undo", "web_verify": "web check", "restore": "restored from the trash"}


def _seen_at(db, user) -> Optional[datetime]:
    from database.models import ActivitySeen
    row = db.get(ActivitySeen, user)
    return row.seen_at if row else None


def _events(db, *, limit: int, automatic: bool, who: Optional[str], since: Optional[datetime] = None) -> list:
    from database.models import FieldChange, Startup, TrashItem

    fc = db.query(FieldChange)
    if not automatic:
        fc = fc.filter(FieldChange.changed_by.isnot(None))
    if who:
        fc = fc.filter(FieldChange.changed_by == who)
    if since:
        fc = fc.filter(FieldChange.changed_at > since)
    changes = fc.order_by(FieldChange.changed_at.desc()).limit(limit).all()

    names = {}
    ids = {c.startup_id for c in changes}
    if ids:
        names = {r.id: r.name for r in db.query(Startup.id, Startup.name).filter(Startup.id.in_(ids))}
        missing = [str(i) for i in ids if i not in names]
        if missing:
            for t in db.query(TrashItem).filter(TrashItem.kind == "startup", TrashItem.item_id.in_(missing)):
                names.setdefault(t.item_id, t.name)

    out = [{
        "at": c.changed_at.isoformat() if c.changed_at else None,
        "who": c.changed_by or "HubDrive (automatic)", "action": "edited",
        "kind": "startup", "target": names.get(c.startup_id) or names.get(str(c.startup_id)) or "(deleted startup)",
        "target_id": str(c.startup_id), "field": c.field, "old": c.old_value or None, "new": c.new_value or None,
        "how": SOURCE_LABEL.get(c.source, c.source),
    } for c in changes]

    tq = db.query(TrashItem)
    if since:
        tq = tq.filter((TrashItem.deleted_at > since) | (TrashItem.restored_at > since) | (TrashItem.purged_at > since))
    for t in tq.order_by(TrashItem.deleted_at.desc()).limit(limit).all():
        base = {"kind": t.kind, "target": t.name, "target_id": t.item_id, "trash_id": str(t.id),
                "status": t.status}
        out.append({**base, "at": t.deleted_at.isoformat(), "who": t.deleted_by, "action": "deleted",
                    "reason": t.reason})
        if t.restored_at:
            out.append({**base, "at": t.restored_at.isoformat(), "who": t.restored_by, "action": "restored"})
        if t.purged_at:
            out.append({**base, "at": t.purged_at.isoformat(), "who": t.purged_by, "action": "removed for good"})
    if who:
        out = [e for e in out if e["who"] == who]
    if not automatic:
        out = [e for e in out if not (e["who"] or "").startswith("HubDrive (automatic)")]
    out.sort(key=lambda e: e["at"] or "", reverse=True)
    return out[:limit]


@router.get("")
def activity(request: Request, limit: int = 200, automatic: bool = False, who: Optional[str] = None,
             db: Session = Depends(get_db)):
    me = identity.current_user(request).name
    seen = _seen_at(db, me)
    events = _events(db, limit=max(1, min(limit, 1000)), automatic=automatic, who=who)
    for e in events:
        e["new"] = bool(seen is None or (e["at"] and e["at"] > seen.isoformat())) and e["who"] != me \
            and not (e["who"] or "").startswith("HubDrive (automatic)")
    people = sorted({e["who"] for e in events if e["who"]})
    return {"events": events, "seen_at": seen.isoformat() if seen else None, "me": me, "people": people}


@router.get("/unseen")
def unseen(request: Request, db: Session = Depends(get_db)):
    """For the sidebar badge: what other people did since you last looked, and
    how many things are in the trash."""
    from database.models import TrashItem

    me = identity.current_user(request).name
    seen = _seen_at(db, me)
    events = _events(db, limit=500, automatic=False, who=None, since=seen)
    return {"new": sum(1 for e in events if e["who"] != me),
            "trash": db.query(TrashItem).filter(TrashItem.status == "trashed").count()}


@router.post("/seen")
def mark_seen(request: Request, db: Session = Depends(get_db)):
    from database.models import ActivitySeen

    me = identity.current_user(request).name
    row = db.get(ActivitySeen, me) or ActivitySeen(user_name=me)
    row.seen_at = datetime.utcnow()
    db.merge(row)
    db.commit()
    return {"seen_at": row.seen_at.isoformat()}


@router.get("/requests")
def requests_log(limit: int = 300, who: Optional[str] = None, db: Session = Depends(get_db)):
    """Every change request with who sent it (audit_events) — paths only."""
    from database.models import AuditEvent

    q = db.query(AuditEvent)
    if who:
        q = q.filter(AuditEvent.user_name == who)
    rows = q.order_by(AuditEvent.at.desc()).limit(max(1, min(limit, 2000))).all()
    return {"requests": [{"at": r.at.isoformat() if r.at else None, "who": r.user_name, "via": r.via,
                          "method": r.method, "path": r.path, "status": r.status} for r in rows]}
