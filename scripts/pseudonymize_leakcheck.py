"""
How well are people's names masked before text would go to the cloud model?
Read-only and offline: nothing is sent anywhere, nothing is written.

Takes stored source excerpts (Startup.source_excerpt) of startups that have
founders (raw_data["founders"]), runs exactly what reasoning/cloud_llm.prepare would send, and
counts founder names still readable in it. The target is zero.

    python3 scripts/pseudonymize_leakcheck.py              # 200 excerpts
    python3 scripts/pseudonymize_leakcheck.py --limit 500 --show 20

The founders of the record are NOT passed as known names here (production
callers pass them): this measures the harder case, a page whose people
HubDrive doesn't know yet. --with-known measures the production case.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--show", type=int, default=10, help="leaks to print")
    ap.add_argument("--with-known", action="store_true", help="pass the record's founders, as production does")
    ap.add_argument("--no-stored", action="store_true",
                    help="don't use HubDrive's stored founder list (tests the patterns and recogniser alone)")
    args = ap.parse_args()

    from sqlalchemy import func, text
    from database.connection import SessionLocal
    from database.models import Startup
    from reasoning import cloud_llm, pseudonymize
    from reasoning.pseudonymize import _fold, founder_names_in

    if args.no_stored:
        pseudonymize._stored_names = lambda: ()

    db = SessionLocal()
    has_founders = text("jsonb_typeof((raw_data::jsonb)->'founders') IN ('array', 'string')")
    rows = (db.query(Startup.id, Startup.name, Startup.source_excerpt, Startup.raw_data)
            .filter(Startup.source_excerpt.isnot(None), func.length(Startup.source_excerpt) > 200, has_founders)
            .order_by(func.random()).limit(args.limit).all())
    founders = {r.id: [n for n in founder_names_in((r.raw_data or {}).get("founders")) if len(n.split()) >= 2]
                for r in rows}
    db.close()

    checked = names_present = leaked = refused = masked_total = 0
    leaks = []
    for sid, sname, excerpt, _ in rows:
        present = [n for n in founders.get(sid, []) if f" {_fold(n)} " in f" {_fold(excerpt)} "]
        if not present:
            continue
        try:
            _, user, mapping = cloud_llm.prepare("", excerpt, present if args.with_known else (), keep=[sname])
        except cloud_llm.CloudUnavailable:
            refused += 1
            continue
        checked += 1
        names_present += len(present)
        masked_total += len(mapping)
        folded = f" {_fold(user)} "
        for n in present:
            if f" {_fold(n)} " in folded:
                leaked += 1
                leaks.append((sname, n))

    print(f"Excerpts with a founder named in them: {checked} (refused by the partner guard: {refused})")
    print(f"Name recogniser (spaCy): {'on' if pseudonymize.ner_available() else 'not installed'}"
          f" · stored names: {'off' if args.no_stored else 'on'} · founders passed: {'yes' if args.with_known else 'no'}")
    print(f"Founder names in those excerpts: {names_present}")
    print(f"Still readable after masking:     {leaked}"
          + (f"  ({leaked / names_present:.1%})" if names_present else ""))
    print(f"Placeholders used in total:       {masked_total}")
    for sname, n in leaks[:args.show]:
        print(f"  leak: {n!r} in the excerpt of {sname!r}")


if __name__ == "__main__":
    main()
