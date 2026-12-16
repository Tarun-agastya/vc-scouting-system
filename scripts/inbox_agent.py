"""
The Review Inbox agent (processing/inbox_agent). Report only unless --apply.

  python3 scripts/inbox_agent.py --per-type 20          # the owner's 60-question check
  python3 scripts/inbox_agent.py --apply --ids-from FILE  # apply to exactly the questions of a report
  python3 scripts/inbox_agent.py --summary FILE         # print a report for reading
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def summary(path: str) -> None:
    rows = [json.loads(x) for x in open(path)]
    c = Counter((r.get("type"), r.get("action")) for r in rows)
    print("by type and action:", dict(c))
    for r in rows:
        e = r.get("entry") or {}
        d = e.get("decision") or {}
        print(f"\n[{r.get('type')}] {r.get('name')} → {r.get('action')} ({r['result']})"
              + (f" — not done because: {r['why']}" if r.get("why") else ""))
        print(f"   model said: {d.get('action')} ({d.get('confidence')}) {d.get('reason', '')[:220]}")
        for k in ("keeper_id", "field", "value", "new_name", "website_found", "kind"):
            if d.get(k):
                print(f"   {k}: {d[k]}")
        if d.get("proof_url"):
            print(f"   proof: {d['proof_url']} — “{d.get('proof_quote', '')[:160]}”")
        print(f"   steps: {' → '.join(s['tool'] for s in e.get('steps', []))}  (${e.get('usd', 0)})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--per-type", type=int)
    ap.add_argument("--usd", type=float)
    ap.add_argument("--ids-from", help="a report file: run exactly its questions")
    ap.add_argument("--summary")
    a = ap.parse_args()
    if a.summary:
        summary(a.summary)
        sys.exit(0)
    ids = [json.loads(x)["review"] for x in open(a.ids_from)] if a.ids_from else None
    from processing.inbox_agent.run import run
    out = run(lambda p: print(f"  {p['done']}/{p['total']}  ${p['usd']}", flush=True), apply=a.apply,
              limit=a.limit, per_type=a.per_type, usd_cap=a.usd, ids=ids)
    print(json.dumps(out, indent=1))
