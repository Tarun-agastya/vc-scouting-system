"""
A pasted partner email, made safe to send to the company GPT (G3, owner 15 Dec
2026: "strip on the server, then send"). No AI model is involved here — fixed
rules and the spaCy name recogniser, so it works on a server with no local
model.

    stripped, mapping, removed = strip(text, partner="DACHSER")
    answer = restore(cloud_answer, mapping)

What goes, and what it becomes:
  the partner          the use case's partner field, and the company behind
                       every sender address that isn't a free-mail one
                       (max@dachser.com -> "Dachser")                -> [PARTNER]
  other organisations  spaCy ORG spans and names with a legal form
                       (GmbH, AG, SE …)                              -> [COMPANY_n]
  people               stored founders/colleagues, title and role
                       patterns, spaCy PER, and the names in email
                       addresses (max.mustermann@ -> Max Mustermann) -> [PERSON_n]
  contact details      emails, phone numbers, street addresses, web
                       addresses on the partner's domain             -> cut, not restored

`removed` lists every original that was replaced or cut — the request's
private terms, which the web-search guard (processing/query_guard.py) needs,
whatever the model answers.
"""
import re
import unicodedata
from typing import Iterable, List, Optional, Tuple

FREE_MAIL = {"gmail", "googlemail", "gmx", "web", "outlook", "hotmail", "live", "yahoo", "icloud", "me",
             "t-online", "aol", "proton", "protonmail", "posteo", "mailbox", "freenet", "arcor", "mail"}
_EMAIL = re.compile(r"\b([\w.+-]+)@([\w-]+(?:\.[\w-]+)+)\b")
_PHONE = re.compile(r"(?:\+|\b00)\d[\d\s/().-]{6,}\d|\b0\d{2,5}[\s/-]?\d{3,}[\s-]?\d{2,}")
_STREET = re.compile(r"\b[A-ZÄÖÜ][\w.-]*(?:straße|strasse|str\.|weg|platz|allee|gasse|ring|damm|ufer|chaussee)"
                     r"\s+\d+[a-zA-Z]?(?:\s*[-/]\s*\d+[a-zA-Z]?)?(?:,?\s*\d{5}\s+[A-ZÄÖÜ][\w-]+)?", re.I)
_POSTCODE_CITY = re.compile(r"\b\d{5}\s+[A-ZÄÖÜ][a-zäöüß]+\b")
_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.I)
_LEGAL = re.compile(r"\b(?:[A-ZÄÖÜ][\w&.-]*\s){0,3}[A-ZÄÖÜ][\w&.-]*\s"
                    r"(?:GmbH(?:\s?&\s?Co\.?\s?KG)?|AG|SE|KG|KGaA|UG|e\.V\.|Inc\.?|Ltd\.?|LLC|S\.A\.|B\.V\.)\b")
# firm names joined with "&": "Werner & Kollegen", "Müller & Partner", "Schmidt & Söhne", "Bauer & Co. KG"
_AMPERSAND_FIRM = re.compile(r"\b[A-ZÄÖÜ][\w.-]+(?:\s+[A-ZÄÖÜ][\w.-]+){0,2}\s*(?:&|\+)\s*"
                             r"(?:Kollegen|Kolleginnen|Partner(?:in|innen|s)?|Söhne|Sons|Co\.?|Cie\.?|[A-ZÄÖÜ][\w.-]+)"
                             r"(?:\s+(?:GmbH|AG|KG|mbB|PartG|LLP))?\b")
PLACEHOLDER = re.compile(r"\[?(PARTNER|COMPANY|PERSON)(?:_(\d+))?\]?")


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower().replace("ß", "ss"))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def _company_from_domain(domain: str) -> Optional[str]:
    """dachser.com -> Dachser; mail.example-group.de -> Example Group; free-mail -> None."""
    parts = domain.lower().split(".")
    if len(parts) < 2:
        return None
    name = parts[-2]
    if name in FREE_MAIL or len(name) < 3:
        return None
    return " ".join(w.capitalize() for w in name.split("-"))


