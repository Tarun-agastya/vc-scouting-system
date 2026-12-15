"""
Ask HubDrive (Nov 2026, owner): paste a partner's email or a short prompt,
get the startups in our own database that fit each of its needs.

  breakdown(text)        the local reasoning model splits the request into
                         needs ("areas") and rules ("criteria"), and lists the
                         names in it that must stay private. The only step
                         that ever sees the pasted text.
  search_db(breakdown)   no model: the region rule first, then each need is
                         ranked like a theme (processing/thesis_matcher) —
                         meaning of the stored description + industry, tech
                         cluster and keyword boosts. Top N per need.
  judge_area(area, ...)  the model judges each candidate strong / partial /
                         weak / no from its stored text, and must quote the
                         words that decided it. A "strong" whose quote is not
                         in the stored text becomes "partial": a match we
                         can't back up is never shown as strong.

Rules the owner set that this enforces:
  - Region DACH unless the request asks otherwise (use-case shortlists are
    DE/AT/CH only, 12 Nov 2026). A startup with no known country can't be
    confirmed as DACH, so it's left out — and counted, so nothing is hidden.
  - Nothing here touches the web, and nothing is sent anywhere. The web step
    (U2) comes later, only on a click, and never gets the pasted text.
  - Nothing is added to or changed in the startups table.

analyse() and understand() are what the worker runs (job kinds
use_case_breakdown and use_case_analyse); the API only queues them.
"""
import asyncio
import hashlib
import logging
import re
from datetime import datetime
from typing import Callable, Optional

from processing import actor

logger = logging.getLogger(__name__)

FITS = ("strong", "partial", "weak", "no", "unjudged")
_FIT_ORDER = {f: i for i, f in enumerate(FITS)}
MAX_AREAS = 5
_COUNTRY = {"germany": "germany", "deutschland": "germany", "de": "germany",
            "austria": "austria", "osterreich": "austria", "at": "austria",
            "switzerland": "switzerland", "schweiz": "switzerland", "suisse": "switzerland",
            "svizzera": "switzerland", "ch": "switzerland"}


# ── 1. Understand the request ────────────────────────────────────────────────

def _clean_list(values, limit: int, max_len: int = 60) -> list:
    out, seen = [], set()
    for v in values or []:
        v = " ".join(str(v or "").split())[:max_len]
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out[:limit]


def _canonical_country(value: str) -> Optional[str]:
    from processing.scope import _norm
    v = _norm(value)
    return _COUNTRY.get(v) or (v if v else None)


def validate(raw: dict) -> dict:
    """The model's breakdown, cleaned: known industries and clusters only,
    1-5 needs, a region, sane years. Also what an edited breakdown from the
    dashboard goes through."""
    from config.thesis_loader import get_taxonomy

    tax = get_taxonomy()
    # "Other / Uncategorized" is where unclassified records sit (many of them
    # junk), not a field anyone asks for: as a boost it floated 143 of them to
    # the top of the 1 Dec data-privacy request and pushed real fits out.
    catch_all = "Other / Uncategorized"
    industries = set(tax["industries"]) - {catch_all}
    clusters = set(tax["all_clusters"]) - {catch_all}
    areas = []
    for a in (raw or {}).get("areas") or []:
        title = " ".join(str(a.get("title") or "").split())[:120]
        summary = " ".join(str(a.get("summary") or "").split())[:600]
        if not (title or summary):
            continue
        areas.append({
            "title": title or summary[:60],
            "summary": summary or title,
            "keywords": _clean_list(a.get("keywords"), 16),
            "exclude_keywords": _clean_list(a.get("exclude_keywords"), 8),
            "industries": [i for i in _clean_list(a.get("industries"), 3) if i in industries],
            "tech_clusters": [c for c in _clean_list(a.get("tech_clusters"), 5, 120) if c in clusters],
        })
    crit = (raw or {}).get("criteria") or {}
    region = crit.get("region") if crit.get("region") in ("DACH", "EU", "any") else "DACH"
    countries = []
    for c in crit.get("countries") or []:
        key = _canonical_country(c)
        if key and key not in countries:
            countries.append(key)
    year = crit.get("founded_after") or 0
    try:
        year = int(year)
    except (TypeError, ValueError):
        year = 0
    if not 1990 <= year <= datetime.utcnow().year:
        year = 0
    return {
        "areas": areas[:MAX_AREAS],
        "criteria": {"region": region, "countries": countries, "founded_after": year,
                     "funding_stages": _clean_list(crit.get("funding_stages"), 6, 40),
                     # A third of HubDrive has no stored country. Off by default
                     # (shortlists are DACH-only); the page says how many that
                     # leaves out and lets the person switch it on.
                     "include_unknown_country": bool(crit.get("include_unknown_country"))},
        "private_terms": _clean_list((raw or {}).get("private_terms"), 40, 120),
    }


