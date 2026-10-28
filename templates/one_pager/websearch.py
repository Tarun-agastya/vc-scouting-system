"""
Web search for the one-pager generator — with the paid credits protected.

WHY THIS IS ITS OWN SMALL CLIENT. The pipeline has ingestion/web_search.py, but
the one-pager tool may not import pipeline code (FORMAT.md §7). This is ~200
lines of httpx instead, with stricter spending rules than the pipeline's.

WHERE RESULTS COME FROM, cheapest first:
  1. cache       — the same query in the last CACHE_DAYS days costs nothing again,
                   so regenerating a draft with "overwrite" never pays twice;
  2. SearXNG     — self-hosted, free, no quota (docker-compose `searxng`);
  3. paid, ONLY when SearXNG gave nothing, first provider allowed and answering:
       Exa    — $0.007 a search (measured Oct 2026) from a dollar credit;
       Tavily — 1 credit a search from 1,000/month;
       Serper — 1 credit a search from a ONE-TIME 2,500, so it goes last.
     MAX_SEARCHES_PER_DRAFT counts all three together.

Exa is capped by EXA_MONTHLY_USD on the local ledger (it has no balance
endpoint); a call it refuses for lack of credit simply falls through. Serper's
real balance is read from /account (free) and SERPER_RESERVE of it is left for
the pipeline, plus SERPER_MONTHLY_CAP so one busy month can't spend it all.

HOW THE TAVILY CREDITS ARE PROTECTED. The Tavily plan (1,000 credits/month) is shared
with the whole scouting pipeline, which has no quota accounting of its own. So
before EVERY paid search this checks the account's real balance via Tavily's
/usage endpoint (free to call) and refuses when:
  * fewer than TAVILY_RESERVE credits would remain — the pipeline's share,
    which the one-pager may never touch;
  * this one-pager already used MAX_SEARCHES_PER_DRAFT searches;
  * the one-pager tool used MONTHLY_CAP credits this month (local ledger);
  * the balance can't be read at all — unknown means no, never "probably fine".
Every refusal is reported, never silent, and drafting continues without it.

WHAT IS KEPT. Only results that name the company (title or snippet) — a search
for a short name also returns other companies with the same name, which is how
facts end up on the wrong startup (the pipeline's cross-attribution bug).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
STATE_DIR = HERE / ".websearch"                  # cache + ledger; gitignored
LEDGER = STATE_DIR / "ledger.json"
CACHE_DIR = STATE_DIR / "cache"

SEARXNG_URL = os.environ.get("ONEPAGER_SEARXNG_URL", "http://localhost:8888").rstrip("/")
TAVILY_SEARCH = "https://api.tavily.com/search"
TAVILY_USAGE = "https://api.tavily.com/usage"
EXA_SEARCH = "https://api.exa.ai/search"
SERPER_SEARCH = "https://google.serper.dev/search"
SERPER_ACCOUNT = "https://google.serper.dev/account"

MAX_SEARCHES_PER_DRAFT = int(os.environ.get("ONEPAGER_MAX_SEARCHES", "2"))
MONTHLY_CAP = int(os.environ.get("ONEPAGER_MONTHLY_SEARCH_CAP", "60"))
TAVILY_RESERVE = int(os.environ.get("ONEPAGER_TAVILY_RESERVE", "250"))
EXA_MONTHLY_USD = float(os.environ.get("ONEPAGER_EXA_MONTHLY_USD", "2"))
EXA_COST_USD = 0.007              # one search with highlights, as Exa billed it
SERPER_MONTHLY_CAP = int(os.environ.get("ONEPAGER_SERPER_MONTHLY_CAP", "50"))
SERPER_RESERVE = int(os.environ.get("ONEPAGER_SERPER_RESERVE", "1000"))
CACHE_DAYS = 30
RESULTS_PER_QUERY = 5
WEB_TEXT_BUDGET = 4000            # characters of web material handed to the model
PAGE_FETCH = 2                    # third-party pages read in full (free: plain HTTP)


@dataclass
class SearchReport:
    """What happened, for the YAML's sources/open_questions and the log."""
    results: List[dict] = field(default_factory=list)
    queries: List[str] = field(default_factory=list)
    paid: int = 0                 # paid searches (Exa, Tavily or Serper) by this draft
    cached: int = 0
    free: int = 0
    notes: List[str] = field(default_factory=list)
    text: str = ""                # the material handed to the model

    @property
    def urls(self) -> List[str]:
        return [r["url"] for r in self.results]


