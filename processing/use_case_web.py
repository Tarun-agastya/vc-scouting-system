"""
Ask HubDrive U2: "Look further on the web" for one need, when our own
database has too little. Never automatic, and never with the pasted text.

  plan(use_case_id, area)   the local model writes 3-5 queries from the need's
                            title, summary and keywords only; query_guard
                            checks each one. Stored on use_cases.web so the
                            page shows the exact queries before anything is
                            sent. Blocked ones are shown struck through.
  search(use_case_id, area, paid)
                            sends the allowed queries — free search (our own
                            SearXNG, then DuckDuckGo) unless the person clicked
                            the paid button — reads the best result pages on
                            this Mac, pulls the startups out with the local
                            extraction model, applies the request's rules,
                            checks which are already in HubDrive, and judges
                            each fit like the database search does.

Every query that is sent is recorded as a candidate_events row (the query, the
service, who, when): what left the Mac is always on record. Nothing is added
to the startups table here; "Add to HubDrive" on a web find is a separate
click (api/routes/usecases.py).
"""
import asyncio
import logging
import re
from collections import Counter
from datetime import datetime
from typing import Callable
from urllib.parse import urlparse

from processing import actor

logger = logging.getLogger(__name__)

FREE_LABEL = "free search (our own SearXNG, then DuckDuckGo)"
PAID_LABEL = "paid search (Exa / Tavily / Serper, US)"
CHUNK_CHARS = 3500
# Result pages that are never startup lists, or that need a login to read.
_SKIP_DOMAINS = {"linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "youtube.com",
                 "tiktok.com", "pinterest.com", "reddit.com", "amazon.com", "amazon.de", "wikipedia.org"}
_TLD_COUNTRY = {"de": "Germany", "at": "Austria", "ch": "Switzerland"}


def _now():
    return datetime.utcnow().isoformat(timespec="seconds")


def private_terms(uc) -> list:
    terms = list((uc.breakdown or {}).get("private_terms") or [])
    if uc.partner:
        terms.append(uc.partner)
    return terms


def set_queries(uc, ai: int, queries: list, **extra) -> dict:
    """Guard the queries and store them for need `ai`. Also what an edit from
    the page goes through, so an edited query is checked again."""
    from processing.query_guard import guard_all

    web = dict(uc.web or {})
    entry = {**(web.get(str(ai)) or {}), **extra,
             "queries": guard_all(queries, private_terms(uc))}
    web[str(ai)] = entry
    uc.web = web
    return entry


# ── 1. Write the queries (job use_case_web_plan) ─────────────────────────────

async def plan(use_case_id: str, ai: int) -> dict:
    from database.connection import SessionLocal
    from database.models import UseCase
    from processing.use_case import _event, _gpu, validate
    from reasoning.qwen_client import qwen_client

    db = SessionLocal()
    try:
        uc = db.get(UseCase, use_case_id)
        if uc is None:
            return {"skipped": "deleted"}
        bd = validate(uc.breakdown or {})
        if not 0 <= ai < len(bd["areas"]):
            return {"skipped": "no such need"}
        area = bd["areas"][ai]
        queries = await _gpu(qwen_client.write_search_queries, area["title"], area["summary"],
                             area["keywords"], bd["criteria"]["region"], tasks=("write_search_queries",))
        entry = set_queries(uc, ai, queries, area_title=area["title"], planned_at=_now(),
                            planned_by=actor.who_or_automatic(), status="planned", error=None)
        _event(db, uc.id, "web_planned", {"area": area["title"], "queries": len(entry["queries"]),
                                          "blocked": sum(1 for q in entry["queries"] if not q["ok"])})
        db.commit()
        return {"queries": len(entry["queries"])}
    finally:
        db.close()


# ── 2. Search, read, extract, judge (job use_case_web) ───────────────────────

def _chunks(text: str) -> list:
    """Page text in pieces the extraction model reads well, cut at sentences."""
    out, cur = [], ""
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if len(cur) + len(sent) > CHUNK_CHARS and cur:
            out.append(cur)
            cur = ""
        cur = f"{cur} {sent}".strip()
    if cur:
        out.append(cur)
    return out


def _skip(url: str) -> bool:
    from processing.page_fetch import registrable
    host = urlparse(url).netloc.lower()
    return not host or registrable(host) in _SKIP_DOMAINS or url.lower().endswith(".pdf")


