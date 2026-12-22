"""
Backend-callable web search (Phase W, 23 Jul; Tavily primary, 24 Jul).

Phase W's plan originally assumed the WebSearch tool available in this
interactive session could back the automated verification pass — it can't;
that tool only exists for the interactive Claude Code session, not for
unattended backend Python running on the Mac mini. This module is the real,
callable replacement.

History (why Tavily, not a scraped consumer search engine):
23 Jul — shipped scraping DuckDuckGo's keyless HTML endpoint, to avoid any
  new cost/API key.
24 Jul — that endpoint started serving its anti-bot "Lite" challenge page on
  every request after a burst of ~250 queries, and was still blocked a full
  day later on two separate DuckDuckGo endpoints (an IP-level flag, not a
  narrow rate limit). Evaluated alternatives the same day: Startpage served
  no content, Mojeek served a CAPTCHA immediately, and Bing was caught doing
  something worse than blocking — serving RANDOMIZED, entirely unrelated
  decoy content on a normal 200 response (same query, two consecutive
  requests, two different sets of nonsense). That risks silently staging
  confidently-wrong "verified" facts, which is exactly what this system's
  grounding/verification machinery exists to prevent — not deployed.
  Google's Custom Search API is closed to new customers. Settled on Tavily:
  a real API built specifically for feeding LLM/agent pipelines, with a
  genuinely recurring free tier (not a one-time credit) — owner-approved
  24 Jul specifically because it avoids the scraping-arms-race failure mode
  the other options all had one version of.

DuckDuckGo scraping is kept as a fallback (tried only if Tavily is
unconfigured or its call fails) — it fails SAFELY (empty results, clearly
logged), unlike Bing's decoy-content risk, so it's a reasonable last resort
rather than a liability.

11 Aug 2026 — added SearXNG, self-hosted (docker-compose.yml's `searxng`
service), BETWEEN Tavily and DuckDuckGo. Motivation: Tavily's free tier is
1,000 credits/month, shared across every caller of this module — a single
~1,000-company regional-enrichment batch exhausted it outright mid-run (the
"432" responses in that run's log). SearXNG aggregates dozens of upstream
engines behind our own JSON API, so it has no external quota to run out and
no scraping-vs-anti-bot arms race — genuinely free forever, at the cost of
local compute only, same as Postgres/Qdrant. Placed ahead of DuckDuckGo
specifically because DuckDuckGo's OWN scrape is the thing that failed first,
20 lines above — SearXNG is the more robust free option, not an equal
alternative to it.

27 Oct 2026 — Tavily's 1,000 monthly credits were down to 4, so the order is
now Exa -> Tavily -> Serper -> SearXNG -> DuckDuckGo. Exa is a dollar
credit ($0.007 a search, snippets included); Serper is Google results from a
ONE-TIME 2,500 searches, so it goes last of the paid ones. Neither has a
usable monthly limit of its own, so each is capped per month here
(settings.exa_monthly_usd, settings.serper_monthly_cap) on a small local
usage file. SearXNG stays BEHIND the paid ones: with Bing/Yep as its engines
it answered "KONUX railway startup Munich" with ventilation-equipment pages
(27 Oct 2026) — the decoy problem above, and this module's callers stage
facts from what it returns. An empty answer from a paid provider is taken as
the answer, so one query never pays twice.

This whole module is the ONE explicit exception to the "all inference stays
local" invariant (A.1) — the search query (a public startup name) leaves the
machine; the LLM reasoning over the results still runs locally.
"""
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

from typing import Optional

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,de;q=0.8",
}

# Politeness throttle, applied to the DuckDuckGo fallback only (Tavily is a
# real API with its own rate limiting — no need to self-throttle it). Kept
# here because DuckDuckGo's keyless HTML endpoint blocks a rapid burst —
# observed live 23 Jul: ~250 back-to-back queries got that endpoint blocked
# outright, and it was still blocked a full day later.
_MIN_REQUEST_INTERVAL_S = 3.0
_throttle_lock = threading.Lock()
_last_request_at = 0.0


