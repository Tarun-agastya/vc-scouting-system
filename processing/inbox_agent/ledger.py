"""
What the Review Inbox agent did, and taking it back (plans/AGENTIC_INBOX_PLAN.md
A5, 16 Dec 2026).

  record()        one AgentAction per carried-out decision, with what Undo needs
  undo()          a person takes one back, through the existing reversible
                  paths: merge Undo, Kept-out restore, the old field value
                  (only if nobody changed it since), reopening the question
  stopped_kinds() the self-stop: when people undid more than
                  agent_undo_stop_rate of the last agent_undo_window actions of
                  one kind (merge, rename, set, move out), the agent stops
                  doing that kind and leaves it for a person
  resume()        the owner turns a stopped kind back on; only actions after
                  that count from then on

A question the agent's action was undone on is never acted on by the agent
again (evidence["agent"]["undone"]).
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

STOPPABLE = ("merge", "rename", "set", "move_out")
LABELS = {"merge": "merged", "rename": "renamed", "set": "set a value", "move_out": "moved to Kept out",
          "keep": "kept the stored value", "different": "different companies", "confirm": "confirmed a startup"}
KIND_OF = {"merge": "merge", "rename": "rename", "set": "set", "not_a_startup": "move_out",
           "person_no_company": "move_out", "keep_stored": "keep", "different": "different", "confirm": "confirm"}


def plain(v):
    """A value as JSON can hold it (lists, numbers, text, None)."""
    return json.loads(json.dumps(v, default=str))


def new_trail() -> dict:
    return {"fields": [], "reviews": [], "snapshot_id": None, "candidate_id": None, "summary": None,
            "kind": None}


def record(db, review_id, startup_id, startup_name, action: str, d: dict, trail: dict, usd: float):
    from database.models import AgentAction
    kind = trail.get("kind") or KIND_OF.get(action, action)
    a = AgentAction(kind=kind, review_id=review_id, startup_id=startup_id, startup_name=(startup_name or "")[:300],
                    summary=(trail.get("summary") or LABELS.get(kind, kind))[:1000],
                    proof_url=(d.get("proof_url") or None), proof_quote=(d.get("proof_quote") or "")[:500] or None,
                    reason=(d.get("reason") or "")[:1000] or None, usd=round(usd or 0, 4),
                    undo=plain({k: trail[k] for k in ("fields", "reviews", "snapshot_id", "candidate_id")
                                if trail.get(k)}))
    db.add(a)
    db.commit()
    return a


# ── Undo ─────────────────────────────────────────────────────────────────────

class UndoConflict(Exception):
    pass


def _same(a, b) -> bool:
    return plain(a) == plain(b) or (str(a or "").strip() == str(b or "").strip())


def undo(db, action_id: str, *, by: str) -> dict:
    """Take one agent action back. Raises LookupError (not found / already
    undone) or UndoConflict (someone changed it since)."""
    from database.models import AgentAction
    a = db.query(AgentAction).filter(AgentAction.id == action_id).first()
    if a is None or a.kind == "resume":
        raise LookupError("no such agent action")
    if a.undone_at is not None:
        raise LookupError("already undone")
    u = a.undo or {}
    done = []
    if u.get("snapshot_id"):
        from processing.field_merge import undo_merge
        res = undo_merge(db, u["snapshot_id"])
        if res.get("status") == "conflict":
            raise UndoConflict(res.get("detail") or "the merge can no longer be undone")
        if res.get("status") == "undone":
            done.append(f"brought back {res.get('restored')}")
    if u.get("candidate_id"):
        from processing.legitimacy import restore
        res = restore(db, u["candidate_id"])
        done.append(f"brought back {res.get('name')} from Kept out")
    if u.get("fields"):
        done += _revert_fields(db, u["fields"], a)
    for rid, field, change in u.get("reviews") or []:
        _reopen(db, rid, field, change, a)
    if u.get("reviews"):
        done.append("question back in the inbox")
    a.undone_at, a.undone_by = datetime.utcnow(), (by or "someone")[:254]
    db.commit()
    return {"status": "undone", "kind": a.kind, "done": done}


def _revert_fields(db, fields: list, a) -> list:
    from sqlalchemy.orm.attributes import flag_modified
    from database.models import Startup
    from processing.change_log import changes_from
    from processing.storage import refresh_identity_fingerprint
    rows = {}
    for sid, field, old, new in fields:              # check all first: all or nothing
        row = rows.get(sid) or db.query(Startup).filter(Startup.id == sid).first()
        if row is None:
            raise UndoConflict("the record is gone (merged or moved out since)")
        rows[sid] = row
        if not _same(getattr(row, field, None), new):
            raise UndoConflict(f"{field} was changed again since — undo it by hand from History")
    out = []
    with changes_from("undo", detail=f"undo of inbox agent action {a.id}"):
        for sid, field, old, new in reversed(fields):
            row = rows[sid]
            setattr(row, field, old)
            if field == "tags":
                flag_modified(row, "tags")
            row.updated_at = datetime.utcnow()
            if field in ("name", "website"):
                refresh_identity_fingerprint(row, flag_modified)
            out.append(f"{field} back to {old if old not in (None, '', []) else 'empty'}")
        db.flush()
    db.commit()
    for row in rows.values():
        try:
            from api.routes.reviews import _reindex
            _reindex(db, row)
        except Exception as exc:
            logger.warning(f"[InboxAgent] reindex after undo failed: {type(exc).__name__}")
    return out


def _reopen(db, review_id, field, change, a) -> None:
    """The question goes back to the inbox, marked so the agent never acts on
    it again; a machine suppression made by this action is lifted."""
    from sqlalchemy.orm.attributes import flag_modified
    from database.models import DuplicateReview, SuppressedMatch
    r = db.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
    if r is None:
        return
    if field and change is not None:
        prop = dict(r.proposed_changes or {})
        prop.setdefault(field, change)
        r.proposed_changes = prop
        flag_modified(r, "proposed_changes")
    since = a.at - timedelta(minutes=5)
    q = db.query(SuppressedMatch).filter(SuppressedMatch.master_id == r.master_id,
                                         SuppressedMatch.created_at >= since,
                                         SuppressedMatch.expires_at.isnot(None))   # machine-made only
    if field:
        q = q.filter(SuppressedMatch.kind == "rejected_value", SuppressedMatch.field == field)
    elif r.incoming_id:
        q = q.filter(SuppressedMatch.kind == "known_different", SuppressedMatch.other_id == r.incoming_id)
    else:
        q = None
    if q is not None:
        for s in q.all():
            db.delete(s)
    ev = dict(r.evidence or {})
    ag = dict(ev.get("agent") or {})
    ag["undone"] = True
    ev["agent"] = ag
    ev.pop("outcome", None)
    r.evidence = ev
    flag_modified(r, "evidence")
    r.status, r.resolved_at = "pending", None


# ── Self-stop ────────────────────────────────────────────────────────────────

def kind_stats(db) -> dict:
    """Per stoppable kind: actions counted since the last resume (at most the
    window), how many of them people undid, and whether it is stopped."""
    from config import settings
    from database.models import AgentAction
    window = int(settings.agent_undo_window)
    limit = settings.agent_undo_stop_rate * window
    out = {}
    for kind in STOPPABLE:
        resumed = (db.query(AgentAction.at).filter(AgentAction.kind == "resume", AgentAction.summary == kind)
                   .order_by(AgentAction.at.desc()).first())
        q = db.query(AgentAction.undone_at).filter(AgentAction.kind == kind)
        if resumed:
            q = q.filter(AgentAction.at > resumed[0])
        rows = q.order_by(AgentAction.at.desc()).limit(window).all()
        undone = sum(1 for (u,) in rows if u is not None)
        out[kind] = {"counted": len(rows), "undone": undone, "stopped": undone > limit,
                     "resumed_at": resumed[0].isoformat() if resumed else None}
    return out


def stopped_kinds(db) -> set:
    return {k for k, v in kind_stats(db).items() if v["stopped"]}


def resume(db, kind: str, *, by: str) -> None:
    from database.models import AgentAction
    if kind not in STOPPABLE:
        raise LookupError("not a kind the agent can stop")
    db.add(AgentAction(kind="resume", summary=kind, startup_name=f"turned back on by {by}"[:300], undo={}))
    db.commit()


# ── The card ─────────────────────────────────────────────────────────────────

def listing(db, limit: int = 200, kind: Optional[str] = None) -> list:
    from database.models import AgentAction
    q = db.query(AgentAction).filter(AgentAction.kind != "resume")
    if kind:
        q = q.filter(AgentAction.kind == kind)
    return [{"id": str(a.id), "at": a.at.isoformat() if a.at else None, "kind": a.kind,
             "startup_id": str(a.startup_id) if a.startup_id else None, "startup_name": a.startup_name,
             "summary": a.summary, "proof_url": a.proof_url, "proof_quote": a.proof_quote, "reason": a.reason,
             "usd": a.usd, "undone_at": a.undone_at.isoformat() if a.undone_at else None,
             "undone_by": a.undone_by, "can_undo": a.undone_at is None}
            for a in q.order_by(AgentAction.at.desc()).limit(limit).all()]