# ── Key + ledger ─────────────────────────────────────────────────────────────

def _env_key(name: str) -> str:
    """From the environment, else the repo's .env for CLI runs.
    Read as a file, never imported — and never logged or printed."""
    key = os.environ.get(name) or os.environ.get(name.lower())
    if key:
        return key.strip()
    env = HERE.parent.parent / ".env"
    try:
        for line in env.read_text(encoding="utf-8").splitlines():
            m = re.match(rf"(?i)^\s*{name}\s*=\s*(.*)$", line)
            if m:
                return m.group(1).strip().strip("'\"")
    except OSError:
        pass
    return ""


def _tavily_key() -> str:
    return _env_key("TAVILY_API_KEY")


def _exa_key() -> str:
    return _env_key("EXA_API_KEY")


def _serper_key() -> str:
    return _env_key("SERPER_API_KEY")


def _month() -> str:
    return datetime.now().strftime("%Y-%m")


def ledger() -> dict:
    """{"2026-10": {"credits": 6, "drafts": 3}, ...}"""
    try:
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _charge(credits: int = 1, provider: str = "tavily") -> None:
    """"credits" stays Tavily's (older months only have that); Exa is kept in
    dollars, Serper in searches."""
    data = ledger()
    m = data.setdefault(_month(), {"credits": 0, "searches": 0})
    if provider == "exa":
        m["exa_usd"] = round(m.get("exa_usd", 0) + EXA_COST_USD * credits, 4)
    elif provider == "serper":
        m["serper"] = m.get("serper", 0) + credits
    else:
        m["credits"] += credits
    m["searches"] += 1
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(data, indent=1), encoding="utf-8")


def used_this_month() -> int:
    """Tavily credits the one-pager spent this month."""
    return int(ledger().get(_month(), {}).get("credits", 0))


def exa_used_this_month() -> float:
    return float(ledger().get(_month(), {}).get("exa_usd", 0))


def serper_used_this_month() -> int:
    return int(ledger().get(_month(), {}).get("serper", 0))


def serper_balance() -> Optional[int]:
    """Serper credits left on the account (shared with the pipeline), or None."""
    key = _serper_key()
    if not key:
        return None
    try:
        import httpx

        r = httpx.get(SERPER_ACCOUNT, headers={"X-API-KEY": key}, timeout=10)
        r.raise_for_status()
        bal = r.json().get("balance")
        return None if bal is None else int(bal)
    except Exception as exc:
        logger.warning(f"[websearch] Serper balance unavailable: {type(exc).__name__}")
        return None


def tavily_balance() -> Optional[dict]:
    """{"used", "limit", "left"} for the whole Tavily plan, or None if unknown."""
    key = _tavily_key()
    if not key:
        return None
    try:
        import httpx

        r = httpx.get(TAVILY_USAGE, headers={"Authorization": f"Bearer {key}"}, timeout=10)
        r.raise_for_status()
        acct = r.json().get("account") or {}
        used, limit = acct.get("plan_usage"), acct.get("plan_limit")
        if used is None or not limit:
            return None
        return {"used": int(used), "limit": int(limit), "left": int(limit) - int(used)}
    except Exception as exc:
        logger.warning(f"[websearch] Tavily balance unavailable: {type(exc).__name__}")
        return None