def _throttle() -> None:
    global _last_request_at
    with _throttle_lock:
        wait = _MIN_REQUEST_INTERVAL_S - (time.monotonic() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


class _SearchUnavailable(Exception):
    """A provider is unconfigured or its call failed — try the next one."""


# ── Monthly usage (Exa, Serper) ─────────────────────────────────────────────

_usage_lock = threading.Lock()


def _usage_file() -> Path:
    from config import settings

    path = Path(settings.search_usage_path)
    return path if path.is_absolute() else Path(__file__).resolve().parent.parent / path


def _month() -> str:
    return datetime.now().strftime("%Y-%m")


def usage_this_month() -> dict:
    """{"exa_usd": float, "serper": int, "tavily": int} spent by the pipeline this month."""
    try:
        data = json.loads(_usage_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    m = data.get(_month(), {})
    return {"exa_usd": float(m.get("exa_usd", 0)), "serper": int(m.get("serper", 0)),
            "tavily": int(m.get("tavily", 0))}


def _record_usage(key: str, amount: float) -> None:
    with _usage_lock:
        path = _usage_file()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        m = data.setdefault(_month(), {})
        m[key] = round(m.get(key, 0) + amount, 4)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except OSError as exc:
            logger.warning(f"[WebSearch] could not record {key} usage: {exc}")


# ── Exa (first paid) ─────────────────────────────────────────────────────────

_EXA_URL = "https://api.exa.ai/search"
_EXA_COST_USD = 0.007        # one search with highlights, as billed Oct 2026


def _search_exa(query: str, max_results: int, timeout: float) -> list:
    from config import settings

    if not settings.exa_api_key:
        raise _SearchUnavailable("EXA_API_KEY not configured")
    if usage_this_month()["exa_usd"] + _EXA_COST_USD > settings.exa_monthly_usd:
        raise _SearchUnavailable(f"monthly Exa budget of ${settings.exa_monthly_usd:g} used up")

    resp = httpx.post(
        _EXA_URL,
        headers={"x-api-key": settings.exa_api_key},
        json={
            "query": query,
            "numResults": max_results,
            "type": "auto",
            # Highlights are the snippet; they cost nothing extra.
            "contents": {"highlights": {"numSentences": 3, "highlightsPerUrl": 1}},
        },
        timeout=timeout,
    )
    resp.raise_for_status()          # 402 = out of credit -> next provider
    data = resp.json()
    cost = (data.get("costDollars") or {}).get("total")
    _record_usage("exa_usd", float(cost) if cost is not None else _EXA_COST_USD)

    return [
        {
            "title": r.get("title") or "",
            "url": r.get("url", ""),
            "snippet": " ".join(" ".join(r.get("highlights") or []).split()),
        }
        for r in data.get("results", [])
        if r.get("url")
    ][:max_results]


# ── Serper (last paid — one-time credits) ────────────────────────────────────

_SERPER_URL = "https://google.serper.dev/search"


def _search_serper(query: str, max_results: int, timeout: float) -> list:
    from config import settings

    if not settings.serper_api_key:
        raise _SearchUnavailable("SERPER_API_KEY not configured")
    if usage_this_month()["serper"] >= settings.serper_monthly_cap:
        raise _SearchUnavailable(f"monthly Serper cap of {settings.serper_monthly_cap} used up")

    resp = httpx.post(
        _SERPER_URL,
        headers={"X-API-KEY": settings.serper_api_key},
        json={"q": query, "num": max_results},
        timeout=timeout,
    )
    resp.raise_for_status()
    _record_usage("serper", 1)

    return [
        {"title": r.get("title", ""), "url": r.get("link", ""), "snippet": r.get("snippet", "")}
        for r in resp.json().get("organic", [])
        if r.get("link")
    ][:max_results]


# ── Tavily ───────────────────────────────────────────────────────────────────

_TAVILY_URL = "https://api.tavily.com/search"


def _search_tavily(query: str, max_results: int, timeout: float) -> list:
    from config import settings

    if not settings.tavily_api_key:
        raise _SearchUnavailable("TAVILY_API_KEY not configured")

    resp = httpx.post(
        _TAVILY_URL,
        headers={
            "Authorization": f"Bearer {settings.tavily_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "query": query,
            "max_results": max_results,
            "search_depth": "basic",
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    _record_usage("tavily", 1)      # Tavily's own balance lags by hours (22 Dec 2026)
    data = resp.json()

    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("content", ""),
        }
        for r in data.get("results", [])
        if r.get("url")
    ][:max_results]


# ── SearXNG (free fallback — self-hosted, no quota, no key) ─────────────────

def _search_searxng(query: str, max_results: int, timeout: float) -> list:
    from config import settings

    resp = httpx.get(
        f"{settings.searxng_url.rstrip('/')}/search",
        params={"q": query, "format": "json", "language": "de"},
        timeout=timeout,
    )
    # A non-2xx here is almost always "the container isn't up" (connection
    # refused raises before this point) or a misconfigured instance (JSON
    # format not enabled -> 403). Either way: unavailable, try the next
    # provider — never crash the batch over an optional local service.
    resp.raise_for_status()
    data = resp.json()

    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            # SearXNG's JSON schema calls this field "content", not "snippet"
            # — the one real difference from Tavily's/DuckDuckGo's shape.
            "snippet": r.get("content", ""),
        }
        for r in data.get("results", [])
        if r.get("url")
    ][:max_results]


