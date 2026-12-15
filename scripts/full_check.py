"""
Full check of every startup and likely duplicate on the company GPT
(processing/full_check.py). Report only unless --apply.

  python3 scripts/full_check.py                 # report: reports/full_check/<stamp>.jsonl
  python3 scripts/full_check.py --limit 100     # the first 100 records only
  python3 scripts/full_check.py --apply         # act on it (reuses the report's verdicts)
  python3 scripts/full_check.py --summary FILE  # print a report's findings
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def summary(path: str) -> None:
    from database.connection import SessionLocal
    from database.models import Startup
    from processing import full_check as fc

    db = SessionLocal()
    protected = fc._protected_ids(db)
    groups, pairs = defaultdict(list), Counter()
    for line in open(path):
        r = json.loads(line)
        v = r["verdict"]
        if r["kind"] == "pair":
            pairs[(v.get("verdict"), v.get("confidence"))] += 1
            if v.get("verdict") == "same_company":
                groups["pair same_company"].append(f'{r["names"][0]} = {r["names"][1]} ({v.get("confidence")})')
            continue
        s = db.get(Startup, r["id"])
        if s is None:
            continue
        act = fc.decide(s, v, r["id"] in protected)
        if act != "ok":
            groups[act].append(f'{r["name"]} | {r.get("website") or "—"} | {v["entity_type"]} '
                               f'{v["confidence"]} {",".join(v.get("problems") or [])} — {v["reason"][:120]}')
    for k, items in groups.items():
        print(f"\n== {k}: {len(items)}")
        for it in items:
            print("  " + it)
    print("\npairs:", dict(pairs))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--no-pairs", action="store_true")
    ap.add_argument("--summary")
    a = ap.parse_args()
    if a.summary:
        summary(a.summary)
        sys.exit(0)
    from processing.full_check import run
    out = run(lambda p: print(f"  {p['label']}: {p.get('done')}/{p.get('total')}", flush=True),
              apply=a.apply, limit=a.limit, pairs=not a.no_pairs)
    print(json.dumps(out, indent=1))
