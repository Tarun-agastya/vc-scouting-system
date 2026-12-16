"""
The agent's tools (plans/AGENTIC_INBOX_PLAN.md A2). All local, all
read-only; each returns short text for the model. One Toolbox per question:
it keeps the FETCH LOG — every page the agent actually opened, with its full
text — which is the only thing a proof may cite (agent.py checks the quote
against it; regional enrich once invented its citation URLs, Aug 2026).
"""
import json
import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

TEXT_CAP = 2500           # characters of a page the model sees
KEEP_CAP = 30000          # characters of a page kept for checking quotes
MAX_SEARCHES = 4
MAX_FETCHES = 5
IMPRESSUM_PATHS = ("/impressum", "/imprint", "/legal-notice", "/legal", "/kontakt", "/contact")
_LEGAL_FORM = re.compile(r"\b(GmbH|AG|UG|SE|KG|GbR|e\.K\.|Ltd|Inc|SAS|S\.A\.|BV|OG)\b")
_POSTCODE = re.compile(r"\b\d{4,5}\s+[A-ZÄÖÜ][a-zäöüß]+")

TOOL_DEFS = [
    {"name": "get_record", "description": "The stored HubDrive record with this id: name, website, place, "
     "founded, staff, industry, founders, description, the source text it was extracted from, and its source URL.",
     "parameters": {"type": "object", "properties": {"id": {"type": "string"}}}},
    {"name": "search_web", "description": "Search the web. Returns up to 8 results: title, URL, snippet. "
     f"At most {MAX_SEARCHES} searches per question — make each count (company name + city, or + Impressum).",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}},
    {"name": "fetch_page", "description": "Open a web page and read its main text (cut to "
     f"{TEXT_CAP} characters). At most {MAX_FETCHES} pages per question. Only pages you open here can be "
     "cited as proof.",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}}}},
    {"name": "find_impressum", "description": "Open the Impressum / imprint / legal page of a website and return "
     "its text: the legal company name, address and managing directors. Counts as one page.",
     "parameters": {"type": "object", "properties": {"website": {"type": "string"}}}},
    {"name": "similar_records", "description": "Up to 5 other stored HubDrive records that may be the same "
     "company as this id (same website, same name, or a close description), with their ids.",
     "parameters": {"type": "object", "properties": {"id": {"type": "string"}}}},
]


def fold(text: str) -> str:
    """Lower-case, accents and punctuation folded, single spaces — for
    checking that a quote is really on a page."""
    import unicodedata
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower().replace("ß", "ss")
    return " ".join(re.sub(r"[^\w@.]+", " ", t).split())