def _person_from_local(local: str) -> Optional[str]:
    """max.mustermann -> Max Mustermann; info, kontakt, m.mueller -> None."""
    bits = [b for b in re.split(r"[._-]", local) if b]
    if len(bits) != 2 or any(len(b) < 2 or not b.isalpha() for b in bits):
        return None
    return " ".join(b.capitalize() for b in bits)


def _organisations(text: str) -> List[str]:
    out = [m.group(0) for m in _LEGAL.finditer(text)] + [m.group(0) for m in _AMPERSAND_FIRM.finditer(text)]
    try:
        from reasoning.pseudonymize import _recogniser
        nlp = _recogniser()
    except Exception:
        nlp = None
    if nlp is not None:
        for e in nlp(text[:100_000]).ents:
            t = " ".join(e.text.split())
            # not an abbreviation like KI, CO2, ROI, B2B; not a line-spanning fragment
            if (e.label_ == "ORG" and "\n" not in e.text and 3 <= len(t) <= 60
                    and not re.fullmatch(r"[A-ZÄÖÜ0-9]{1,5}", t) and not any(ch.isdigit() for ch in t)):
                out.append(t)
    return out


def strip(text: str, partner: Optional[str] = None, extra: Iterable[str] = ()) -> Tuple[str, dict, list]:
    """(text safe to send, {placeholder: original}, every original removed)."""
    from reasoning.pseudonymize import find_names

    text = text or ""
    mapping, removed = {}, []
    partners = {p for p in [partner, *extra] if p and len(p.strip()) >= 2}

    # names hidden in email addresses, before the addresses are cut
    people = []
    for local, domain in _EMAIL.findall(text):
        company = _company_from_domain(domain)
        if company:
            partners.add(company)
        person = _person_from_local(local)
        if person:
            people.append(person)

    # contact details: cut, never restored
    for rx, label in ((_EMAIL, "[email]"), (_URL, "[web address]"), (_PHONE, "[phone]"),
                      (_STREET, "[address]"), (_POSTCODE_CITY, "[address]")):
        for m in rx.finditer(text):
            removed.append(m.group(0))
        text = rx.sub(label, text)

    def swap(value: str, placeholder: str) -> None:
        nonlocal text
        value = " ".join(value.split()).strip(" ,.;:")
        if not value or len(value) < 2:
            return
        pattern = re.compile(r"(?<![\w])" + r"[\s-]+".join(re.escape(w) for w in value.split()) + r"(?![\w])",
                             re.IGNORECASE)
        if pattern.search(text):
            text = pattern.sub(placeholder, text)
            mapping.setdefault(placeholder, value)
            removed.append(value)

    # the partner first (longest first), then people, then other organisations
    # the name as typed in the request form wins over one read from an address
    for p in sorted(partners, key=lambda v: (v != partner, -len(v), v)):
        swap(p, "[PARTNER]")
    n = 0
    for name in sorted(set(people + find_names(text)), key=len, reverse=True):
        if _fold(name) in {_fold(v) for v in mapping.values()}:
            continue
        n += 1
        before = text
        swap(name, f"[PERSON_{n}]")
        if text == before:
            n -= 1
    k = 0
    for org in sorted(set(_organisations(text)), key=len, reverse=True):
        if "[" in org or _fold(org) in {_fold(v) for v in mapping.values()}:
            continue
        k += 1
        before = text
        swap(org, f"[COMPANY_{k}]")
        if text == before:
            k -= 1
    return text, mapping, list(dict.fromkeys(removed))


def restore(obj, mapping: dict):
    """Put the originals back into the model's answer (strings, lists, dicts)."""
    if not mapping:
        return obj
    if isinstance(obj, str):
        def put(m):
            ph = f"[{m.group(1)}]" if not m.group(2) else f"[{m.group(1)}_{m.group(2)}]"
            return mapping.get(ph, m.group(0))
        return PLACEHOLDER.sub(put, obj)
    if isinstance(obj, list):
        return [restore(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: restore(v, mapping) for k, v in obj.items()}
    return obj
