"""
Read one web page for Ask HubDrive's web search (U2), the contact finder (U4)
and the website watch (U5): the page's HTML and readable text, with a
headless-browser retry for sites that only show their text after JavaScript.

Nothing is sent but the GET request itself; no cookies are kept.
"""
import logging
import re
from typing import Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) HubDrive startup check"
_CF_EMAIL = re.compile(r'<(a|span)[^>]*data-cfemail="([0-9a-fA-F]+)"[^>]*>.*?</\1>', re.S)


def decode_cf_emails(html: str) -> str:
    """Cloudflare hides addresses ("[email protected]"); the real one is
    XOR-encoded in data-cfemail."""
    def decode(m):
        h = m.group(2)
        try:
            key = int(h[:2], 16)
            return "".join(chr(int(h[i:i + 2], 16) ^ key) for i in range(2, len(h), 2))
        except ValueError:
            return m.group(0)
    return _CF_EMAIL.sub(decode, html or "")


def readable(html: str) -> str:
    import trafilatura
    try:
        text = trafilatura.extract(decode_cf_emails(html), include_comments=False, include_tables=True) or ""
    except Exception:
        text = ""
    return " ".join(text.split())


def _render(url: str, timeout_s: float = 20) -> Optional[str]:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(user_agent=UA)
                page.goto(url, timeout=int(timeout_s * 1000), wait_until="networkidle")
                return page.content()
            finally:
                browser.close()
    except Exception as exc:
        logger.debug(f"[PageFetch] render failed for {urlparse(url).netloc}: {type(exc).__name__}")
        return None


def fetch(url: str, *, render_if_empty: bool = True, timeout: float = 12) -> dict:
    """{"ok", "status", "final_url", "html", "text", "error"}. Never raises."""
    import httpx

    out = {"ok": False, "status": None, "final_url": url, "html": "", "text": "", "error": None}
    try:
        r = httpx.get(url, timeout=timeout, follow_redirects=True, headers={"User-Agent": UA})
        out["status"], out["final_url"] = r.status_code, str(r.url)
        if r.status_code >= 400:
            out["error"] = f"HTTP {r.status_code}"
        elif "html" in r.headers.get("content-type", "html"):
            out["html"] = decode_cf_emails(r.text)
            out["text"] = readable(r.text)
            out["ok"] = True
    except Exception as exc:
        out["error"] = type(exc).__name__
    if out["ok"] and render_if_empty and len(out["text"]) < 200:
        html = _render(out["final_url"])
        if html:
            out["html"] = decode_cf_emails(html)
            out["text"] = readable(html) or out["text"]
    return out


def registrable(host_or_url: str) -> str:
    """"www.shop.litherm.de" → "litherm.de"; good enough for DACH/EU domains
    (co.uk-style suffixes keep three parts)."""
    host = urlparse(host_or_url).netloc if "//" in (host_or_url or "") else (host_or_url or "")
    host = host.lower().split(":")[0].strip(".")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "ac", "or", "gv"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def domain_label(host_or_url: str) -> str:
    """"litherm.de" → "litherm"."""
    return registrable(host_or_url).split(".")[0]