class Toolbox:
    def __init__(self, db, allowed_ids, shared: Optional[dict] = None):
        """`allowed_ids`: the records of this question; similar_records adds
        the ones it shows. `shared`: run-wide counters (paid searches)."""
        self.db = db
        self.allowed = {str(i) for i in allowed_ids if i}
        self.shared = shared if shared is not None else {"paid_searches": 0}
        self.fetched: dict = {}          # url -> full text (the fetch log)
        self.searches = 0
        self.fetches = 0

    # — dispatch —
    def run(self, name: str, args: dict) -> str:
        fn = {"get_record": self.get_record, "search_web": self.search_web, "fetch_page": self.fetch_page,
              "find_impressum": self.find_impressum, "similar_records": self.similar_records}.get(name)
        if fn is None:
            return f"unknown tool {name!r}"
        return fn(**{k: v for k, v in (args or {}).items() if k in fn.__code__.co_varnames})

    # — tools —
    def get_record(self, id: str = "") -> str:
        from database.models import Startup
        if str(id) not in self.allowed:
            return "not available: only this question's records (and ones similar_records showed)"
        s = self.db.query(Startup).filter(Startup.id == id).first()
        if s is None:
            return "this record no longer exists (merged or removed)"
        raw = s.raw_data or {}
        return json.dumps({
            "id": str(s.id), "name": s.name, "website": s.website or "", "city": s.city or "",
            "country": s.country or "", "founded": s.founded_year or "", "staff": s.employee_count or "",
            "industry": s.industry or "", "founders": _founders(raw),
            "description": (s.short_description or s.description or "")[:600],
            "source_text": (s.source_excerpt or "")[:900],
            "source_url": raw.get("source_url") or getattr(s, "source", "") or "",
        }, ensure_ascii=False)

    def search_web(self, query: str = "") -> str:
        from config import settings
        from ingestion.web_search import FREE_PROVIDERS, search
        if self.searches >= MAX_SEARCHES:
            return f"no more searches for this question (limit {MAX_SEARCHES}); decide with what you have"
        self.searches += 1
        query = (query or "").strip()[:200]
        results = search(query, max_results=8, providers=FREE_PROVIDERS)
        if not results and self.shared.get("paid_searches", 0) < settings.resolver_max_paid_searches:
            self.shared["paid_searches"] = self.shared.get("paid_searches", 0) + 1
            results = search(query, max_results=8)
        if not results:
            return "no results"
        return "\n".join(f"{i + 1}. {r.get('title', '')[:120]} — {r.get('url', '')}\n   {r.get('snippet', '')[:240]}"
                         for i, r in enumerate(results[:8]))

    def _open(self, url: str) -> Optional[dict]:
        from processing.page_fetch import fetch
        if not re.match(r"https?://", url or "", re.I):
            return None
        page = fetch(url, render_if_empty=True)
        if not page.get("ok") or not page.get("text"):
            return {"error": page.get("error") or "no readable text"}
        final = page.get("final_url") or url
        self.fetched[url] = page["text"][:KEEP_CAP]
        if final != url:
            self.fetched[final] = page["text"][:KEEP_CAP]
        return {"url": final, "text": page["text"]}

    def fetch_page(self, url: str = "") -> str:
        if self.fetches >= MAX_FETCHES:
            return f"no more pages for this question (limit {MAX_FETCHES}); decide with what you have"
        if not re.match(r"https?://", url or "", re.I):
            return "only http(s) web addresses can be opened"
        self.fetches += 1
        page = self._open(url)
        if not page or page.get("error"):
            return f"could not open the page ({(page or {}).get('error', 'bad address')})"
        return f"[{page['url']}]\n{page['text'][:TEXT_CAP]}"

    def find_impressum(self, website: str = "") -> str:
        from urllib.parse import urlparse
        if self.fetches >= MAX_FETCHES:
            return f"no more pages for this question (limit {MAX_FETCHES})"
        site = website if re.match(r"https?://", website or "", re.I) else f"https://{(website or '').strip('/')}"
        host = urlparse(site).netloc
        if not host:
            return "not a website"
        self.fetches += 1
        for path in IMPRESSUM_PATHS:
            page = self._open(f"https://{host}{path}")
            legal = page and not page.get("error") and _LEGAL_FORM.search(page["text"])
            if legal and _POSTCODE.search(page["text"]):
                i = max(0, legal.start() - 400)
                return f"[{page['url']}]\n{page['text'][i:i + TEXT_CAP]}"
        return "no Impressum found on that site"

    def similar_records(self, id: str = "") -> str:
        from database.models import Startup
        from processing.auto_merge import real_domain, site_key
        from processing.deduplicator import normalize_company_name
        s = self.db.query(Startup).filter(Startup.id == id).first() if str(id) in self.allowed else None
        if s is None:
            return "not available"
        found = {}
        key, name = site_key(real_domain(s.website)), normalize_company_name(s.name or "")
        if key or name:
            rows = self.db.query(Startup.id, Startup.name, Startup.website, Startup.city).filter(Startup.id != s.id)
            for o in rows:
                if (key and site_key(real_domain(o.website)) == key) or (name and normalize_company_name(o.name or "") == name):
                    found[str(o.id)] = o
                if len(found) >= 5:
                    break
        try:
            from vector_db.qdrant_store import qdrant_store
            vec = qdrant_store.get_vectors([str(s.id)]).get(str(s.id))
            if vec and len(found) < 5:
                for hit in qdrant_store.search_startups(vec, limit=6):
                    if str(hit.id) != str(s.id) and hit.score >= 0.85 and str(hit.id) not in found:
                        o = (self.db.query(Startup.id, Startup.name, Startup.website, Startup.city)
                             .filter(Startup.id == str(hit.id)).first())
                        if o is not None:
                            found[str(o.id)] = o
                    if len(found) >= 5:
                        break
        except Exception as exc:
            logger.debug(f"[InboxAgent] vector lookup skipped: {type(exc).__name__}")
        if not found:
            return "no similar records"
        self.allowed |= set(found)
        return "\n".join(f"- id {i}: {o.name} | {o.website or '—'} | {o.city or '—'}" for i, o in found.items())

    # — for agent.py —
    def page_says(self, url: str, quote: str) -> bool:
        """True when `url` was opened in this question and `quote` is on it
        (folded, so case, accents and punctuation don't matter)."""
        text = self.fetched.get(url) or self.fetched.get((url or "").rstrip("/")) or \
            self.fetched.get((url or "") + "/")
        q = fold(quote)
        return bool(text and q and len(q) >= 3 and q in fold(text))


def _founders(raw) -> list:
    from reasoning.pseudonymize import founder_names_in
    return founder_names_in((raw or {}).get("founders")) if isinstance(raw, dict) else []