def budget_status() -> dict:
    """For the dashboard: what a search would be allowed to spend right now."""
    bal = tavily_balance()
    tavily_avail = 0
    if bal and _tavily_key():
        tavily_avail = max(0, min(bal["left"] - TAVILY_RESERVE, MONTHLY_CAP - used_this_month()))
    exa_avail = int(max(0.0, EXA_MONTHLY_USD - exa_used_this_month()) / EXA_COST_USD) if _exa_key() else 0
    s_bal = serper_balance()
    serper_avail = 0
    if s_bal is not None:
        serper_avail = max(0, min(s_bal - SERPER_RESERVE, SERPER_MONTHLY_CAP - serper_used_this_month()))
    return {
        "tavily": bal,
        "reserve": TAVILY_RESERVE,
        "onepager_used_this_month": used_this_month(),
        "onepager_monthly_cap": MONTHLY_CAP,
        "exa": {"configured": bool(_exa_key()), "used_usd": round(exa_used_this_month(), 3),
                "monthly_usd": EXA_MONTHLY_USD, "available": exa_avail},
        "serper": {"configured": bool(_serper_key()), "balance": s_bal, "reserve": SERPER_RESERVE,
                   "used_this_month": serper_used_this_month(), "monthly_cap": SERPER_MONTHLY_CAP,
                   "available": serper_avail},
        "per_draft": MAX_SEARCHES_PER_DRAFT,
        "tavily_available": tavily_avail,
        "paid_searches_available": tavily_avail + exa_avail + serper_avail,
        "searxng_ok": _searxng_ok(),
    }


def _why_not_tavily() -> Optional[str]:
    """None if one more Tavily search is allowed, else the human reason why not."""
    if used_this_month() >= MONTHLY_CAP:
        return f"the one-pager's monthly limit of {MONTHLY_CAP} Tavily credits is used up"
    if not _tavily_key():
        return "no Tavily key configured"
    bal = tavily_balance()
    if bal is None:
        return "Tavily's remaining credits could not be checked, so none were spent"
    if bal["left"] - 1 < TAVILY_RESERVE:
        return (f"only {bal['left']} Tavily credits left this month; the last "
                f"{TAVILY_RESERVE} are reserved for the scouting pipeline")
    return None


def _why_not_exa() -> Optional[str]:
    if not _exa_key():
        return "no Exa key configured"
    if exa_used_this_month() + EXA_COST_USD > EXA_MONTHLY_USD:
        return f"the one-pager's monthly Exa budget of ${EXA_MONTHLY_USD:g} is used up"
    return None


def _why_not_serper() -> Optional[str]:
    if not _serper_key():
        return "no Serper key configured"
    if serper_used_this_month() >= SERPER_MONTHLY_CAP:
        return f"the one-pager's monthly limit of {SERPER_MONTHLY_CAP} Serper searches is used up"
    bal = serper_balance()
    if bal is None:
        return "Serper's remaining credits could not be checked, so none were spent"
    if bal - 1 < SERPER_RESERVE:
        return (f"only {bal} Serper credits left; the last {SERPER_RESERVE} are "
                f"reserved for the scouting pipeline")
    return None


def _paid_search(query: str, own: str) -> tuple:
    """Exa, then Tavily, then Serper: the first one allowed that answers, charged.
    Returns (results, provider) — results None if none did — and why each was
    passed over."""
    skipped = []
    for name, why_not, call in (("Exa", _why_not_exa, _exa), ("Tavily", _why_not_tavily, _tavily),
                                ("Serper", _why_not_serper, _serper)):
        reason = why_not()
        if reason:
            skipped.append(f"{name}: {reason}")
            continue
        results = call(query, exclude=own or None)
        if results is None:                          # a failed call is never charged
            skipped.append(f"{name}: the search failed")
            continue
        _charge(1, name.lower())
        return results, name.lower(), skipped
    return None, "", skipped


# ── Cache ────────────────────────────────────────────────────────────────────

def _cache_path(query: str) -> Path:
    return CACHE_DIR / (hashlib.sha1(query.lower().encode()).hexdigest()[:16] + ".json")


def _cache_get(query: str) -> Optional[list]:
    p = _cache_path(query)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if datetime.fromisoformat(data["at"]) > datetime.now() - timedelta(days=CACHE_DAYS):
            return data["results"]
    except (OSError, ValueError, KeyError):
        pass
    return None


def _cache_provider(query: str) -> Optional[str]:
    try:
        return json.loads(_cache_path(query).read_text(encoding="utf-8")).get("provider")
    except (OSError, ValueError):
        return None


def _cache_put(query: str, results: list, provider: str) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cache_path(query).write_text(json.dumps(
        {"query": query, "at": datetime.now().isoformat(timespec="seconds"),
         "provider": provider, "results": results}, ensure_ascii=False), encoding="utf-8")


# ── Providers ────────────────────────────────────────────────────────────────

