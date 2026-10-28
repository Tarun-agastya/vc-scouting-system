"""
Run the "is it a startup?" check over the records already stored (27 Oct 2026).

processing/legitimacy.py judges NEW names at ingest. The ~3,300 records stored
before it existed were never judged, and some are plainly not startups
("Unbekannt", "Not mentioned", "Greentech Startups", "Dr. Carmen Fritz").

Two passes, so the model only reads what is in doubt:
  1. assess() on every record — free, deterministic. Most are accepted.
  2. Each record it doubts gets the second opinion (the 14B model on its own
     source text), exactly what the overnight check gives a held name:
       clear startup      → left alone
       clear non-startup  → moved to "Kept out" (restorable from the inbox)
       unsure             → an "Is this a startup?" review for the owner,
                            capped by --max-inbox so the inbox can't flood

Dry run by default: prints every decision and changes nothing. A copy of each
moved record is kept in backups/deletions/ as well (exclusions.remove_startup).
Progress is saved in logs/assess_existing.json so a run can be resumed.

Usage:
    python3 scripts/assess_existing.py                  # dry run, model included
    python3 scripts/assess_existing.py --no-model       # pass 1 only (seconds)
    python3 scripts/assess_existing.py --apply --max-inbox 50
"""
import argparse
import functools
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
print = functools.partial(print, flush=True)  # noqa: A001

PROGRESS = os.path.join(ROOT, "logs", "assess_existing.json")


def record_dict(s) -> dict:
    raw = s.raw_data or {}
    return {"name": s.name, "website": s.website, "founded_year": s.founded_year,
            "employee_count": s.employee_count, "funding_stage": s.funding_stage,
            "founders": raw.get("founders") or [], "_entity": raw.get("_entity")}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--no-model", action="store_true", help="pass 1 only")
    ap.add_argument("--max-inbox", type=int, default=50)
    ap.add_argument("--limit", type=int, default=0, help="at most this many second opinions")
    args = ap.parse_args()

    from sqlalchemy.orm.attributes import flag_modified
    from database.connection import SessionLocal
    from database.models import DuplicateReview, Startup
    from processing import legitimacy
    from processing.legitimacy import NON_STARTUP_TYPES, PERSON_SHAPES, SHAPE_REASONS, assess, summary

    db = SessionLocal()
    progress = json.load(open(PROGRESS)) if os.path.exists(PROGRESS) else {"done": {}}
    doubted = []
    for s in db.query(Startup).order_by(Startup.created_at).all():
        if (s.raw_data or {}).get("_legitimacy", {}).get("settled"):
            continue                                   # a person or the check already decided
        if str(s.id) in progress["done"]:
            continue
        r = assess(record_dict(s), s.source_excerpt)
        if r["verdict"] != "accept":
            doubted.append((s.id, s.name, r))
    print(f"Pass 1: {len(doubted)} records doubted")
    for _, name, r in doubted:
        print(f"   {name[:45]:45} {summary(r)[:120]}")
    if args.no_model:
        return 0

    from reasoning.qwen_client import qwen_client

    out = {"keep": [], "move_out": [], "owner": [], "failed": []}
    inbox = 0
    started = time.time()
    for n, (sid, name, r) in enumerate(doubted, 1):
        if args.limit and n > args.limit:
            break
        s = db.query(Startup).filter(Startup.id == sid).first()
        if s is None:
            continue
        try:
            j = qwen_client.judge_entity(s.name, s.source_excerpt or "", s.short_description or s.description or "",
                                         (s.raw_data or {}).get("founders") or [])
        except Exception as exc:
            out["failed"].append(name)
            print(f"[{n}] {name}: second opinion failed ({exc}) — stopping")
            break
        sure, etype = j.get("confidence") == "high", j.get("entity_type")
        better = (j.get("company_name") or "").strip()
        shaped = {x["signal"] for x in r["reasons"] if x["weight"] < 0} & SHAPE_REASONS
        if sure and j.get("is_startup") and etype == "startup" and not better and not shaped:
            decision = "keep"
        elif sure and not j.get("is_startup") and etype in NON_STARTUP_TYPES | {"established_company"} \
                and not shaped & PERSON_SHAPES:
            decision = "move_out"
        else:
            decision = "owner"
        out[decision].append(name)
        print(f"[{n}/{len(doubted)}] {decision:8} {name[:40]:40} {etype} ({j.get('confidence')}) "
              f"{('→ ' + better) if better else ''} — {(j.get('reason') or '')[:90]}")
        if not args.apply:
            continue

        if decision == "keep":
            raw = dict(s.raw_data or {})
            raw["_legitimacy"] = {**(raw.get("_legitimacy") or {}), "settled": "accepted by the second opinion"}
            s.raw_data = raw
            flag_modified(s, "raw_data")
            db.commit()
        elif decision == "move_out":
            reasons = [x for x in r["reasons"] if x["weight"] < 0] + [{
                "signal": "second_opinion", "weight": -4,
                "detail": f"second opinion: {etype.replace('_', ' ')} — {j.get('reason', '')}"[:300]}]
            legitimacy.move_out(db, str(sid), reasons=reasons, kind=etype, by="the backlog check")
        elif inbox < args.max_inbox:
            legitimacy.open_check(db, s, r)
            db.flush()
            rv = (db.query(DuplicateReview).filter(DuplicateReview.master_id == sid,
                                                   DuplicateReview.review_type == "legitimacy_check",
                                                   DuplicateReview.status == "checking").first())
            rv.status = "pending"
            rv.evidence = {**rv.evidence, "judge": j, **({"suggested_name": better} if better else {})}
            rv.llm_explanation = (f"Second opinion: {(etype or 'unclear').replace('_', ' ')} ({j.get('confidence')}). "
                                  f"{j.get('reason') or ''}")[:2000]
            db.commit()
            inbox += 1
        else:
            continue                                   # over the inbox cap: not marked done, next run
        progress["done"][str(sid)] = decision
        os.makedirs(os.path.dirname(PROGRESS), exist_ok=True)
        with open(PROGRESS + ".tmp", "w") as f:
            json.dump(progress, f)
        os.replace(PROGRESS + ".tmp", PROGRESS)

    print(f"\n{'APPLIED' if args.apply else 'DRY RUN'} in {(time.time() - started) / 60:.0f} min: "
          f"{len(out['keep'])} kept, {len(out['move_out'])} moved to Kept out, "
          f"{len(out['owner'])} for the owner{f' ({inbox} sent to the inbox)' if args.apply else ''}, "
          f"{len(out['failed'])} failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