def breakdown(text: str, partner: Optional[str] = None, no_partner: bool = False) -> dict:
    """The pasted request → validated needs and rules. One model call; with
    the company GPT only stripped of partner, companies and people (G3)."""
    from reasoning.qwen_client import qwen_client
    return validate(qwen_client.breakdown_use_case(text, partner=partner, no_partner=no_partner))


def default_title(bd: dict) -> str:
    titles = [a["title"] for a in bd.get("areas") or []]
    return (" · ".join(titles) or "Use case")[:300]


# ── 2. Search our database ───────────────────────────────────────────────────

def _passes(row: dict, crit: dict) -> Optional[str]:
    """None if the startup passes the rules, else why not (for the counts)."""
    from processing.scope import _norm, region

    tier = region(row["country"], row["city"])
    if tier == "unknown" and crit.get("include_unknown_country"):
        pass
    elif crit["countries"]:
        mine = {_canonical_country(p) for p in re.split(r"[,/;&]|\band\b|\bund\b", _norm(row["country"] or ""))}
        if not mine & set(crit["countries"]):
            return "other country" if tier != "unknown" else "no country"
    elif crit["region"] == "DACH" and tier != "dach":
        return "no country" if tier == "unknown" else "outside DACH"
    elif crit["region"] == "EU" and tier not in ("dach", "eu"):
        return "no country" if tier == "unknown" else "outside the EU"
    if crit["founded_after"] and row["founded_year"] and row["founded_year"] < crit["founded_after"]:
        return "too old"
    if crit["funding_stages"] and row["funding_stage"]:
        stage = row["funding_stage"].lower()
        if not any(s.lower() in stage for s in crit["funding_stages"]):
            return "other funding stage"
    return None


def _pool(db, crit: dict):
    """Every startup that passes the rules, as rank() dicts with their stored
    vectors — and how many were left out, by reason."""
    from database.models import Startup
    from vector_db.qdrant_store import qdrant_store

    cols = (Startup.id, Startup.name, Startup.short_description, Startup.description,
            Startup.industry, Startup.tech_cluster, Startup.country, Startup.city,
            Startup.founded_year, Startup.funding_stage, Startup.website, Startup.tags,
            Startup.employee_count)
    pool, left_out = [], {}
    for r in db.query(*cols).all():
        row = dict(zip(("id", "name", "short_description", "description", "industry", "tech_cluster",
                        "country", "city", "founded_year", "funding_stage", "website", "tags",
                        "employee_count"), r))
        row["id"] = str(row["id"])
        why = _passes(row, crit)
        if why:
            left_out[why] = left_out.get(why, 0) + 1
        else:
            pool.append(row)
    vectors = qdrant_store.get_vectors([p["id"] for p in pool]) if pool else {}
    for p in pool:
        p["vector"] = vectors.get(p["id"])
    return pool, left_out


def _area_thesis(area: dict) -> dict:
    # The vector cache in thesis_matcher is keyed by id and checks the summary,
    # so an edited need is re-embedded and an unchanged one is not.
    key = hashlib.sha1(area["summary"].encode()).hexdigest()[:16]
    return {"id": f"usecase:{key}", "summary": area["summary"], "keywords": area["keywords"],
            "exclude_keywords": area["exclude_keywords"], "industries": area["industries"],
            "tech_clusters": area["tech_clusters"]}


