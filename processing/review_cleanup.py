"""
"Clear up with ChatGPT" — the Review Inbox's one-click clear-up (owner, 15 Dec
2026: "create an option to clear the review box, put all the requests for a
clear-up through ChatGPT").

One worker job (kind "review_cleanup") runs every step that is already allowed,
in this order, on the company GPT, and reports progress after each:

  1. tidy          stored verdicts + values written differently + impossible
                   staff bands -> keep the stored value (review_resolver.apply_stored)
  2. judge         every field question and duplicate without a current verdict
                   is judged; "keep stored" and "different companies" at high
                   confidence close (review_resolver.resolve_pending)
  3. merge         duplicates by the fixed rule, or "same company" (high) plus
                   the same own website or a full founder name — snapshot and
                   Undo for each (auto_merge.auto_merge_pending)
  4. split lists   tags/founders unions split out of mixed questions
  5. research      field questions looked up, the startup's own pages first; a
                   value is applied only from its own website at high
                   confidence (review_researcher.research_pending)
  6. startup?      "is this a startup?" questions: clear non-startups go to
                   Kept out; a startup is confirmed only with a website that
                   matches its name (legitimacy.check_one)
  7. agent         every question still open is researched by the inbox agent
                   (processing/inbox_agent, owner decisions 15 Dec 2026): it
                   searches, reads pages and acts only on proof it opened;
                   each action is listed under "What ChatGPT did" with Undo

Nothing here decides anything new: every rule is the one the owner approved
for the nightly runs (plans/CLOUD_FIRST_PLAN.md, memory "review-inbox-
autonomy-gates"). It refuses to run when the company GPT is off, so a click
never quietly falls back to the local model. Every closing is machine-marked,
so it never counts as a person's decision in the trust ledger.
"""
import asyncio
import logging
from datetime import datetime
from typing import Callable

logger = logging.getLogger(__name__)

STEPS = ("tidy", "judge", "merge", "split lists", "research", "startup?", "agent")
LABELS = {
    "tidy": "Tidying values written differently",
    "judge": "Judging duplicates and field changes",
    "merge": "Merging clear duplicates",
    "split lists": "Splitting tag and founder lists",
    "research": "Looking up field changes on the web",
    "startup?": "Checking 'Is this a startup?'",
    "agent": "ChatGPT researching what is still open",
}


def pending_counts(db) -> dict:
    from sqlalchemy import func
    from database.models import DuplicateReview
    return dict(db.query(DuplicateReview.review_type, func.count())
                .filter(DuplicateReview.status == "pending").group_by(DuplicateReview.review_type).all())


def ready() -> tuple:
    """(ok, why) — the company GPT must do the judging."""
    from reasoning import cloud_llm
    if not cloud_llm.routed("adjudicate"):
        return False, "the company GPT is off or not set up, or this month's budget is used up"
    return True, ""


async def _in_thread(fn):
    return await asyncio.get_event_loop().run_in_executor(None, fn)


async def run(progress: Callable[[dict], None] = lambda p: None, *, research_searches: int = 150) -> dict:
    from config import settings
    from database.connection import SessionLocal
    from processing import legitimacy
    from processing.auto_merge import auto_merge_pending
    from processing.list_field_drain import drain_mixed_list_fields
    from processing.review_actions import record_resolver_run
    from processing.review_researcher import research_pending
    from processing.review_resolver import apply_stored, resolve_pending

    ok, why = ready()
    if not ok:
        return {"refused": why}
    started = datetime.utcnow()
    db = SessionLocal()
    try:
        before = pending_counts(db)
    finally:
        db.close()
    out = {"before": before, "steps": {}}

    def step(i: int, key: str, stats: dict) -> None:
        out["steps"][key] = stats
        progress({"step": i + 1, "of": len(STEPS), "label": LABELS[key], "done": list(out["steps"])})

    progress({"step": 1, "of": len(STEPS), "label": LABELS["tidy"], "done": []})
    step(0, "tidy", await _in_thread(lambda: apply_stored(apply=True)))

    progress({"step": 2, "of": len(STEPS), "label": LABELS["judge"], "done": list(out["steps"])})
    judged = await resolve_pending(limit=1000, apply=True)
    step(1, "judge", {k: v for k, v in dict(judged).items() if not isinstance(v, (list, dict))})

    progress({"step": 3, "of": len(STEPS), "label": LABELS["merge"], "done": list(out["steps"])})
    merged = await _in_thread(lambda: auto_merge_pending(500, apply=True))
    merged.pop("_pairs", None)
    step(2, "merge", {k: v for k, v in merged.items() if not k.startswith("rejected")})

    def _split():
        db2 = SessionLocal()
        try:
            return drain_mixed_list_fields(db2, apply=True)
        finally:
            db2.close()
    split = await _in_thread(_split)
    step(3, "split lists", split if isinstance(split, dict) else {"result": str(split)})

    progress({"step": 5, "of": len(STEPS), "label": LABELS["research"], "done": list(out["steps"])})
    old_cap = settings.resolver_max_searches
    settings.resolver_max_searches = research_searches
    try:
        researched = await research_pending(limit=research_searches, apply=True)
    finally:
        settings.resolver_max_searches = old_cap
    step(4, "research", dict(researched))

    progress({"step": 6, "of": len(STEPS), "label": LABELS["startup?"], "done": list(out["steps"])})
    step(5, "startup?", await _in_thread(_check_startups))

    progress({"step": 7, "of": len(STEPS), "label": LABELS["agent"], "done": list(out["steps"])})
    step(6, "agent", await _in_thread(lambda: _agent(progress)))

    db = SessionLocal()
    try:
        out["after"] = pending_counts(db)
    finally:
        db.close()
    out["closed"] = sum(out["before"].values()) - sum(out["after"].values())
    record_resolver_run("cleanup", {"closed": out["closed"], **{f"{k}": 1 for k in out["steps"]}}, started)
    logger.info(f"[Cleanup] {out['closed']} questions settled: {out['after']}")
    return out


def _agent(progress) -> dict:
    """Step 7: the inbox agent on what is still open, within the run cap."""
    from processing.inbox_agent.run import run
    res = run(lambda p: progress({"step": 7, "of": len(STEPS), "label": LABELS["agent"], "sub": p}), apply=True)
    return {k: v for k, v in res.items() if k != "report" and isinstance(v, (int, float, str))}


def _check_startups() -> dict:
    """Every pending "is this a startup?" question the current model hasn't
    judged in the last resolver_rejudge_days, through legitimacy.check_one
    (the nightly rules). Stops after 3 failures in a row."""
    from collections import Counter
    from database.connection import SessionLocal
    from database.models import DuplicateReview
    from processing.legitimacy import check_one
    from processing.review_resolver import _fresh, _judge_model, _parse_at

    stats, fails = Counter(), 0
    db = SessionLocal()
    try:
        model = _judge_model()
        rows = (db.query(DuplicateReview).filter(DuplicateReview.review_type == "legitimacy_check",
                                                 DuplicateReview.status == "pending")
                .order_by(DuplicateReview.created_at).all())
        for r in rows:
            j = (r.evidence or {}).get("judge") or {}
            if _fresh(_parse_at(j.get("at")), j.get("model") or "") and j.get("model") == model:
                stats["skipped (judged recently)"] += 1
                continue
            try:
                stats[check_one(db, r)] += 1
                fails = 0
            except Exception as exc:
                db.rollback()
                stats["failed"] += 1
                fails += 1
                logger.warning(f"[Cleanup] startup check failed: {type(exc).__name__}")
                if fails >= 3:
                    break
    finally:
        db.close()
    return dict(stats)