def _searxng_ok() -> bool:
    try:
        import httpx

        return httpx.get(f"{SEARXNG_URL}/healthz", timeout=3).status_code == 200
    except Exception:
        return False


def _searxng(query: str) -> list:
    try:
        import httpx

        r = httpx.get(f"{SEARXNG_URL}/search", params={"q": query, "format": "json"}, timeout=15)
        r.raise_for_status()
        return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", ""),
                 # Kept for facts.py: how old a "N employees" claim is matters.
                 **({"published_date": x["published_date"]} if x.get("published_date") else {})}
                for x in r.json().get("results", []) if x.get("url")][:RESULTS_PER_QUERY]
    except Exception as exc:
        logger.info(f"[websearch] SearXNG unavailable ({type(exc).__name__})")
        return []


def _tavily(query: str, exclude: Optional[str] = None) -> Optional[list]:
    """None = the call failed (nothing charged locally). [] = no results (charged)."""
    try:
        import httpx

        r = httpx.post(TAVILY_SEARCH, timeout=20,
                       headers={"Authorization": f"Bearer {_tavily_key()}"},
                       json={"query": query, "max_results": RESULTS_PER_QUERY,
                             "search_depth": "basic",           # basic = 1 credit
                             # The company's own site is read separately; on the
                             # first live test it took 2 of the 5 paid slots.
                             **({"exclude_domains": [exclude]} if exclude else {})})
        r.raise_for_status()
        return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
                for x in r.json().get("results", []) if x.get("url")][:RESULTS_PER_QUERY]
    except Exception as exc:
        logger.warning(f"[websearch] Tavily call failed ({type(exc).__name__})")
        return None


def _exa(query: str, exclude: Optional[str] = None) -> Optional[list]:
    """None = the call failed or was refused (e.g. out of credit). Nothing charged."""
    try:
        import httpx

        r = httpx.post(EXA_SEARCH, timeout=20, headers={"x-api-key": _exa_key()},
                       json={"query": query, "numResults": RESULTS_PER_QUERY, "type": "auto",
                             # Highlights are the snippet; they cost nothing extra.
                             "contents": {"highlights": {"numSentences": 3, "highlightsPerUrl": 1}},
                             **({"excludeDomains": [exclude]} if exclude else {})})
        r.raise_for_status()
        return [{"title": x.get("title") or "", "url": x.get("url", ""),
                 "snippet": " ".join(" ".join(x.get("highlights") or []).split()),
                 **({"published_date": x["publishedDate"][:10]} if x.get("publishedDate") else {})}
                for x in r.json().get("results", []) if x.get("url")][:RESULTS_PER_QUERY]
    except Exception as exc:
        logger.warning(f"[websearch] Exa call failed ({type(exc).__name__})")
        return None


def _serper(query: str, exclude: Optional[str] = None) -> Optional[list]:
    """None = the call failed. Nothing charged. Google results, so `-site:` works."""
    try:
        import httpx

        r = httpx.post(SERPER_SEARCH, timeout=20, headers={"X-API-KEY": _serper_key()},
                       json={"q": f"{query} -site:{exclude}" if exclude else query,
                             "num": RESULTS_PER_QUERY})
        r.raise_for_status()
        return [{"title": x.get("title", ""), "url": x.get("link", ""), "snippet": x.get("snippet", ""),
                 **({"published_date": x["date"]} if x.get("date") else {})}
                for x in r.json().get("organic", []) if x.get("link")][:RESULTS_PER_QUERY]
    except Exception as exc:
        logger.warning(f"[websearch] Serper call failed ({type(exc).__name__})")
        return None


# ── Search for one startup ───────────────────────────────────────────────────

def _domain(url: str) -> str:
    d = urlparse(url if "//" in url else f"//{url}").netloc.lower()
    return d[4:] if d.startswith("www.") else d


# Company-profile pages: one URL per company, the company's slug in the path.
# Namesakes come from here — searching "Atira" returned CB Insights' page for
# "Atira Hotels" (Oct 2026). A profile is kept only if its slug IS the name.
_PROFILE_PATHS = {
    "cbinsights.com": r"/company/([^/]+)", "crunchbase.com": r"/organization/([^/]+)",
    "linkedin.com": r"/company/([^/]+)", "dealroom.co": r"/companies/([^/]+)",
    "pitchbook.com": r"/profiles/company/[^/]*?([a-z][^/]*)$", "tracxn.com": r"/companies/([^/]+)",
    "northdata.de": r"/([^/,]+)", "northdata.com": r"/([^/,]+)",
}


