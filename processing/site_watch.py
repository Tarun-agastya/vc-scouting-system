"""
Ask HubDrive U5: is a startup we're working with still alive, and is there news?

Weekly (worker/schedule.py), for every startup that matters right now: a
strong/partial fit or a worked candidate (past "found") in a use case that
isn't closed, plus every startup marked "Interested".

  website    fetched once a week. ok | redirect (now lands on another domain)
             | dead. One failure can be a blip, so a site is marked dead only
             after two failed weeks in a row (website_fail_streak).
  news       one free search per startup (our own SearXNG, then DuckDuckGo —
             never the paid services): the company's name plus funding /
             insolvency words, at most settings.site_watch_news_limit a week
             (a longer list rotates week by week). A hit counts only when its title or
             snippet names the company. Company names only; founders' names
             are never searched.
"""
import asyncio
import logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

_INSOLVENCY = ("insolvenz", "insolvency", "insolvent", "bankrupt", "konkurs", "liquidation")
_FUNDING = ("finanzierung", "funding", "raises", "raised", "seed", "series a", "series b", "millionen",
            "investment", "investiert", "finanzierungsrunde")


def watched_ids(db) -> list:
    from database.models import Startup, UseCase, UseCaseCandidate

    rows = (db.query(UseCaseCandidate.startup_id).join(UseCase, UseCase.id == UseCaseCandidate.use_case_id)
            .filter(UseCase.status != "closed", UseCaseCandidate.startup_id.isnot(None),
                    (UseCaseCandidate.fit.in_(("strong", "partial"))) | (UseCaseCandidate.stage != "found"))
            .distinct().all())
    ids = {str(r[0]) for r in rows}
    ids |= {str(r[0]) for r in db.query(Startup.id).filter(Startup.interest_status == "interested").all()}
    return sorted(ids)


def check_site(url: str) -> str:
    """ok | redirect | fail"""
    from processing.page_fetch import fetch, registrable

    if "//" not in url:
        url = "https://" + url
    page = fetch(url, render_if_empty=False)
    if not page["ok"]:
        return "fail"
    return "redirect" if registrable(page["final_url"]) != registrable(url) else "ok"


def apply_site(startup, result: str) -> Optional[str]:
    """Store one check. Returns "newly_dead" when this check made it dead."""
    startup.website_checked_at = datetime.utcnow()
    if result == "fail":
        startup.website_fail_streak = (startup.website_fail_streak or 0) + 1
        if startup.website_fail_streak >= 2 and startup.website_status != "dead":
            startup.website_status = "dead"
            return "newly_dead"
        return None
    startup.website_fail_streak = 0
    startup.website_status = result
    return None


def news_kind(text: str) -> str:
    t = (text or "").lower()
    if any(w in t for w in _INSOLVENCY):
        return "insolvency"
    if any(w in t for w in _FUNDING):
        return "funding"
    return "news"


def names_company(name: str, text: str) -> bool:
    from processing.startup_search import fold
    n = fold(name)
    return len(n) >= 3 and f" {n} " in f" {fold(text)} "


def _news_search(name: str) -> list:
    from ingestion.web_search import FREE_PROVIDERS, search
    return search(f'"{name}" Finanzierung OR Insolvenz OR funding', max_results=6, providers=FREE_PROVIDERS)


def store_news(db, startup, results: list) -> int:
    from database.models import StartupNews

    known = {u for (u,) in db.query(StartupNews.url).filter(StartupNews.startup_id == startup.id).all()}
    added = 0
    for r in results:
        url, title, snippet = r.get("url") or "", (r.get("title") or "")[:500], r.get("snippet") or ""
        if not url or url in known or not names_company(startup.name, f"{title} {snippet}"):
            continue
        db.add(StartupNews(startup_id=startup.id, title=title, url=url[:1000], snippet=snippet[:1000],
                           kind=news_kind(f"{title} {snippet}")))
        known.add(url)
        added += 1
    return added


async def run(news_limit: Optional[int] = None) -> dict:
    """Job site_watch."""
    from config import settings
    from database.connection import SessionLocal
    from database.models import Startup

    limit = settings.site_watch_news_limit if news_limit is None else news_limit
    loop = asyncio.get_event_loop()
    db = SessionLocal()
    stats = {"watched": 0, "ok": 0, "redirect": 0, "failed_once": 0, "dead": 0, "newly_dead": 0,
             "news_searches": 0, "news_new": 0, "dead_names": []}
    try:
        ids = watched_ids(db)
        stats["watched"] = len(ids)
        rows = db.query(Startup).filter(Startup.id.in_(ids)).all() if ids else []
        for s in rows:
            if not s.website:
                continue
            res = await loop.run_in_executor(None, check_site, s.website)
            if apply_site(s, res) == "newly_dead":
                stats["newly_dead"] += 1
                stats["dead_names"].append(s.name)
            db.commit()
        for s in rows:
            if s.website_status == "dead":
                stats["dead"] += 1
            elif s.website_fail_streak:
                stats["failed_once"] += 1
            elif s.website_status in ("ok", "redirect"):
                stats[s.website_status] += 1

        # News: at most `limit` searches a week. A longer list rotates by
        # week number, so every watched startup comes round in turn.
        ordered = sorted(rows, key=lambda s: str(s.id))
        if ordered and limit:
            start = (datetime.utcnow().isocalendar()[1] * limit) % len(ordered)
            batch = (ordered[start:] + ordered[:start])[:limit]
        else:
            batch = []
        for s in batch:
            results = await loop.run_in_executor(None, _news_search, s.name)
            stats["news_searches"] += 1
            stats["news_new"] += store_news(db, s, results)
            db.commit()
        return stats
    finally:
        db.close()
