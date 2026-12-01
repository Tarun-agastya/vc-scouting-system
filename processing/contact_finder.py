"""
Ask HubDrive U4: the contact email a startup publishes itself.

find(website, name) reads the startup's own homepage, then its Impressum /
contact / legal pages (links from the homepage first, the usual addresses
after), and returns ONE role address — info@, kontakt@, hello@ … — with the
page it was read from. Rules:

  - Role addresses only. first.last@ and other personal addresses are never
    stored automatically; a person can type one in by hand.
  - On the startup's own domain, or a domain with the same name (Litherm's
    imprint lists info@litherm.de while the site is on another ending).
  - Never guessed. Nothing published → status "none" with the pages read.
    A site that can't be read → "unreachable", not "none".
  - A person's "Remove" (contact_status "removed") is final: the finder never
    fills that startup again.
"""
import logging
import re
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin, urlparse

logger = logging.getLogger(__name__)

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.I)
_OBFUSCATED = re.compile(r"([\w.+-]+)\s*[\[({]\s*(?:at|@)\s*[\])}]\s*([\w-]+)\s*[\[({]\s*(?:dot|punkt|\.)\s*[\])}]\s*([a-z]{2,})", re.I)
# Best first. Privacy, jobs, billing and no-reply addresses are not for outreach.
ROLE_ORDER = ("kontakt", "contact", "info", "hello", "hallo", "hi", "office", "mail", "team", "anfrage",
              "inquiry", "business", "partner", "partners", "partnerships", "sales", "vertrieb", "service",
              "support", "welcome", "post", "media", "presse", "press")
_PAGE_LINK = re.compile(r"impress|imprint|kontakt|contact|legal|about|ueber|über", re.I)
_PATHS = ("impressum", "imprint", "kontakt", "contact", "legal-notice", "legal", "de/impressum", "en/imprint")
MAX_PAGES = 6


def _emails(html: str, text: str) -> list:
    found = []
    for src in (html or "", text or ""):
        found += [m.group(0) for m in _EMAIL.finditer(src)]
        found += [f"{a}@{b}.{c}" for a, b, c in _OBFUSCATED.findall(src)]
    out = []
    for e in found:
        e = e.strip(".").lower()
        if e.startswith("mailto:"):
            e = e[7:]
        if not re.search(r"\.(png|jpe?g|gif|svg|webp)$", e) and e not in out:
            out.append(e)
    return out


def _compact(s: str) -> str:
    from processing.startup_search import fold
    return fold(s or "").replace(" ", "")


def is_own_domain(email_domain: str, site: str, name: str = "") -> bool:
    from processing.page_fetch import domain_label, registrable

    if registrable(email_domain) == registrable(site):
        return True
    label = domain_label(email_domain)
    return bool(label) and len(label) >= 3 and (label == domain_label(site) or label == _compact(name))


def pick(emails: list, site: str, name: str = "") -> Optional[str]:
    """The best role address on the startup's own domain, or None."""
    best, best_rank = None, len(ROLE_ORDER)
    for e in emails:
        local, _, dom = e.partition("@")
        if local in ROLE_ORDER and is_own_domain(dom, site, name):
            rank = ROLE_ORDER.index(local)
            if rank < best_rank:
                best, best_rank = e, rank
    return best


def find(website: str, name: str = "") -> dict:
    """{"status": found|none|unreachable|no_website, "email", "source_url", "pages"}."""
    from processing.page_fetch import fetch

    if not (website or "").strip():
        return {"status": "no_website", "email": None, "source_url": None, "pages": []}
    home = website.strip()
    if "//" not in home:
        home = "https://" + home
    first = fetch(home)
    if not first["ok"]:
        return {"status": "unreachable", "email": None, "source_url": None, "pages": [home]}
    site = first["final_url"]
    pages = [site]
    email = pick(_emails(first["html"], first["text"]), site, name)
    if email:
        return {"status": "found", "email": email, "source_url": site, "pages": pages}

    base = f"{urlparse(site).scheme}://{urlparse(site).netloc}"
    links = []
    for href in re.findall(r'href=["\']([^"\'#?]+)', first["html"] or ""):
        url = urljoin(site, href)
        if urlparse(url).netloc == urlparse(site).netloc and _PAGE_LINK.search(url) and url not in links:
            links.append(url)
    for url in links + [f"{base}/{p}" for p in _PATHS]:
        if len(pages) >= MAX_PAGES:
            break
        if url.rstrip("/") in {p.rstrip("/") for p in pages}:
            continue
        page = fetch(url)
        pages.append(url)
        if not page["ok"]:
            continue
        email = pick(_emails(page["html"], page["text"]), site, name)
        if email:
            return {"status": "found", "email": email, "source_url": page["final_url"], "pages": pages}
    return {"status": "none", "email": None, "source_url": None, "pages": pages}


def apply(startup, result: dict) -> bool:
    """Store a finder result on a startup row. Never overwrites an address a
    person typed or removed. Returns whether anything changed."""
    if startup.contact_status in ("manual", "removed"):
        return False
    if result["status"] == "found":
        startup.contact_email = result["email"]
        startup.contact_source_url = result["source_url"]
        startup.contact_status = "found"
    elif result["status"] == "none" and startup.contact_status != "found":
        startup.contact_email, startup.contact_source_url = None, None
        startup.contact_status = "none"
    startup.contact_checked_at = datetime.utcnow()
    return True


async def find_for(startup_ids: list, progress=lambda p: None, cancelled=lambda: False) -> dict:
    """Job contact_find: run the finder for these startups, one after another."""
    import asyncio
    from database.connection import SessionLocal
    from database.models import Startup

    counts = {"found": 0, "none": 0, "unreachable": 0, "no_website": 0, "skipped": 0}
    loop = asyncio.get_event_loop()
    for i, sid in enumerate(startup_ids):
        if cancelled():
            break
        db = SessionLocal()
        try:
            s = db.get(Startup, sid)
            if s is None or s.contact_status in ("manual", "removed"):
                counts["skipped"] += 1
                continue
            progress({"done": i, "total": len(startup_ids), "name": s.name})
            result = await loop.run_in_executor(None, find, s.website or "", s.name or "")
            counts[result["status"]] = counts.get(result["status"], 0) + 1
            apply(s, result)
            db.commit()
        except Exception as exc:
            logger.warning(f"[ContactFinder] one startup failed: {type(exc).__name__}")
            db.rollback()
        finally:
            db.close()
    progress({"done": len(startup_ids), "total": len(startup_ids)})
    return counts