# ── DuckDuckGo (fallback — fails safely, empty results, no decoy risk) ──────

_DDG_URL = "https://html.duckduckgo.com/html/"


def _resolve_ddg_url(href: str) -> str:
    """DuckDuckGo's HTML results wrap the real URL in /l/?uddg=<encoded>&rut=... — unwrap it."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    qs = parse_qs(parsed.query)
    if "uddg" in qs:
        return unquote(qs["uddg"][0])
    return href


def _search_duckduckgo(query: str, max_results: int, timeout: float) -> list:
    _throttle()
    resp = httpx.get(_DDG_URL, params={"q": query}, headers=_HEADERS, timeout=timeout)
    resp.raise_for_status()
    # A non-200 "success" (raise_for_status only rejects 4xx/5xx) is DuckDuckGo's
    # soft anti-bot signal — a 202 response serves its "Lite" challenge page
    # instead of real results, with no exception and no /html/ result markup
    # to parse. Treated as unavailable rather than "no results found".
    if resp.status_code != 200:
        raise _SearchUnavailable(f"HTTP {resp.status_code} (likely an anti-bot challenge)")

    soup = BeautifulSoup(resp.text, "html.parser")
    results = []
    for result in soup.select("div.result"):
        title_el = result.select_one("a.result__a")
        snippet_el = result.select_one("a.result__snippet")
        if not title_el:
            continue
        url = _resolve_ddg_url(title_el.get("href", ""))
        if not url:
            continue
        results.append({
            "title": title_el.get_text(strip=True),
            "url": url,
            "snippet": snippet_el.get_text(strip=True) if snippet_el else "",
        })
        if len(results) >= max_results:
            break
    return results


_PROVIDERS = [
    ("exa", _search_exa),
    ("tavily", _search_tavily),
    ("serper", _search_serper),
    ("searxng", _search_searxng),
    ("duckduckgo", _search_duckduckgo),
]

# Free providers whose empty answer is not trusted as "nothing exists": an
# upstream engine blocking SearXNG also looks like zero results.
_FALL_THROUGH_WHEN_EMPTY = {"searxng"}


FREE_PROVIDERS = ("searxng", "duckduckgo")


def search(query: str, max_results: int = 5, timeout: float = 15.0,
           providers: Optional[tuple] = None) -> list:
    """
    Query the web via whichever provider actually works, in order (Exa,
    Tavily, Serper, then self-hosted SearXNG, then DuckDuckGo). Synchronous
    (matches
    reasoning/qwen_client.py's sync-client pattern; the caller dispatches it
    off the event loop via run_in_executor, same as every Ollama call).

    Returns [{"title": str, "url": str, "snippet": str}, ...], best-effort —
    empty list only if every provider is unavailable or fails, rather than
    raising, so a search hiccup never crashes a verification batch.

    `providers` limits the chain — FREE_PROVIDERS for work that must never
    spend paid credits (the "is it a startup?" check, processing/legitimacy.py).

    The log lines below never name the query — it can be a partner's or a
    person's name (processing/log_privacy.py, 24 Nov 2026).
    """
    for name, fn in _PROVIDERS:
        if providers is not None and name not in providers:
            continue
        try:
            results = fn(query, max_results, timeout)
            if not results and name in _FALL_THROUGH_WHEN_EMPTY:
                logger.info(f"[WebSearch] {name} found nothing; trying the next provider")
                continue
            return results
        except Exception as exc:
            logger.warning(f"[WebSearch] {name} unavailable: {exc}")

    logger.warning("[WebSearch] All providers failed")
    return []
