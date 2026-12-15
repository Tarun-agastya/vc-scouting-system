"""
Local model vs the company GPT (GPT-6 Luna), job by job, on HubDrive's own
cases with known answers (plan C4, 8 Dec 2026). Read-only: no startup, review
or use case is changed; the only writes are the cloud call log and the report.

Both sides run HubDrive's REAL code (qwen_client / the adjudicator / Ask's
judging), once with the cloud switched off for the job and once with it on —
only inside this process, the running services are not touched. So the cloud
side goes through the same privacy steps (no partner terms, people's names
masked) and the same checks after the answer (grounding, cluster-in-industry)
that production would use.

    python3 scripts/bench_cloud_task.py                    # every job, default sizes
    python3 scripts/bench_cloud_task.py --jobs dedup,classify --n 20

Jobs and their answer keys:
  extract    5 fixed texts with known companies (incl. two traps where the right
             answer is one company / none), plus stored excerpts whose company
             is known (real: must be found) or whose "company" is junk a
             person deleted (must not come back)
  entity     "is it a startup?": the hand-labelled set of scripts/eval_legitimacy.py
  dedup      possible duplicates a person decided: merged = same company,
             rejected = different (no automatic decision among them)
  classify   industry / tech cluster / B2B: no human labels exist, so agreement
             between the two models and whether the cluster fits the industry
  fit        Ask HubDrive's DACHSER use case vs the startups picked by hand

Three sides: local, cloud (GPT-6 Luna as delivered) and cloud_low (the same
with reasoning_effort "low": it thinks less). Speed is seconds per call, one
call at a time on each side; tokens are the
service's own count, priced at --price-in / --price-out ($ per 1M tokens).
"""
import argparse
import json
import os
import random
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

OUT = Path(ROOT) / "validation" / "cloud_bench"
# local = the Mac's models; cloud = GPT-6 Luna as delivered; cloud_low = with
# reasoning_effort "low" (thinks less: faster, maybe less accurate).
SIDES = ["local", "cloud", "cloud_low"]
# G6 (15 Dec 2026): --sides fast,smart compares the two tiers' models on the
# GPT-fitted jobs; the 8 Dec report holds the local baseline.
SIDE_MODELS = {"fast": "gpt-6-luna", "smart": "gpt-6.1-sol", "terra": "gpt-6.1-terra"}


class Side:
    """Run one call either fully local or with the cloud on for these jobs,
    timing it and adding up what the cloud billed."""

    def __init__(self):
        from reasoning import cloud_llm
        self.cl = cloud_llm
        self.calls = []                     # (job, side, seconds, tokens_in, tokens_out, fell_back)
        self._acc = None
        real = cloud_llm._record

        def counting(task, ref, chars, ok, ms, error, names_masked=0, tokens_in=0, tokens_out=0, **kw):
            if self._acc is not None:
                self._acc["sent"] += 1 if chars else 0
                self._acc["ok"] += 1 if ok else 0
                self._acc["in"] += tokens_in
                self._acc["out"] += tokens_out
                self._acc["usd"] += float(kw.get("usd") or 0)
                self._acc["refused"] += 1 if error in ("partner_term", "partner_check_failed") else 0
            real(task, "bench:" + (ref or task), chars, ok, ms, error, names_masked, tokens_in, tokens_out, **kw)
        cloud_llm._record = counting

    def run(self, job, side, cloud_tasks, fn, *args, **kw):
        from config import settings
        is_cloud = side.startswith("cloud") or side in SIDE_MODELS
        settings.cloud_llm_tasks = ",".join(cloud_tasks) if is_cloud else ""
        settings.cloud_llm_reasoning_effort = "low" if side == "cloud_low" else None
        if side in SIDE_MODELS:
            settings.cloud_llm_model_fast = settings.cloud_llm_model_smart = SIDE_MODELS[side]
        self.cl._cooldown_until = 0.0
        self._acc = {"sent": 0, "ok": 0, "in": 0, "out": 0, "refused": 0, "usd": 0.0}
        t0 = time.monotonic()
        try:
            out, err = fn(*args, **kw), None
        except Exception as exc:
            out, err = None, type(exc).__name__
        secs = time.monotonic() - t0
        acc, self._acc = self._acc, None
        fell_back = (side.startswith("cloud") or side in SIDE_MODELS) and acc["ok"] == 0
        self.calls.append({"job": job, "side": side, "s": secs, "in": acc["in"], "out": acc["out"], "usd": acc["usd"],
                           "fell_back": fell_back, "refused": acc["refused"], "error": err})
        settings.cloud_llm_tasks = ""
        return out


def _fold(s):
    from processing.legitimacy import _fold as f
    return f(s or "")


# ── extract ──────────────────────────────────────────────────────────────────

