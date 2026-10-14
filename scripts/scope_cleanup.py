"""
Remove what HubDrive does not track (owner decision, 7 Oct 2026; rules in
processing/scope.py):

  * startups outside DACH and the EU (UK, US, Norway, Ukraine, ...);
  * hubs, accelerators, founder centres, technology parks, associations,
    foundations and public bodies — they are not startups.

Investors are NOT touched (the owner has a separate plan for them), and a
record with no known country is kept.

    python3 scripts/scope_cleanup.py            # dry run: lists everything, changes nothing
    python3 scripts/scope_cleanup.py --apply    # backup, export, delete

--apply takes a fresh backup (pg_dump + Qdrant snapshot) first and refuses to
run without one, then writes every deleted record IN FULL (all columns, plus
the reviews that named it) to backups/deletions/scope_<timestamp>.json — the
audit trail, and enough to restore a record by hand. Deletion is the same as
the dashboard's delete: the row, its reviews and suppressions, its search vector.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def candidates(db):
    from database.models import Startup
    from processing import scope

    out = []
    for s in db.query(Startup).order_by(Startup.name).all():
        if scope.region(s.country, s.city) == "outside":
            out.append((s, f"outside DACH/EU (country: {s.country or '—'}, city: {s.city or '—'})"))
            continue
        why = scope.hub_or_association(s.name)
        if why:
            out.append((s, f"hub / association / public body ('{why}')"))
    return out


def _row(s) -> dict:
    return {c.name: getattr(s, c.name) for c in s.__table__.columns}


def delete_one(db, s) -> None:
    from database.models import DuplicateReview, SuppressedMatch

    sid = s.id
    db.query(DuplicateReview).filter(
        (DuplicateReview.master_id == sid) | (DuplicateReview.incoming_id == sid)
    ).delete(synchronize_session=False)
    db.query(SuppressedMatch).filter(
        (SuppressedMatch.master_id == sid) | (SuppressedMatch.other_id == sid)
    ).delete(synchronize_session=False)
    db.delete(s)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    from database.connection import SessionLocal
    from database.models import DuplicateReview

    db = SessionLocal()
    try:
        cands = candidates(db)
        outside = [c for c in cands if c[1].startswith("outside")]
        hubs = [c for c in cands if not c[1].startswith("outside")]
        print(f"Outside DACH/EU: {len(outside)}   Hubs/associations: {len(hubs)}   Total: {len(cands)}")
        for s, why in cands:
            print(f"  {s.name[:60]:60} {why}")
        if not args.apply:
            print("\nDry run — nothing changed. Re-run with --apply to delete.")
            return 0

        from processing.backup import run_backup
        b = run_backup()
        if "error" in b:
            print(f"✗ Backup failed ({b['error']}) — nothing deleted.")
            return 1
        print(f"✓ Backup taken: {b}")

        out_dir = Path(__file__).resolve().parent.parent / "backups" / "deletions"
        out_dir.mkdir(parents=True, exist_ok=True)
        export = out_dir / f"scope_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        records = []
        for s, why in cands:
            reviews = db.query(DuplicateReview).filter(
                (DuplicateReview.master_id == s.id) | (DuplicateReview.incoming_id == s.id)).all()
            records.append({"reason": why, "startup": _row(s), "reviews": [_row(r) for r in reviews]})
        export.write_text(json.dumps(records, default=str, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"✓ Exported {len(records)} records to {export}")

        from vector_db.qdrant_store import qdrant_store

        deleted, failed = 0, 0
        for s, why in cands:
            sid = str(s.id)
            try:
                delete_one(db, s)
                db.commit()
                deleted += 1
            except Exception as exc:
                db.rollback()
                failed += 1
                print(f"  ✗ {s.name}: {type(exc).__name__}: {exc}")
                continue
            try:
                qdrant_store.delete_startup(sid)
            except Exception as exc:
                print(f"  ! search index delete failed for {s.name}: {exc}")
        print(f"✓ Deleted {deleted}" + (f", {failed} failed" if failed else ""))
        return 1 if failed else 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
