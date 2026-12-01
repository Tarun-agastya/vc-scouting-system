"""
Local model vs the cloud model (GPT-6 Luna) on the same Ask HubDrive judging,
scored against the startups a person picked by hand. Read-only: it changes no
startup and no use case; the only thing written is the cloud call record
(reasoning/cloud_llm.py) and a report file.

    python3 scripts/bench_cloud_vs_local.py --use-case <id>
    python3 scripts/bench_cloud_vs_local.py --use-case <id> --limit 20 \
        --gold-tag "Top-Match CO2-Bau" --gold-tag "Nachhaltiges Bauen Nov 2026"

Refuses to run unless cloud_llm_enabled is on and the service is set up — the
benchmark sends the needs' summaries and the stored public descriptions to
the cloud, which is exactly what has to be approved first. A task is listed
in cloud_llm_tasks only after it wins here.

Reported per model: strong / partial / weak / no, how many of the hand-picked
startups it marked strong or partial, how many "strong" fits lost their
quote check (and were shown as partial), and seconds per batch; plus how often
the two models agree.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_GOLD = ["Top-Match CO2-Bau", "Nachhaltiges Bauen Nov 2026"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--use-case", required=True)
    ap.add_argument("--limit", type=int, default=20, help="candidates per need")
    ap.add_argument("--gold-tag", action="append", default=None)
    args = ap.parse_args()

    from config import settings
    from database.connection import SessionLocal
    from database.models import Startup, UseCase, UseCaseCandidate
    from processing import use_case
    from reasoning import cloud_llm
    from reasoning.prompts import SYSTEM_USE_CASE, USE_CASE_FIT_PROMPT
    from reasoning.qwen_client import _USE_CASE_FIT_SCHEMA, qwen_client

    if not (settings.cloud_llm_enabled and cloud_llm.configured()):
        sys.exit("The cloud model is switched off or not set up (cloud_llm_enabled, cloud_llm_base_url, "
                 "cloud_llm_api_key). Nothing was sent.")
    gold_tags = set(args.gold_tag or DEFAULT_GOLD)

    db = SessionLocal()
    uc = db.get(UseCase, args.use_case)
    if uc is None:
        sys.exit("No such use case.")
    bd = use_case.validate(uc.breakdown or {})
    cands = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id,
                                              UseCaseCandidate.startup_id.isnot(None)).all()
    rows = {str(s.id): s for s in db.query(Startup).filter(Startup.id.in_([c.startup_id for c in cands])).all()}
    gold = {sid for sid, s in rows.items() if gold_tags & set(s.tags or [])}

    def as_dict(s):
        return {"id": str(s.id), "name": s.name, "short_description": s.short_description,
                "description": s.description, "city": s.city, "country": s.country, "industry": s.industry,
                "tech_cluster": s.tech_cluster, "founded_year": s.founded_year}

    results = {"local": {}, "cloud": {}}
    timing = {"local": [], "cloud": []}
    for ai, area in enumerate(bd["areas"]):
        mine = sorted([c for c in cands if c.area == ai and str(c.startup_id) in rows],
                      key=lambda c: -(c.score or 0))[:args.limit]
        batch_all = [as_dict(rows[str(c.startup_id)]) for c in mine]
        for k in range(0, len(batch_all), 5):
            batch = batch_all[k:k + 5]
            todo = [i for i, c in enumerate(batch) if use_case._stored_text(c).strip()]
            listing = "\n\n".join(f"[{n + 1}] {batch[i]['name']}\n{use_case._judge_text(batch[i])}"
                                  for n, i in enumerate(todo))
            prompt = USE_CASE_FIT_PROMPT.format(title=area["title"], summary=area["summary"], startups=listing)
            for who in ("local", "cloud"):
                t0 = time.monotonic()
                try:
                    if who == "local":
                        out = qwen_client._structured(prompt, _USE_CASE_FIT_SCHEMA, 420 * max(1, len(todo)), "Bench")
                    else:
                        out = cloud_llm.chat_json("judge_fit", SYSTEM_USE_CASE, prompt, _USE_CASE_FIT_SCHEMA,
                                                  max_tokens=420 * max(1, len(todo)), ref=f"bench:{uc.id}",
                                                  benchmark=True)
                except Exception as exc:
                    print(f"  {who} failed on a batch: {type(exc).__name__}")
                    out = {}
                timing[who].append(time.monotonic() - t0)
                answers = {}
                for j in out.get("judgements") or []:
                    try:
                        n = int(j.get("n")) - 1
                    except (TypeError, ValueError):
                        continue
                    if 0 <= n < len(todo):
                        answers[todo[n]] = j
                for i, c in enumerate(batch):
                    raw = answers.get(i)
                    v = use_case.apply_judgement(c, raw)
                    v["downgraded"] = bool(raw and raw.get("fit") == "strong" and v["fit"] == "partial")
                    results[who][(c["id"], ai)] = v
            print(f"{area['title'][:50]}: {min(k + 5, len(batch_all))}/{len(batch_all)}")

    report = {"use_case": str(uc.id), "at": datetime.utcnow().isoformat(), "gold": len(gold),
              "cloud_model": settings.cloud_llm_model, "local_model": settings.ollama_reason_model, "models": {}}
    for who, res in results.items():
        counts = {}
        for v in res.values():
            counts[v["fit"]] = counts.get(v["fit"], 0) + 1
        found = {sid for (sid, _), v in res.items() if v["fit"] in ("strong", "partial") and sid in gold}
        report["models"][who] = {
            "counts": counts, "gold_found": len(found),
            "strong_downgraded_no_quote": sum(1 for v in res.values() if v["downgraded"]),
            "seconds_per_batch": round(sum(timing[who]) / max(1, len(timing[who])), 1)}
    keys = results["local"].keys() & results["cloud"].keys()
    report["agreement"] = round(sum(results["local"][k]["fit"] == results["cloud"][k]["fit"] for k in keys)
                                / max(1, len(keys)), 3)
    out_dir = Path("validation/cloud_bench")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"judge_fit_{datetime.utcnow():%Y%m%d_%H%M}.json"
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()
