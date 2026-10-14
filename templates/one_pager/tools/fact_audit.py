"""
Phase F7 — how often does a one-pager print a WRONG fact?

    python3 templates/one_pager/tools/fact_audit.py            # what the pages print now
    python3 templates/one_pager/tools/fact_audit.py --redecide # re-decide from stored candidates

Compares each one-pager's printed team size / founding year / location with
fact_truth.yaml and classes every fact:

  correct  — matches the truth
  close    — a team size within 20 % of the truth (printed "ca." on purpose)
  withheld — not printed; an open question asks a person (acceptable)
  WRONG    — printed and wrong (the target is zero)

--redecide re-runs facts.decide over the `fact_candidates` each YAML stores —
no network, no model — so a change to the rules in facts.py is measured on
real data before anything is regenerated. Exit code 1 if anything is WRONG.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import yaml  # noqa: E402

import facts  # noqa: E402

FIELDS = ("team_size", "founded", "location")


def _nums(v) -> list:
    return [float(n) for n in re.findall(r"\d+", str(v or ""))]


def classify(field: str, printed, truth: str) -> str:
    if printed in (None, "", "k. A.", "n/a"):
        return "withheld"
    if field == "location":
        return "correct" if facts.value_key("location", re.sub(r"^(ca\.|approx\.)\s*", "", str(printed))) \
            == facts.value_key("location", truth) else "WRONG"
    if field == "founded":
        p, t = re.findall(r"(?:19|20)\d\d", str(printed)), re.findall(r"(?:19|20)\d\d", truth)
        return "correct" if p and t and p[0] == t[0] else "WRONG"
    p, t = _nums(printed), _nums(truth)
    if not p or not t:
        return "WRONG"
    lo, hi = min(t), max(t)
    if lo <= p[0] <= hi and (len(p) == 1 or lo <= p[-1] <= hi):
        return "correct"
    mid = (lo + hi) / 2
    if all(abs(x - mid) / mid <= 0.20 for x in p):
        return "close"
    return "WRONG"


def redecide(data: dict) -> dict:
    """The value each field would get from today's rules over the stored candidates."""
    stored = data.get("fact_candidates") or {}
    manual = data.get("manual") or {}
    out = {}
    for f in FIELDS:
        if manual.get(f):
            out[f] = manual[f]
            continue
        cands = [facts.Candidate(f, c["value"], c.get("raw", c["value"]), c["kind"], c.get("url", ""),
                                 c.get("snippet", ""), c.get("date"), c.get("low"), c.get("high"))
                 for c in stored.get(f, [])]
        d = facts.decide(f, cands)
        out[f] = ("ca. " + d.value) if (d.value and d.approximate) else d.value
    return out


def audit(data_dir: Path, truth: dict, *, re_decide: bool = False) -> list:
    rows = []
    for slug, fields in truth.items():
        p = data_dir / f"{slug}.de.yaml"
        if not p.exists():
            rows.append((slug, "—", "—", "—", "missing one-pager"))
            continue
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        printed = redecide(data) if re_decide else {f: data.get(f) for f in FIELDS}
        for f, t in (fields or {}).items():
            rows.append((slug, f, printed.get(f), t["value"], classify(f, printed.get(f), t["value"])))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--redecide", action="store_true")
    ap.add_argument("--truth", default=str(HERE / "fact_truth.yaml"))
    ap.add_argument("--data", default=str(HERE / "data"))
    args = ap.parse_args()
    truth = yaml.safe_load(Path(args.truth).read_text(encoding="utf-8")) or {}
    rows = audit(Path(args.data), truth, re_decide=args.redecide)
    print(f"{'one-pager':12} {'fact':10} {'printed':14} {'truth':10} result")
    for slug, f, printed, t, result in rows:
        print(f"{slug:12} {f:10} {str(printed):14} {str(t):10} {result}")
    counts = {k: sum(1 for r in rows if r[4] == k) for k in ("correct", "close", "withheld", "WRONG")}
    print("\n" + "  ".join(f"{k}: {v}" for k, v in counts.items()))
    return 1 if counts["WRONG"] else 0


if __name__ == "__main__":
    sys.exit(main())