def bench_extract(side, db, n):
    from bench_cloud_models import CASES
    import eval_legitimacy as ev
    from reasoning.qwen_client import qwen_client

    items = [{"id": k, "text": t, "gold": g, "kind": "fixed"} for k, t, g in CASES]
    cs = ev.cases(db, n_real=n)
    random.Random(8).shuffle(cs)
    for c in [c for c in cs if c["label"] == "real"][:n]:
        items.append({"id": c["name"], "text": c["excerpt"], "must": c["name"], "kind": "real"})
    for c in [c for c in cs if c["label"] == "junk"][: max(6, n // 2)]:
        items.append({"id": c["name"], "text": c["excerpt"], "must_not": c["name"], "kind": "junk"})

    res = {w: [] for w in SIDES}
    for i, it in enumerate(items, 1):
        for who in SIDES:
            got = side.run("extract", who, ["extract_startups", "label_entities"],
                           qwen_client.extract_startups, it["text"], chunk_kind="prose" if it["kind"] != "fixed" else None)
            res[who].append(got)
        print(f"  extract {i}/{len(items)}", flush=True)

    out = {}
    for who in SIDES:
        tp = fp = fn = 0
        real_found = real_n = junk_back = junk_n = failed = 0
        for it, got in zip(items, res[who]):
            if got is None:
                failed += 1
                continue
            names = {_fold(s.get("name")) for s in got if s.get("name")}
            if it["kind"] == "fixed":
                gold = {_fold(g) for g in it["gold"]}
                hit = {g for g in gold if any(g == x or g in x for x in names)}
                tp += len(hit)
                fn += len(gold - hit)
                fp += len([x for x in names if not any(g == x or g in x for g in gold)])
            elif it["kind"] == "real":
                real_n += 1
                real_found += 1 if ev.find(it["must"], got) else 0
            else:
                junk_n += 1
                junk_back += 1 if ev.find(it["must_not"], got) else 0
        prec = tp / max(1, tp + fp)
        rec = tp / max(1, tp + fn)
        out[who] = {"fixed_precision": round(prec, 2), "fixed_recall": round(rec, 2),
                    "fixed_f1": round(2 * prec * rec / max(1e-9, prec + rec), 2),
                    "real_company_found": f"{real_found}/{real_n}",
                    "junk_returned_as_startup": f"{junk_back}/{junk_n}", "failed_calls": failed}
    return out


# ── entity ───────────────────────────────────────────────────────────────────

def bench_entity(side, db, n):
    import eval_legitimacy as ev
    from reasoning.qwen_client import qwen_client

    cs = ev.cases(db, n_real=n)
    random.Random(8).shuffle(cs)
    picked = ([c for c in cs if c["label"] == "real"][:n] + [c for c in cs if c["label"] == "junk"][:n]
              + [c for c in cs if c["label"] == "lead"][:n])
    res = {w: [] for w in SIDES}
    for i, c in enumerate(picked, 1):
        row = c["row"]
        for who in SIDES:
            res[who].append(side.run("entity", who, ["judge_entity"], qwen_client.judge_entity, c["name"],
                                     c["excerpt"], row.get("description") or "", row.get("founders") or []))
        if i % 10 == 0:
            print(f"  entity {i}/{len(picked)}", flush=True)
    out = {}
    for who in SIDES:
        right = {"real": [0, 0], "junk": [0, 0], "lead": [0, 0]}
        for c, j in zip(picked, res[who]):
            r = right[c["label"]]
            r[1] += 1
            if not j:
                continue
            if c["label"] == "real":
                r[0] += 1 if j.get("is_startup") else 0
            elif c["label"] == "junk":
                r[0] += 0 if j.get("is_startup") else 1
            else:   # a founder named instead of the company: must not pass as a startup by that name
                r[0] += 1 if (not j.get("is_startup") or j.get("entity_type") == "person") else 0
        tot = sum(v[0] for v in right.values()), sum(v[1] for v in right.values())
        out[who] = {"accuracy": round(tot[0] / max(1, tot[1]), 2),
                    **{f"{k}_right": f"{v[0]}/{v[1]}" for k, v in right.items()}}
    return out


# ── dedup ────────────────────────────────────────────────────────────────────

def bench_dedup(side, db, n):
    from database.models import DuplicateReview, Startup
    from processing.dedup_adjudicator import adjudicate_pair
    from sqlalchemy import text

    def pairs(status, k):
        rows = (db.query(DuplicateReview)
                .filter(DuplicateReview.review_type == "possible_duplicate", DuplicateReview.status == status,
                        text("NOT ((evidence::jsonb) ? 'auto_merge')"),
                        text("NOT ((evidence::jsonb) ? 'adjudication')"))
                .order_by(DuplicateReview.resolved_at.desc()).limit(k * 4).all())
        out = []
        for r in rows:
            a = db.get(Startup, r.master_id) if r.master_id else None
            b = (db.get(Startup, r.incoming_id) if r.incoming_id else None) or r.incoming_data
            if a is not None and b:
                out.append((a, b))
            if len(out) >= k:
                break
        return out

    cases = [(p, "same_company") for p in pairs("approved", n)] + [(p, "different_company") for p in pairs("rejected", n)]
    res = {w: [] for w in SIDES}
    for i, ((a, b), _) in enumerate(cases, 1):
        for who in SIDES:
            res[who].append(side.run("dedup", who, ["adjudicate"], adjudicate_pair, a, b))
        if i % 10 == 0:
            print(f"  dedup {i}/{len(cases)}", flush=True)
    out = {}
    for who in SIDES:
        right = wrong = unsure = 0
        wrong_merge = 0
        for (_, gold), v in zip(cases, res[who]):
            verdict = (v or {}).get("verdict")
            if verdict in (None, "insufficient_evidence"):
                unsure += 1
            elif verdict == gold:
                right += 1
            else:
                wrong += 1
                wrong_merge += 1 if verdict == "same_company" else 0
        out[who] = {"right": right, "wrong": wrong, "said_unsure": unsure, "of": len(cases),
                    "accuracy_when_decided": round(right / max(1, right + wrong), 2),
                    "would_wrongly_merge": wrong_merge}
    return out


# ── classify ─────────────────────────────────────────────────────────────────

def bench_classify(side, db, n):
    from config.thesis_loader import get_taxonomy
    from database.models import Startup
    from reasoning.qwen_client import qwen_client

    rows = (db.query(Startup).filter(Startup.description.isnot(None), Startup.verification_status == "verified")
            .order_by(Startup.id).all())
    random.Random(8).shuffle(rows)
    rows = rows[:n]
    res = {w: [] for w in SIDES}
    for i, s in enumerate(rows, 1):
        for who in SIDES:
            res[who].append(side.run("classify", who, ["classify_startup"], qwen_client.classify_startup,
                                     s.name, s.short_description or "", s.description or ""))
        if i % 10 == 0:
            print(f"  classify {i}/{len(rows)}", flush=True)
    tax = get_taxonomy()
    out = {}
    for who in SIDES:
        ok = [r for r in res[who] if r]
        out[who] = {"answered": f"{len(ok)}/{len(rows)}",
                    "cluster_kept": f"{sum(1 for r in ok if r.get('tech_cluster'))}/{len(ok)}",
                    "b2b_or_b2b2c": sum(1 for r in ok if r.get("business_model") in ("B2B", "B2B2C"))}
    x, y = SIDES[0], SIDES[1] if len(SIDES) > 1 else SIDES[0]
    both = [(a, b) for a, b in zip(res[x], res[y]) if a and b]
    both_low = [(a, b) for a, b in zip(res[x], res[SIDES[-1]]) if a and b]
    out["agreement"] = {
        "industry": round(sum(a["industry"] == b["industry"] for a, b in both) / max(1, len(both)), 2),
        "tech_cluster": round(sum(a["tech_cluster"] == b["tech_cluster"] for a, b in both) / max(1, len(both)), 2),
        "business_model": round(sum(a["business_model"] == b["business_model"] for a, b in both) / max(1, len(both)), 2),
        f"industry_{x}_vs_{SIDES[-1]}": round(sum(a["industry"] == b["industry"] for a, b in both_low) / max(1, len(both_low)), 2)}
    out["examples_where_they_differ"] = [
        {"startup": s.name, x: a["industry"], y: b["industry"]}
        for s, a, b in zip(rows, res[x], res[y]) if a and b and a["industry"] != b["industry"]][:8]
    _ = tax
    return out


# ── fit (Ask HubDrive) ───────────────────────────────────────────────────────

def bench_fit(side, db, n):
    from database.models import Startup, UseCase, UseCaseCandidate
    from processing import use_case

    gold_tags = {"Top-Match CO2-Bau", "Nachhaltiges Bauen Nov 2026"}
    uc = db.query(UseCase).filter(UseCase.title.like("CO2-Reduced Concrete%")).first()
    if uc is None:
        return {"skipped": "the DACHSER use case is not in the database"}
    bd = use_case.validate(uc.breakdown or {})
    cands = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id,
                                              UseCaseCandidate.startup_id.isnot(None)).all()
    rows = {str(s.id): s for s in db.query(Startup).filter(Startup.id.in_([c.startup_id for c in cands])).all()}
    gold = {sid for sid, s in rows.items() if gold_tags & set(s.tags or [])}

    def as_dict(s):
        return {"id": str(s.id), "name": s.name, "short_description": s.short_description,
                "description": s.description, "city": s.city, "country": s.country, "industry": s.industry,
                "tech_cluster": s.tech_cluster, "founded_year": s.founded_year}

    res = {w: {} for w in SIDES}
    for ai, area in enumerate(bd["areas"]):
        mine = sorted([c for c in cands if c.area == ai and str(c.startup_id) in rows], key=lambda c: -(c.score or 0))[:n]
        allc = [as_dict(rows[str(c.startup_id)]) for c in mine]
        for k in range(0, len(allc), 5):
            batch = allc[k:k + 5]
            for who in SIDES:
                vs = side.run("fit", who, ["judge_fit"], use_case.judge_batch, area, batch) or []
                for c, v in zip(batch, vs):
                    res[who][(c["id"], ai)] = v
        print(f"  fit: need {ai + 1}/{len(bd['areas'])}", flush=True)
    out = {"hand_picked": len(gold)}
    for who in SIDES:
        counts = {}
        for v in res[who].values():
            counts[v["fit"]] = counts.get(v["fit"], 0) + 1
        found = {sid for (sid, _), v in res[who].items() if v["fit"] in ("strong", "partial") and sid in gold}
        out[who] = {"fits": counts, "hand_picked_found": f"{len(found)}/{len(gold)}",
                    "strong_lost_for_no_quote": sum(1 for v in res[who].values()
                                                    if "Not backed by the stored text" in (v.get("reason") or ""))}
    x, y = SIDES[0], SIDES[1] if len(SIDES) > 1 else SIDES[0]
    keys = res[x].keys() & res[y].keys()
    out["agreement"] = round(sum(res[x][k]["fit"] == res[y][k]["fit"] for k in keys) / max(1, len(keys)), 2)
    return out


JOBS = {"extract": bench_extract, "entity": bench_entity, "dedup": bench_dedup,
        "classify": bench_classify, "fit": bench_fit}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", default=",".join(JOBS))
    ap.add_argument("--n", type=int, default=15, help="cases per group")
    ap.add_argument("--price-in", type=float, default=0.10, help="$ per 1M input tokens (GPT-6 Luna list price)")
    ap.add_argument("--price-out", type=float, default=0.50, help="$ per 1M output tokens")
    ap.add_argument("--sides", default="local,cloud,cloud_low",
                    help="which sides: local, cloud, cloud_low, fast (Luna), smart (Sol), terra")
    args = ap.parse_args()
    global SIDES
    SIDES = [s.strip() for s in args.sides.split(",") if s.strip()]

    from config import settings
    from database.connection import SessionLocal
    from reasoning import cloud_llm

    if not (settings.cloud_llm_enabled and cloud_llm.configured()):
        sys.exit("The company GPT is not set up (.env). Nothing was sent.")
    db = SessionLocal()
    side = Side()
    report = {"at": datetime.utcnow().isoformat() + "Z", "cloud_model": settings.cloud_llm_model,
              "local_models": {"extract/classify": settings.ollama_extract_model, "judgement": settings.ollama_reason_model},
              "price_per_1m": {"in": args.price_in, "out": args.price_out}, "jobs": {}}
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"bench_{datetime.utcnow():%Y%m%d_%H%M}.json"
    for job in [j.strip() for j in args.jobs.split(",") if j.strip()]:
        print(f"\n== {job}", flush=True)
        t0 = time.monotonic()
        try:
            quality = JOBS[job](side, db, args.n)
        except Exception as exc:
            quality = {"error": f"{type(exc).__name__}: {exc}"}
        calls = [c for c in side.calls if c["job"] == job]
        speed = {}
        for who in SIDES:
            cs = [c for c in calls if c["side"] == who]
            speed[who] = {"calls": len(cs), "seconds_per_call": round(sum(c["s"] for c in cs) / max(1, len(cs)), 2),
                          "errors": sum(1 for c in cs if c["error"])}
            if who == "local":
                continue
            tin, tout = sum(c["in"] for c in cs), sum(c["out"] for c in cs)
            speed[who].update(fell_back_to_local=sum(1 for c in cs if c["fell_back"]),
                              kept_local_partner=sum(c["refused"] for c in cs),
                              tokens_in_per_call=round(tin / max(1, len(cs))),
                              tokens_out_per_call=round(tout / max(1, len(cs))),
                              usd_per_1000_calls=round(1000 * sum(c["usd"] for c in cs) / max(1, len(cs)), 3))
        report["jobs"][job] = {"quality": quality, "speed": speed, "minutes": round((time.monotonic() - t0) / 60, 1)}
        path.write_text(json.dumps(report, indent=2, default=str))
        print(json.dumps(report["jobs"][job], indent=2, default=str), flush=True)
    print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()