def _profile_of_other_company(url: str, name: str) -> bool:
    import sitereader

    d = _domain(url)
    for host_, pat in _PROFILE_PATHS.items():
        if d == host_ or d.endswith("." + host_):
            m = re.search(pat, urlparse(url).path.lower())
            if not m:
                return False
            slug = re.sub(r"[-_]+(gmbh|ag|ug|inc|io|ai|de|com|hq|se|ltd)$", "", m.group(1))
            slug = re.sub(r"^\d+-?", "", slug)                  # pitchbook ids
            return sitereader._norm(slug) != sitereader.norm_name(name) and \
                not sitereader._norm(slug).startswith(sitereader.norm_name(name) + "io")
    return False


def _names_company(result: dict, name: str) -> bool:
    """The company's name must appear as a word in the title or snippet — and a
    company-profile page must be THIS company's profile, not a namesake's."""
    hay = f"{result.get('title', '')} {result.get('snippet', '')}".lower()
    if re.search(rf"(?<!\w){re.escape(name.lower())}(?!\w)", hay) is None:
        return False
    return not _profile_of_other_company(result.get("url", ""), name)


def _answers(results: list, name: str) -> bool:
    """Does any result concern the company: it names it, or its domain is
    built on the name (how a missing website is found)?"""
    import sitereader

    n = sitereader.norm_name(name)
    return any(_names_company(r, name) or
               (len(n) >= 4 and sitereader._norm(_domain(r.get("url", "")).split(".")[0]).startswith(n))
               for r in results)


def queries_for(name: str) -> List[str]:
    """Two questions the deck most often leaves open: the company facts (city,
    founding, team) and outside evidence (funding, customers, press). Plain
    phrases: German keyword strings inside a quoted name returned mostly noise
    on the first live test (Eidola, Oct 2026)."""
    return [
        f"{name} startup founded founders location",
        f"{name} startup funding customers news",
    ][:MAX_SEARCHES_PER_DRAFT]


def search_company(name: str, website: Optional[str] = None, *, allow_paid: bool = True) -> SearchReport:
    """The deck flow's two standard questions (see queries_for)."""
    return search(name, queries_for(name), website, allow_paid=allow_paid)


def search(name: str, queries: List[str], website: Optional[str] = None, *,
           allow_paid: bool = True, max_paid: int = MAX_SEARCHES_PER_DRAFT,
           rep: Optional[SearchReport] = None) -> SearchReport:
    """
    Run `queries` through cache -> SearXNG -> Exa/Tavily/Serper (guarded), keep results
    that name the company, and (re)build one text block for the model. Pass the
    same `rep` again to add queries: the per-draft limit (`max_paid`) counts
    across every call on that report, so research in rounds can't overspend.
    Never raises.
    """
    rep = rep or SearchReport()
    own = _domain(website) if website else ""
    seen = {r["url"] for r in rep.results}

    for q in queries:
        if q in rep.queries:
            continue
        rep.queries.append(q)
        results = _cache_get(q)
        provider = _cache_provider(q) if results is not None else None
        if results is not None:
            rep.cached += 1
        else:
            results = _searxng(q)
            if results:
                rep.free += 1
                provider = "searxng"
                _cache_put(q, results, provider)
        # Free results that never mention the company are noise, not an answer:
        # for "aquiAIo" (Oct 2026) SearXNG returned Hotels.com and Google
        # Translate help for every query, and that stopped the paid fallback
        # and was cached for later runs. A PAID answer is final, even an
        # empty one, so the same query is never bought twice.
        if provider in (None, "searxng") and not _answers(results, name):
            if allow_paid and rep.paid >= max_paid:
                rep.notes.append(f"Paid web search skipped: per-draft limit of {max_paid} paid searches reached.")
            elif allow_paid:
                paid, provider, skipped = _paid_search(q, own)
                if paid is None:
                    rep.notes.append(f"Paid web search skipped: {'; '.join(skipped)}.")
                else:
                    rep.paid += 1
                    _cache_put(q, paid, provider)
                    results = paid
            else:
                rep.notes.append("Paid web search was switched off for this draft.")

        for r in results:
            u = r["url"].split("#")[0]
            if u in seen or not _names_company(r, name):
                continue
            seen.add(u)
            rep.results.append(r)

    rebuild(rep, name, website)
    rep.notes = list(dict.fromkeys(rep.notes))       # two queries can hit the same refusal
    return rep


