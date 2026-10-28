"""
Measure the "is it a startup?" check before it is allowed to act (read-only).

WHY (27 Oct 2026). processing/legitimacy.py keeps junk out of the startups
table. A wrong "reject" hides a real lead, so before `legitimacy.mode` goes
from report to enforce this must show, on labelled examples, that it rejects
junk and never a real company.

THE LABELLED SET
  junk   records a person deleted as "not a startup" (backups/deletions/),
         the junk of the 27 Oct newsletter backfill, and older records whose
         names are labels ("Greentech Startups") or people ("Dr. X")
  lead   a founder named in place of the company — must be held, not
         accepted (a rename is needed) and preferably not rejected
  real   verified records that have their own website, plus real finds of
         the 27 Oct backfill

Each case's stored source_excerpt is extracted again with the CURRENT prompt
(so the extractor's entity_type is part of what is measured), the case's name
is found among what came back, and assess() judges it. A case the extractor no
longer returns counts as dropped — good for junk, a recall LOSS for real.

The name lists added on 27 Oct (label_name_patterns, six incumbents) are
switched off here by default: the point is to see whether the logic alone
does their job. --with-lists keeps them.

Extractions are cached in logs/eval_legitimacy_cache.json, so re-running after
a weight change in config/tuning.yaml takes seconds.

Usage:
    python3 scripts/eval_legitimacy.py                 # ~40 real + all junk/leads
    python3 scripts/eval_legitimacy.py --real 80
    python3 scripts/eval_legitimacy.py --with-lists
"""
import argparse
import functools
import glob
import hashlib
import json
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
print = functools.partial(print, flush=True)  # noqa: A001

CACHE = os.path.join(ROOT, "logs", "eval_legitimacy_cache.json")

# Judged by hand on 27 Oct 2026 (the backfill's records; see the plan).
JUNK_NAMES = ["Münchner Gründungsbüro", "Sonja Kehr",   # verified records that are an office and a person
              "Semantische Suche", "Performance", "KI Connect", "CyberChampions Award", "GovTech Factory",
              "Agentic AI Hub", "Munich Urban Colab", "Project A"]
LEAD_NAMES = ["Suna Tamboga", "Suna Marie", "Amerigo Velletti", "Stanley Virgint", "Henry Langmack",
              "Fellow Klaas", "Dr. Vivien Karl", "Garry Lazovskis and Minh Vu Ngo"]
REAL_NAMES = ["WhyBrilliant", "Hansetherm", "Lightscale AI", "Cygrid", "Evasive Robotics", "Porelio",
              "ARC Intelligence", "Serwas Technologies", "Cyclize", "Eversion Technologies", "Qodia", "Mika",
              "Theo", "Kyrok", "Nays", "Atios", "Valueverde", "Sonexos", "Samplab", "Greenlyze"]
# Older records whose names are a category or a person (checked one by one 27 Oct).
OLD_JUNK = ["Additive Manufacturing Startups", "Carina Goldschmid and Philipp Schrögel", "Das Climatetech",
            "Der Ort", "Die Zukunft der Energiewirtschaft", "Dr. Carmen Fritz", "Dr. Erik Ehmann",
            "Dr. Judit Klein", "Dr. Martin Körner", "Dr. Michael Singer", "E-Mobility Startups",
            "Enterprise Software Startups", "Greentech Startups", "Healthtech Startups",
            "Initiative Women Startup", "Logistik-Startups", "Munich Startup", "Peter Götz und Daniel Ziegler",
            "Robotik-Startups", "Selected Startups", "Social Startups", "Vera Meinert's Proptech-Startup"]


def cases(db, n_real: int) -> list:
    from database.models import Startup

    out = []
    for f in sorted(glob.glob(os.path.join(ROOT, "backups", "deletions", "manual_*.jsonl"))):
        for line in open(f, encoding="utf-8"):
            row = json.loads(line)["startup"]
            if row.get("source_excerpt"):
                label = "lead" if row["name"] in LEAD_NAMES else "junk"
                row = {**row, "founders": (row.get("raw_data") or {}).get("founders") or [],
                       "description": row.get("short_description") or row.get("description")}
                out.append({"name": row["name"], "excerpt": row["source_excerpt"], "label": label,
                            "row": {k: row.get(k) for k in ("name", "website", "founded_year", "employee_count",
                                                             "funding_stage", "founders", "source", "description")}})

    def by_name(names, label):
        for s in db.query(Startup).filter(Startup.name.in_(names), Startup.source_excerpt.isnot(None)).all():
            out.append({"name": s.name, "excerpt": s.source_excerpt, "label": label, "row": _row(s)})

    by_name(JUNK_NAMES + OLD_JUNK, "junk")
    by_name(LEAD_NAMES, "lead")
    by_name(REAL_NAMES, "real")
    pool = (db.query(Startup).filter(Startup.verification_status == "verified", Startup.website.isnot(None),
                                     Startup.source_excerpt.isnot(None)).order_by(Startup.id).all())
    random.Random(27).shuffle(pool)
    taken = {c["name"] for c in out}
    for s in pool:
        if n_real <= 0:
            break
        if s.name not in taken:
            out.append({"name": s.name, "excerpt": s.source_excerpt, "label": "real", "row": _row(s)})
            n_real -= 1
    seen, uniq = set(), []
    for c in out:
        if c["name"] not in seen:
            seen.add(c["name"])
            uniq.append(c)
    return uniq


def _row(s) -> dict:
    return {"name": s.name, "website": s.website, "founded_year": s.founded_year, "source": s.source,
            "description": s.short_description or s.description,
            "employee_count": s.employee_count, "funding_stage": s.funding_stage,
            "founders": (s.raw_data or {}).get("founders") or []}