def search_db(db, bd: dict, per_area: Optional[int] = None) -> dict:
    """{"areas": [[candidate, ...] per need], "pool": n, "left_out": {...}}.
    Candidates are the best-ranked per need, best first."""
    from config import settings
    from processing.thesis_matcher import rank_against

    per_area = per_area or settings.usecase_candidates_per_area
    pool, left_out = _pool(db, bd["criteria"])
    areas = []
    for area in bd["areas"]:
        ranked = rank_against(_area_thesis(area), pool)
        top = [r for r in ranked if r["relevance_score"] > 0][:per_area]
        for r in top:
            r.pop("vector", None)
        areas.append(top)
    return {"areas": areas, "pool": len(pool), "left_out": left_out}


# ── 3. Judge the fit ─────────────────────────────────────────────────────────

def _stored_text(c: dict) -> str:
    return " ".join(x for x in (c.get("short_description"), c.get("description")) if x)


def _judge_text(c: dict) -> str:
    place = ", ".join(x for x in (c.get("city"), c.get("country")) if x)
    facts = " · ".join(x for x in (place, c.get("industry"), c.get("tech_cluster"),
                                   f"founded {c['founded_year']}" if c.get("founded_year") else "",
                                   f"team {c['employee_count']}" if c.get("employee_count") else "",
                                   c.get("funding_stage") or "") if x)
    return f"{facts}\n{_stored_text(c)[:1100]}"


def grounded(quote: str, text: str) -> bool:
    """The quote really is in the stored text (case, accents and punctuation
    ignored). Short quotes ("concrete") prove nothing, so they don't count."""
    from processing.startup_search import fold
    q = fold(quote)
    return len(q.split()) >= 3 and q in fold(text)


_FIT_PREFIX = re.compile(r"^(strong|partial|weak|no)(\s+fit)?\s*[:\-–—]\s*", re.I)


def apply_judgement(c: dict, j: Optional[dict]) -> dict:
    """One candidate + the model's judgement → what is stored and shown."""
    if not _stored_text(c).strip():
        return {"fit": "unjudged", "reason": "No description stored — could not be judged.",
                "quote": "", "grounded": False, "usp_line": "", "usp_line_de": ""}
    if j is None:
        return {"fit": "unjudged", "reason": "The model gave no judgement for this one.",
                "quote": "", "grounded": False, "usp_line": "", "usp_line_de": ""}
    fit = j.get("fit") if j.get("fit") in FITS else "weak"
    quote = " ".join(str(j.get("quote") or "").split())[:400]
    ok = bool(quote) and grounded(quote, _stored_text(c))
    reason = " ".join(str(j.get("reason") or "").split())[:400]
    # The prompt's examples start "Strong: …"; the page already says "Why strong fit:".
    reason = _FIT_PREFIX.sub("", reason)
    if fit == "strong" and not ok:
        fit = "partial"
        reason = (reason + " " if reason else "") + "(Not backed by the stored text, so not marked strong.)"
    return {"fit": fit, "reason": reason, "quote": quote if ok else "", "grounded": ok,
            "usp_line": "" if fit == "no" else " ".join(str(j.get("usp_line") or "").split())[:200],
            "usp_line_de": "" if fit == "no" else " ".join(str(j.get("usp_line_de") or "").split())[:200]}


def judge_batch(area: dict, batch: list) -> list:
    """The model's judgement for a few candidates of one need, applied."""
    from reasoning.qwen_client import qwen_client

    # Numbered 1..k over what is sent (a startup with no text isn't), mapped
    # back to the batch position by that number — never by answer order.
    todo = [i for i, c in enumerate(batch) if _stored_text(c).strip()]
    answers = {}
    if todo:
        out = qwen_client.judge_fit_batch(area["title"], area["summary"],
                                          [{"n": k + 1, "name": batch[i]["name"], "text": _judge_text(batch[i])}
                                           for k, i in enumerate(todo)])
        for j in out.get("judgements") or []:
            try:
                k = int(j.get("n")) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= k < len(todo):
                answers[todo[k]] = j
    return [apply_judgement(c, answers.get(i)) for i, c in enumerate(batch)]