def _country(rec: dict) -> str:
    """The stated country, else the country of the startup's own .de/.at/.ch
    website — a deterministic hint the DACH rule can use."""
    if rec.get("country"):
        return rec["country"]
    host = urlparse(rec.get("website") or "").netloc or (rec.get("website") or "")
    return _TLD_COUNTRY.get(host.lower().rstrip("/").rsplit(".", 1)[-1], "") if host else ""


def find_existing(db, name: str, website: str):
    """The HubDrive record with this name or this website's domain, or None."""
    from database.models import Startup
    from processing.deduplicator import normalize_company_name
    from processing.page_fetch import registrable

    norm = normalize_company_name(name or "")
    if norm:
        row = db.query(Startup.id, Startup.name).filter(Startup.normalized_name == norm).first()
        if row:
            return row
    host = urlparse(website if "//" in (website or "") else f"https://{website}").netloc if website else ""
    if host:
        dom = registrable(host)
        if dom and "." in dom:
            row = (db.query(Startup.id, Startup.name)
                   .filter(Startup.website.ilike(f"%{dom}%")).first())
            if row:
                return row
    return None


def _web_search(q: str, paid: bool) -> list:
    from ingestion.web_search import FREE_PROVIDERS, search
    return search(q, max_results=8, providers=None if paid else FREE_PROVIDERS)


def _read_and_extract(url: str, page_chars: int) -> list:
    """Startups on one result page, each with the page it came from."""
    from processing.page_fetch import fetch
    from reasoning.qwen_client import qwen_client

    page = fetch(url)
    if not page["ok"] or len(page["text"]) < 200:
        return []
    found = []
    for chunk in _chunks(page["text"][:page_chars])[:3]:
        try:
            found += [dict(s, _page=url) for s in qwen_client.extract_startups(chunk, chunk_kind="prose")]
        except Exception as exc:
            logger.warning(f"[UseCaseWeb] extraction failed on one chunk: {type(exc).__name__}")
    return found


