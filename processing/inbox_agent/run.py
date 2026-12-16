"""
Many Review Inbox questions through the agent (plans/AGENTIC_INBOX_PLAN.md A4).

Report mode (apply=False) researches and decides but changes NOTHING in the
database; every decision goes to reports/inbox_agent/<stamp>.jsonl for the
owner to read. Apply mode acts, question by question, so a crash loses
nothing. Six questions side by side on the company GPT; stops at the run's
dollar cap or when the monthly budget pauses.
"""
import json
import logging
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

REPORT_DIR = Path(__file__).resolve().parents[2] / "reports" / "inbox_agent"
TYPES = ("possible_duplicate", "field_update", "legitimacy_check")
PARALLEL = 6
RETRY_AFTER_DAYS = 14


def ready() -> tuple:
    from reasoning import cloud_llm
    if not cloud_llm.routed("inbox_agent"):
        return False, "the company GPT is off or not set up, or this month's budget is used up"
    return True, ""


def pick(db, *, limit: Optional[int] = None, per_type: Optional[int] = None, types=TYPES,
         ids=None) -> list:
    """Open questions, oldest first; skips ones the agent left open in the
    last RETRY_AFTER_DAYS (nothing new to find). `per_type` takes that many
    of each type (the owner's 20+20+20 check)."""
    from database.models import DuplicateReview
    q = db.query(DuplicateReview).filter(DuplicateReview.status == "pending",
                                         DuplicateReview.review_type.in_(list(types)))
    if ids:
        q = q.filter(DuplicateReview.id.in_(list(ids)))
    cutoff = (datetime.utcnow() - timedelta(days=RETRY_AFTER_DAYS)).isoformat()
    out, n, startups = [], Counter(), set()
    for r in q.order_by(DuplicateReview.created_at).all():
        if r.review_type == "field_update":
            if r.master_id in startups:
                continue                      # settled together with the startup's first field question
            startups.add(r.master_id)
        a = (r.evidence or {}).get("agent") or {}
        if a.get("undone"):
            continue                          # a person took the agent's action back: theirs now
        if not ids and a.get("applied") is False and (a.get("at") or "") >= cutoff:
            continue
        if per_type and n[r.review_type] >= per_type:
            continue
        n[r.review_type] += 1
        out.append(str(r.id))
        if limit and len(out) >= limit:
            break
    return out


def run(progress: Callable[[dict], None] = lambda p: None, *, apply: bool = False, limit: Optional[int] = None,
        per_type: Optional[int] = None, usd_cap: Optional[float] = None, ids=None, chat=None) -> dict:
    from config import settings
    from database.connection import SessionLocal
    from database.models import DuplicateReview
    from processing.full_check import _protected_ids
    from processing.inbox_agent.agent import settle
    from reasoning import cloud_llm

    ok, why = ready() if chat is None else (True, "")
    if not ok:
        return {"refused": why}
    cap = usd_cap if usd_cap is not None else settings.agent_run_usd
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = REPORT_DIR / f"{datetime.utcnow():%Y%m%d_%H%M%S}{'_apply' if apply else ''}.jsonl"
    db = SessionLocal()
    try:
        todo = pick(db, limit=limit, per_type=per_type, ids=ids)
        protected = frozenset(_protected_ids(db))
    finally:
        db.close()
    stats, spent, shared = Counter(), 0.0, {"paid_searches": 0}

    def one(review_id):
        s = SessionLocal()
        try:
            r = s.query(DuplicateReview).filter(DuplicateReview.id == review_id).first()
            if r is None or r.status not in ("pending", "checking"):
                return {"result": "skipped", "action": None, "why": "already settled", "usd": 0, "entry": None,
                        "type": None, "name": None}
            rtype, name = r.review_type, r.master_name    # read now: a move out deletes the review
            out = settle(s, r, apply=apply, protected=protected, shared=shared, chat=chat)
            return {**out, "type": rtype, "name": name}
        finally:
            s.close()

    done = 0
    with report.open("a") as f:
        for start in range(0, len(todo), PARALLEL):
            if spent >= cap:
                stats["stopped_at_cap"] = len(todo) - start
                break
            chunk = todo[start:start + PARALLEL]
            results = cloud_llm.map_ordered(["inbox_agent"], one, chunk) if chat is None \
                else [(True, one(i)) for i in chunk]
            for rid, (ok_, res) in zip(chunk, results):
                if not ok_:
                    stats["failed"] += 1
                    logger.warning(f"[InboxAgent] review {rid} crashed: {type(res).__name__}: {res}")
                    f.write(json.dumps({"review": rid, "result": "failed", "why": f"{type(res).__name__}: {res}"[:300]},
                                       ensure_ascii=False) + "\n")
                    continue
                spent += res.get("usd") or 0
                stats[res["result"]] += 1
                if res.get("action"):
                    stats[f"{res.get('type')}:{res['action']}"] += 1
                f.write(json.dumps({"review": rid, "type": res.get("type"), "name": res.get("name"),
                                    "result": res["result"], "action": res.get("action"), "why": res.get("why"),
                                    "entry": res.get("entry")}, ensure_ascii=False, default=str) + "\n")
            done += len(chunk)
            progress({"label": "ChatGPT agent working through the inbox", "done": done, "total": len(todo),
                      "usd": round(spent, 2)})
    out = {"report": str(report), "apply": apply, "questions": len(todo), "usd": round(spent, 2), **dict(stats)}
    logger.info(f"[InboxAgent] {out}")
    return out