def sort_key(c: dict):
    return (_FIT_ORDER.get(c.get("fit"), 9), -(c.get("score") or 0))


# ── What the worker runs ─────────────────────────────────────────────────────

def _event(db, uc_id, kind: str, detail: Optional[dict] = None, candidate_id=None):
    from database.models import CandidateEvent
    db.add(CandidateEvent(use_case_id=uc_id, candidate_id=candidate_id, kind=kind,
                          detail=detail or {}, by=actor.who_or_automatic()))


async def _gpu(fn, *args, tasks=()):
    """A model call under the shared GPU lock, off the event loop — taken per
    call, so a sweep or a colleague's search can go in between. `tasks`: the
    model tasks fn makes; when all of them go to the cloud the GPU lock isn't
    needed (processing/gpu_lock.gpu_for). No tasks named = always the lock."""
    from processing.gpu_lock import gpu_for
    from processing.scout_controller import scout_controller
    lock = gpu_for(*tasks) if tasks else scout_controller.gpu_mutex
    async with lock:
        return await asyncio.get_event_loop().run_in_executor(None, fn, *args)


async def understand(use_case_id: str) -> dict:
    """Job use_case_breakdown: read the pasted text, store the needs."""
    from database.connection import SessionLocal
    from database.models import UseCase

    db = SessionLocal()
    try:
        uc = db.get(UseCase, use_case_id)
        if uc is None:
            return {"skipped": "deleted"}
        try:
            bd = await _gpu(breakdown, uc.raw_text or "", uc.partner, bool(uc.no_partner))
        except Exception as exc:
            uc.status, uc.error = "failed", f"Could not read the request: {type(exc).__name__}"
            db.commit()
            raise
        if not bd["areas"]:
            uc.status, uc.error = "failed", "No need could be read from the text. Try describing it in a sentence."
            db.commit()
            return {"areas": 0}
        uc.breakdown, uc.status, uc.error = bd, "understood", None
        if not uc.title:
            uc.title = default_title(bd)
        _event(db, uc.id, "understood", {"areas": len(bd["areas"])})
        db.commit()
        return {"areas": len(bd["areas"])}
    finally:
        db.close()