def rebuild(rep: SearchReport, name: str, website: Optional[str] = None) -> None:
    """Drop the company's own site from the third-party results (it is read
    separately, in full) and rebuild the text block for the model."""
    import sitereader

    own = _domain(website) if website else ""
    if own:
        n = sitereader.norm_name(name)
        # Its own site is read in full elsewhere; ANOTHER domain built on the
        # same name is another company (atirahotels.com vs atira.ai).
        rep.results = [r for r in rep.results
                       if _domain(r["url"]) != own
                       and not sitereader._norm(_domain(r["url"]).split(".")[0]).startswith(n)]
    rep.text = _build_text(rep.results, name)


def apply_identity(rep: SearchReport, name: str, anchors) -> List[tuple]:
    """F5: drop results that name the company but carry none of its identity
    anchors (identity.check). Returns [(url, reason)] for what was dropped."""
    import identity

    kept, dropped = [], []
    for r in rep.results:
        text = r.get("text") or f"{r.get('title', '')} {r.get('snippet', '')} {r.get('_excerpt', '')}"
        ok, why = identity.check(text, r.get("url", ""), anchors)
        (kept if ok else dropped).append(r if ok else (r.get("url", ""), why))
    rep.results = kept
    rep.text = _build_text(kept, name)
    return dropped


def all_result_urls(rep: SearchReport) -> List[str]:
    """Every URL the queries returned, in order — including the company's own
    site, which is how a missing website is discovered (sitereader)."""
    out = []
    for q in rep.queries:
        for r in _cache_get(q) or []:
            if r.get("url") and r["url"] not in out:
                out.append(r["url"])
    return out


def _build_text(results: List[dict], name: str = "") -> str:
    """Snippets for all kept results, plus the first PAGE_FETCH pages read in
    full (plain HTTP, no credits) — but only the paragraphs that name the
    company: a listing or newsletter page names many companies, and taking all
    of it is how facts end up on the wrong startup. Capped at WEB_TEXT_BUDGET."""
    import sitereader

    blocks, used = [], 0
    for i, r in enumerate(results):
        body = r.get("snippet", "")
        if i < PAGE_FETCH:
            if "_excerpt" not in r:                   # fetched once; rebuilds reuse it
                page = _fetch(r["url"])
                r["_excerpt"] = sitereader.name_excerpt(page, name) if (page and name) else page
            excerpt = r["_excerpt"]
            if excerpt:
                body = excerpt
        # Each result keeps its own text, so facts.py can say WHICH page gave a fact.
        r["text"] = " ".join(f"{r.get('title', '')}. {r.get('snippet', '')} {body if body != r.get('snippet') else ''}".split())
        block = f"[Quelle: {r['url']}]\n{' '.join(body.split())}"
        room = WEB_TEXT_BUDGET - used
        if room < 200:
            break
        blocks.append(block[:room])
        used += len(blocks[-1]) + 2
    return "\n\n".join(blocks)


FETCH_TIMEOUT_S = 15


def _fetch(url: str) -> str:
    """One page's text, or "" — within FETCH_TIMEOUT_S, whatever the server says.

    Not trafilatura.fetch_url: its urllib3 retry obeys a 503's Retry-After, and
    bbi-online.org's held a one-pager run for 12 hours (Syniotec, 22 Oct 2026)."""
    try:
        import httpx
        import trafilatura

        r = httpx.get(url, timeout=FETCH_TIMEOUT_S, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                             "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"})
        if r.status_code != 200 or not r.text:
            return ""
        return (trafilatura.extract(r.text, url=str(r.url)) or "")[:1800]
    except Exception:
        return ""


if __name__ == "__main__":       # python3 templates/one_pager/websearch.py  -> budget status
    print(json.dumps(budget_status(), indent=1))
