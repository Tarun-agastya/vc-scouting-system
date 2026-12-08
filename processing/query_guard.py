"""
What may leave the Mac as a web search (Ask HubDrive U2, Nov 2026 plan:
"only the web-search queries that HubDrive wrote and the person clicked").

check(query, private_terms) decides, without a model, whether one query may be
sent. A blocked query is shown struck through with its reasons and is never
sent. Rules:

  - no email address, phone number or web address
  - none of the request's private terms (the partner's name, people's names —
    use_case.breakdown lists them) and not the partner field
  - no founder name stored in HubDrive (a person's name, even when the model
    picked it up from our own data)
  - at most 12 words — a long query is a pasted sentence, not a search

Matching ignores case, accents and punctuation (startup_search.fold), and a
term matches only as whole words, so "Bau" does not block "Baustoffe".
"""
import re
from typing import Iterable, Optional

MAX_WORDS = 12

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?:\+|\b00)\d[\d\s/().-]{6,}\d|\b0\d{2,5}[\s/-]?\d{3,}[\s-]?\d*")
_URL = re.compile(r"https?://|www\.|\b[\w-]+\.(?:com|de|ch|at|eu|io|net|org|ai)\b", re.I)


def _fold(s: str) -> str:
    from processing.startup_search import fold
    return fold(s or "")


def _has_words(text: str, term: str) -> bool:
    t = _fold(term)
    return bool(t) and f" {t} " in f" {_fold(text)} "


_founders_cache: Optional[set] = None


def founder_names(db=None) -> set:
    """Every founder name in HubDrive with at least two words, folded. Read
    once per process; a name added later is caught on the next start."""
    global _founders_cache
    if _founders_cache is not None:
        return _founders_cache
    # Founders live in Startup.raw_data["founders"]; the Founder table is
    # empty (found 8 Dec 2026 — this check matched nothing until then).
    from reasoning.pseudonymize import load_stored_names

    own = db is None
    if own:
        from database.connection import SessionLocal
        db = SessionLocal()
    try:
        names = {f for f in (_fold(n) for n in load_stored_names(db)) if len(f.split()) >= 2}
        _founders_cache = names
        return names
    finally:
        if own:
            db.close()


def check(query: str, private_terms: Iterable[str] = (), founders: Optional[set] = None) -> tuple:
    """(ok, reasons). Reasons are short and shown on the page."""
    q = " ".join((query or "").split())
    reasons = []
    if not q:
        return False, ["empty"]
    if _EMAIL.search(q):
        reasons.append("an email address")
    if _PHONE.search(q):
        reasons.append("a phone number")
    if _URL.search(q):
        reasons.append("a web address")
    for term in private_terms or ():
        term = " ".join(str(term or "").split())
        if len(_fold(term)) >= 3 and _has_words(q, term):
            reasons.append("names the partner or a person from the request")
            break
    folded = f" {_fold(q)} "
    for name in founders if founders is not None else founder_names():
        if f" {name} " in folded:
            reasons.append("a person's name")
            break
    if len(q.split()) > MAX_WORDS:
        reasons.append(f"longer than {MAX_WORDS} words")
    return not reasons, reasons


def guard_all(queries: Iterable[str], private_terms: Iterable[str] = (), founders: Optional[set] = None) -> list:
    """[{"q", "ok", "reasons"}] for each distinct query, in order."""
    out, seen = [], set()
    terms = list(private_terms or ())
    for q in queries or ():
        q = " ".join(str(q or "").split())[:200]
        if not q or q.lower() in seen:
            continue
        seen.add(q.lower())
        ok, reasons = check(q, terms, founders)
        out.append({"q": q, "ok": ok, "reasons": reasons})
    return out