async def search(use_case_id: str, ai: int, paid: bool = False,
                 progress: Callable[[dict], None] = lambda p: None,
                 cancelled: Callable[[], bool] = lambda: False) -> dict:
    from config import settings
    from database.connection import SessionLocal
    from database.models import UseCase, UseCaseCandidate
    from processing import legitimacy
    from processing.query_guard import check
    from processing.startup_search import fold
    from processing.use_case import _event, _gpu, _passes, judge_batch, validate

    loop = asyncio.get_event_loop()
    db = SessionLocal()
    try:
        uc = db.get(UseCase, use_case_id)
        if uc is None:
            return {"skipped": "deleted"}
        bd = validate(uc.breakdown or {})
        entry = (uc.web or {}).get(str(ai)) or {}
        if not 0 <= ai < len(bd["areas"]) or not entry.get("queries"):
            return {"skipped": "no queries"}
        area, crit = bd["areas"][ai], bd["criteria"]
        terms = private_terms(uc)
        set_queries(uc, ai, [q["q"] for q in entry["queries"]], status="searching", error=None)
        db.commit()

        # Queries: checked again at the moment of sending, whatever the page said.
        urls, sent = Counter(), 0
        for q in [q["q"] for q in (uc.web or {})[str(ai)]["queries"] if q["ok"]]:
            ok, _ = check(q, terms)
            if not ok or cancelled():
                continue
            results = await loop.run_in_executor(None, _web_search, q, paid)
            sent += 1
            _event(db, uc.id, "web_query", {"area": area["title"], "query": q,
                                            "service": PAID_LABEL if paid else FREE_LABEL,
                                            "results": len(results)})
            db.commit()
            for rank, r in enumerate(results):
                if r.get("url") and not _skip(r["url"]):
                    urls[r["url"]] += 10 - rank       # pages several queries agree on first
            progress({"step": "searching", "queries_sent": sent})

        pages = [u for u, _ in urls.most_common(settings.usecase_web_pages)]
        raw = []
        for i, url in enumerate(pages):
            if cancelled():
                break
            progress({"step": "reading", "page": i + 1, "pages": len(pages), "queries_sent": sent})
            raw += await _gpu(_read_and_extract, url, settings.usecase_web_page_chars,
                              tasks=("extract_startups", "label_entities"))

        # Rules, "is it a startup?", already in HubDrive, already found.
        have = {fold(c.name or "") for c in db.query(UseCaseCandidate).filter(
            UseCaseCandidate.use_case_id == uc.id, UseCaseCandidate.area == ai).all()}
        cands, left_out, seen = [], Counter(), set()
        for s in raw:
            name = " ".join((s.get("name") or "").split())
            key = fold(name)
            if len(key) < 2 or key in seen or key in have:
                continue
            seen.add(key)
            verdict = legitimacy.assess(s, s.get("_source_excerpt"))
            if verdict["verdict"] == "reject":
                left_out["not a startup"] += 1
                continue
            try:
                year = int(s.get("founded_year") or 0) or None
            except (TypeError, ValueError):
                year = None
            s["founded_year"] = year
            row = {"country": _country(s), "city": s.get("city"), "founded_year": year,
                   "funding_stage": s.get("funding_stage")}
            why = _passes(row, crit)
            if why:
                left_out[why] += 1
                continue
            existing = find_existing(db, name, s.get("website") or "")
            if existing is not None and fold(existing.name) in have:
                continue
            cands.append({
                "id": str(existing.id) if existing else None, "name": existing.name if existing else name,
                "short_description": s.get("one_liner"), "description": s.get("description"),
                "city": s.get("city"), "country": row["country"], "industry": s.get("industry"),
                "tech_cluster": s.get("tech_cluster"), "founded_year": s.get("founded_year"),
                "website": s.get("website"), "page": s["_page"], "funding_stage": s.get("funding_stage"),
            })

        verdicts, step = [], settings.usecase_judge_batch
        for k in range(0, len(cands), step):
            if cancelled():
                break
            progress({"step": "judging", "judged": k, "total": len(cands), "queries_sent": sent})
            batch = cands[k:k + step]
            try:
                verdicts += await _gpu(judge_batch, area, batch, tasks=("judge_fit",))
            except Exception as exc:
                logger.warning(f"[UseCaseWeb] judging failed for one batch: {type(exc).__name__}")
                verdicts += [{"fit": "unjudged", "reason": "The model could not be reached for this one.",
                              "quote": "", "grounded": False, "usp_line": ""} for _ in batch]

        who, counts = actor.who_or_automatic(), Counter()
        for c, v in zip(cands, verdicts):
            counts[v["fit"]] += 1
            db.add(UseCaseCandidate(
                use_case_id=uc.id, area=ai, area_title=area["title"], startup_id=c["id"], name=c["name"],
                web_url=c["website"], source_url=c["page"], origin="web", fit=v["fit"], reason=v["reason"],
                quote=v["quote"], grounded=v["grounded"], usp_line=v["usp_line"],
                usp_line_de=v.get("usp_line_de") or "", score=None, signals=[],
                stage="found", changed_by=who,
                web_data={k: c[k] for k in ("name", "short_description", "description", "city", "country",
                                            "industry", "tech_cluster", "founded_year", "website",
                                            "funding_stage")}))
        set_queries(uc, ai, [q["q"] for q in (uc.web or {})[str(ai)]["queries"]], status="done",
                    searched_at=_now(), searched_by=who, paid=paid, pages=len(pages),
                    found=len(cands), left_out=dict(left_out))
        _event(db, uc.id, "web_searched", {"area": area["title"], "queries_sent": sent, "pages": len(pages),
                                           "found": len(cands), "counts": dict(counts),
                                           "left_out": dict(left_out), "paid": paid})
        db.commit()
        return {"queries_sent": sent, "pages": len(pages), "found": len(cands), "counts": dict(counts)}
    except Exception as exc:
        db.rollback()
        uc = db.get(UseCase, use_case_id)
        if uc is not None and (uc.web or {}).get(str(ai)):
            set_queries(uc, ai, [q["q"] for q in uc.web[str(ai)]["queries"]], status="failed",
                        error=f"Web search failed: {type(exc).__name__}")
            db.commit()
        raise
    finally:
        db.close()


def add_to_hubdrive(db, cand) -> tuple:
    """A web find → a HubDrive record through the normal write path (the same
    checks as any source), tagged with the use case. (record_id, status)."""
    from processing.storage import upsert_startup

    data = dict(cand.web_data or {})
    payload = {"name": data.get("name") or cand.name, "website": data.get("website") or cand.web_url,
               "one_liner": data.get("short_description"), "description": data.get("description"),
               "city": data.get("city"), "country": data.get("country"), "industry": data.get("industry"),
               "tech_cluster": data.get("tech_cluster"), "founded_year": data.get("founded_year"),
               "funding_stage": data.get("funding_stage"),
               "_source_excerpt": " ".join(x for x in (data.get("short_description"), data.get("description")) if x)}
    return upsert_startup(payload, source="ask_hubdrive", source_url=cand.source_url or payload["website"] or "")