def extract(excerpt: str, cache: dict) -> list:
    from reasoning.qwen_client import qwen_client

    key = hashlib.sha1(excerpt.encode()).hexdigest()
    if key not in cache:
        try:
            cache[key] = qwen_client.extract_startups(excerpt)
        except Exception as exc:
            print(f"   extraction failed: {type(exc).__name__}: {str(exc)[:80]}")
            return None
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        with open(CACHE + ".tmp", "w") as f:
            json.dump(cache, f, default=str)
        os.replace(CACHE + ".tmp", CACHE)
    return cache[key]


def find(name: str, extracted: list):
    from rapidfuzz import fuzz
    from processing.legitimacy import _fold

    target = _fold(name)
    best, best_r = None, 0
    for s in extracted:
        r = fuzz.ratio(_fold(s.get("name")), target)
        if r > best_r:
            best, best_r = s, r
    if best is None:
        return None
    got = _fold(best.get("name"))
    return best if best_r >= 85 or (len(target) >= 4 and target in got) else None


def overnight(c, rec, res, cache, why):
    """What check_one would do (web search left out — counted as 'owner')."""
    from processing.legitimacy import NON_STARTUP_TYPES, needs_spot_check
    from reasoning.qwen_client import qwen_client

    spot = needs_spot_check(res, rec.get("source"))
    if res["verdict"] == "reject" or (res["verdict"] == "accept" and not spot):
        return res["verdict"], why
    key = "judge:" + hashlib.sha1((c["name"] + c["excerpt"]).encode()).hexdigest()
    if key not in cache:
        cache[key] = qwen_client.judge_entity(c["name"], c["excerpt"], rec.get("description") or "",
                                              rec.get("founders") or [])
    j = cache[key]
    sure, etype, better = j.get("confidence") == "high", j.get("entity_type"), (j.get("company_name") or "").strip()
    tag = f"{'spot' if spot else 'held'} → 14B {etype} ({j.get('confidence')}){' name=' + better if better else ''}"
    from processing.legitimacy import SHAPE_REASONS
    shaped = {r["signal"] for r in res["reasons"] if r["weight"] < 0} & SHAPE_REASONS
    if (not shaped and sure and j.get("is_startup") and etype == "startup" and not better) or \
            (spot and not (sure and not j.get("is_startup"))):
        return "accept", tag
    if not spot and sure and not j.get("is_startup") and etype in NON_STARTUP_TYPES | {"established_company"}:
        return "reject", tag
    return "owner", tag


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--real", type=int, default=40, help="random verified records with a website")
    ap.add_argument("--with-lists", action="store_true", help="keep the 27 Oct name lists on")
    ap.add_argument("--no-extract", action="store_true", help="use cached extractions only")
    ap.add_argument("--overnight", action="store_true",
                    help="also play out the overnight second opinion: where each name finally ends up")
    args = ap.parse_args()

    if not args.with_lists:
        import config.tuning_loader as tl
        orig = tl.get_institutional_junk_config
        added = {"dehn se", "gea group", "phoenix contact", "harting", "vacom", "uhlmann pac-systeme"}

        def without_lists():
            cfg = dict(orig())
            cfg["label_name_patterns"] = []
            cfg["known_incumbents"] = [k for k in cfg.get("known_incumbents") or [] if k not in added]
            return cfg
        tl.get_institutional_junk_config = without_lists

    from database.connection import SessionLocal
    from processing.legitimacy import assess, summary

    db = SessionLocal()
    cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
    all_cases = cases(db, args.real)
    print(f"{len(all_cases)} cases: " + ", ".join(
        f"{sum(c['label'] == l for c in all_cases)} {l}" for l in ("junk", "lead", "real")))

    table = {}
    wrong = []
    for i, c in enumerate(all_cases, 1):
        key = hashlib.sha1(c["excerpt"].encode()).hexdigest()
        if args.no_extract and key not in cache:
            continue
        got = extract(c["excerpt"], cache)
        if got is None:
            continue
        hit = find(c["name"], got)
        if hit is None:
            outcome, why = "dropped", "extractor no longer returns it"
        else:
            # Facts the stored row has but this re-extraction may have left out.
            rec = {**{k: v for k, v in c["row"].items() if v}, **{k: v for k, v in hit.items() if v}}
            res = assess(rec, c["excerpt"])
            outcome, why = res["verdict"], summary(res)
            if args.overnight:
                outcome, why = overnight(c, rec, res, cache, why)
        table.setdefault(c["label"], {}).setdefault(outcome, 0)
        table[c["label"]][outcome] += 1
        bad = (c["label"] == "real" and outcome not in ("accept",)) or \
              (c["label"] == "junk" and outcome == "accept") or (c["label"] == "lead" and outcome in ("accept", "reject"))
        mark = "✗" if bad else " "
        print(f"{mark} [{i:3d}] {c['label']:4} {outcome:7} {c['name'][:40]:40} {why[:110]}")
        if bad:
            wrong.append((c, outcome, why))

    cols = ("accept", "owner", "reject", "dropped") if args.overnight else ("accept", "hold", "reject", "dropped")
    print("\n           " + "".join(f"{c:>8}" for c in cols))
    for label in ("junk", "lead", "real"):
        t = table.get(label, {})
        print(f"  {label:6} " + "".join(f"{t.get(o, 0):8d}" for o in cols))
    real_rejected = [w for w in wrong if w[0]["label"] == "real" and w[1] == "reject"]
    print(f"\nReal companies REJECTED: {len(real_rejected)}  (must be 0 before mode: enforce)")
    for c, o, why in real_rejected:
        print(f"   {c['name']}: {why}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