async def analyse(use_case_id: str, progress: Callable[[dict], None] = lambda p: None,
                  cancelled: Callable[[], bool] = lambda: False) -> dict:
    """Job use_case_analyse: search the database for every need and judge the
    best candidates. Replaces earlier results; a startup's stage and note
    from an earlier run are kept."""
    from config import settings
    from database.connection import SessionLocal
    from database.models import UseCase, UseCaseCandidate
    from reasoning import cloud_llm

    db = SessionLocal()
    try:
        uc = db.get(UseCase, use_case_id)
        if uc is None or not (uc.breakdown or {}).get("areas"):
            return {"skipped": "nothing to search"}
        bd = validate(uc.breakdown)
        uc.status, uc.error = "searching", None
        db.commit()

        found = await asyncio.get_event_loop().run_in_executor(None, search_db, db, bd)
        total = sum(len(a) for a in found["areas"])
        progress({"step": "judging", "judged": 0, "total": total, "pool": found["pool"],
                  "left_out": found["left_out"]})

        async def judge_one(area, batch):
            try:
                return await _gpu(judge_batch, area, batch, tasks=("judge_fit",))
            except Exception as exc:
                logger.warning(f"[UseCase] judging failed for one batch: {type(exc).__name__}")
                return [{"fit": "unjudged", "reason": "The model could not be reached for this one.",
                         "quote": "", "grounded": False, "usp_line": "", "usp_line_de": ""}
                        for _ in batch]

        judged, step = [], settings.usecase_judge_batch
        for ai, (area, cands) in enumerate(zip(bd["areas"], found["areas"])):
            batches = [cands[k:k + step] for k in range(0, len(cands), step)]
            while batches:
                if cancelled():
                    uc.status, uc.error = "understood", "Search stopped."
                    db.commit()
                    return {"cancelled": True}
                # Several batches at once when the cloud judges (C3), one at a
                # time on the local GPU — decided per wave, so a cloud that
                # starts resting mid-search drops back to one at a time.
                width = (max(1, settings.cloud_llm_concurrency)
                         if cloud_llm.routed("judge_fit") else 1)
                wave, batches = batches[:width], batches[width:]
                results = await asyncio.gather(*(judge_one(area, b) for b in wave))
                for batch, verdicts in zip(wave, results):
                    for c, v in zip(batch, verdicts):
                        judged.append((ai, area, c, v))
                progress({"step": "judging", "judged": len(judged), "total": total, "area": area["title"],
                          "pool": found["pool"], "left_out": found["left_out"]})

        merge_results(db, uc, bd, judged)
        counts = {}
        for _, _, _, v in judged:
            counts[v["fit"]] = counts.get(v["fit"], 0) + 1
        uc.breakdown = bd
        uc.status, uc.searched_at = "done", datetime.utcnow()
        _event(db, uc.id, "searched", {"counts": counts, "pool": found["pool"], "left_out": found["left_out"]})
        db.commit()
        return {"counts": counts, "pool": found["pool"], "left_out": found["left_out"]}
    except Exception as exc:
        db.rollback()
        uc = db.get(UseCase, use_case_id)
        if uc is not None:
            uc.status, uc.error = "failed", f"Search failed: {type(exc).__name__}"
            db.commit()
        raise
    finally:
        db.close()


def merge_results(db, uc, bd: dict, judged: list) -> None:
    """Store a database search's results without losing work: a startup found
    again keeps its row (stage, note, pin, next step) with the new judgement;
    one no longer found is dropped only while nobody has touched it. Web finds
    (U2) and nightly finds (U3) are never removed by a search."""
    from database.models import UseCaseCandidate

    titles = {a["title"]: i for i, a in enumerate(bd["areas"])}
    rows = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
    mine = {(str(c.startup_id), c.area_title): c for c in rows if (c.origin or "search") == "search"}
    who = actor.who_or_automatic()
    seen = set()
    for ai, area, c, v in judged:
        key = (c["id"], area["title"])
        seen.add(key)
        row = mine.get(key)
        if row is None:
            row = UseCaseCandidate(use_case_id=uc.id, startup_id=c["id"], origin="search", stage="found",
                                   found_at=datetime.utcnow())
            db.add(row)
        row.area, row.area_title, row.name = ai, area["title"], c["name"]
        row.fit, row.reason, row.quote, row.grounded = v["fit"], v["reason"], v["quote"], v["grounded"]
        row.usp_line, row.usp_line_de, row.score = v["usp_line"], v.get("usp_line_de") or "", c["relevance_score"]
        row.signals, row.changed_by = c.get("matched_signals") or [], who
    for c in rows:
        if c.area_title in titles:
            c.area = titles[c.area_title]
        untouched = (c.stage or "found") == "found" and not c.pinned and not c.note and not c.next_step
        if (c.origin or "search") == "search" and (str(c.startup_id), c.area_title) not in seen and untouched:
            db.delete(c)
        elif c.area_title not in titles and untouched:
            db.delete(c)


def forget_old_texts(db, now: Optional[datetime] = None) -> int:
    """Nightly: blank pasted texts older than settings.usecase_raw_text_days.
    The needs and results stay. Returns how many were blanked."""
    from datetime import timedelta
    from config import settings
    from database.models import UseCase

    cutoff = (now or datetime.utcnow()) - timedelta(days=settings.usecase_raw_text_days)
    rows = (db.query(UseCase).filter(UseCase.raw_text.isnot(None), UseCase.created_at < cutoff).all())
    for uc in rows:
        uc.raw_text, uc.raw_text_deleted_at = None, now or datetime.utcnow()
    db.commit()
    return len(rows)
