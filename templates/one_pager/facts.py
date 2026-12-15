"""
Fact candidates with provenance — Phase F1 of plans/ONE_PAGER_FACT_INTEGRITY_PLAN.md.

WHY. On 6 Oct 2026 Bliro's page said "Team: 6". The truth is 30-31. The
material held three answers — PitchBook "6 total employees" (stale snapshot),
LinkedIn "Employees – Now: 28", the database record "1-10" — and the model
picked one without anything comparing them. A check that the value exists
*somewhere* ("6" next to "employees") passed, because it does.

So short facts are no longer something to take from the model's JSON. This
module COLLECTS every value every source gives, each tagged with the source's
kind, URL, the text around it and (when known) a date. Deciding between them —
authority, freshness, conflicts — is Phase F2 (`decide`, not here yet).

Deterministic and stdlib-only: regexes, no model, no network, no pipeline
imports (FORMAT.md §7). Fields: team_size, founded, location, funding_total.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional
from urllib.parse import urlparse

FIELDS = ("team_size", "founded", "location", "funding_total")

# ── Source kinds ──────────────────────────────────────────────────────────────
# What kind of page a fact came from. F2 ranks these per field; F1 only labels.
KINDS = ("manual", "deck", "own_imprint", "own_site", "linkedin", "registry",
         "news", "aggregator", "database", "jobboard", "model")

# Domain -> kind for third-party pages. Anything not listed is "news" (an
# article or profile written by someone else).
SOURCE_KIND = {
    "linkedin.com": "linkedin",
    # Company registers: legally filed, authoritative for location and founding.
    "northdata.de": "registry", "northdata.com": "registry", "handelsregister.de": "registry",
    "unternehmensregister.de": "registry", "zefix.ch": "registry", "zefix.admin.ch": "registry",
    "moneyhouse.ch": "registry", "firmenwissen.de": "registry", "firmenabc.at": "registry",
    "companieshouse.gov.uk": "registry", "find-and-update.company-information.service.gov.uk": "registry",
    # Investor/startup databases: snapshot profiles, often years old for headcount.
    "pitchbook.com": "aggregator", "cbinsights.com": "aggregator", "tracxn.com": "aggregator",
    "crunchbase.com": "aggregator", "dealroom.co": "aggregator", "startupintros.com": "aggregator",
    "f6s.com": "aggregator", "owler.com": "aggregator", "zoominfo.com": "aggregator",
    "growjo.com": "aggregator", "leadiq.com": "aggregator", "rocketreach.co": "aggregator",
    "startbase.de": "aggregator", "startupdetector.de": "aggregator", "eu-startups.com": "news",
}

_IMPRINT_PATH = re.compile(r"(impressum|imprint|legal[-_ ]?notice|legal)", re.I)
# Job boards: their company boilerplate is often another company's or simply
# wrong (Atira's: "Headquarters: United States / United Kingdom, Company Size
# 1,000+"). Kind "jobboard" has no tier for any field, so it never counts.
_JOBBOARD = re.compile(r"((^|\.)(jobs?|careers?|karriere|stellen)\.|arbeitnow|workly|stepstone|indeed|"
                       r"glassdoor|kununu|mylearning|welcometothejungle|join\.com|personio|"
                       r"/jobs?/|/careers?/|/stellenangebote/)", re.I)


def domain(url: str) -> str:
    h = urlparse(url if "//" in str(url) else f"//{url}").netloc.lower().split(":")[0]
    return h[4:] if h.startswith("www.") else h


def classify_url(url: str, own_domain: Optional[str] = None) -> str:
    """The kind of a web page: the company's own site / imprint, or a third party's."""
    d = domain(url)
    if own_domain and (d == own_domain or d.endswith("." + own_domain)):
        return "own_imprint" if _IMPRINT_PATH.search(urlparse(url).path) else "own_site"
    for host, kind in SOURCE_KIND.items():
        if d == host or d.endswith("." + host):
            return kind
    if _JOBBOARD.search(d) or _JOBBOARD.search(url or ""):
        return "jobboard"
    return "news"


@dataclass
class Source:
    kind: str
    url: str
    text: str
    date: Optional[str] = None       # ISO date when the source states one (Tavily's published_date)


@dataclass
class Candidate:
    field: str
    value: str                       # normalised: "28", "11–50", "10+", "2022", "München", "EUR 13M"
    raw: str                         # exactly as matched
    kind: str
    url: str
    snippet: str                     # ±80 characters around it, so a person can see the context
    date: Optional[str] = None
    low: Optional[float] = None      # numeric bounds for team_size / funding_total (F2 compares them)
    high: Optional[float] = None

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None and k != "field"}


# ── Patterns ──────────────────────────────────────────────────────────────────
# A WHOLE number: never the first digits of a longer one. "FTE 2030 ≈ 60"
# (REVAMP's plan for 2030) was read as a team of 203 (8 Oct 2026).
_N = r"(?:\d{1,3}(?:[.,]\d{3})+|\d{1,6})(?![\d])"
_RANGE = rf"(?P<a>{_N})(?:\s*(?:-|–|bis|to)\s*(?P<b>{_N}))?(?P<plus>\+)?"
_TEAM_WORD = (r"employees?|mitarbeiter(?:innen|:innen|\*innen)?|mitarbeitende|beschäftigte|"
              r"people|personen|köpfe|team\s*members|teammitglieder|fte|staff")

TEAM_PATTERNS = [
    # "Employees – Now: 28", "Employees: 1-10", "## Employees 6 Employees", "Mitarbeiter: 30"
    re.compile(rf"\b(?:{_TEAM_WORD})\b[\s\-–:#|]*(?:now|aktuell|currently|heute)?[\s:\-–]*"
               rf"(?:(?:ca\.?|circa|approx\.?|about|around|rund|etwa|~)\s*|(?P<over>über|over|more than|mehr als)\s+)?"
               rf"{_RANGE}(?!\s*(?:%|years?|jahre|stunden|hours|mio|million))",
               re.I),
    # "über 30 Mitarbeiter", "more than 50 employees"
    re.compile(rf"(?P<over>über|over|more than|mehr als)\s+{_RANGE}\s*(?:{_TEAM_WORD})\b", re.I),
    # "6 total employees", "11-50 employees", "30+ Mitarbeitende", "team of 12 people"
    re.compile(rf"{_RANGE}\s*(?:total\s+|full[- ]time\s+|feste\s+)?(?:{_TEAM_WORD})\b", re.I),
    re.compile(rf"\bteam\s+(?:of|von|aus)\s+{_RANGE}", re.I),
]

# How sources state a founding year — "founded in", "gegründet", "born in 2023",
# "a 2023 ETH Zurich spin-off" (REEcover, Oct 2026). Shared with research.py.
# NOT "seit"/"since"/"launched": they date when something STARTED — Bliro's
# facts page "ist seit 2026 nur noch ein Feature", "(since June 2026)" gave a
# founding year of 2026 (caught by the F7 audit, Oct 2026).
_FOUNDED_WORDS = (r"(gegründet|gegruendet|founded|gründung|gruendung|established|incorporated|"
                  r"born|spin-?off|spin-?out|ausgründung|ausgruendung|ausgegründet|ausgegruendet)")
FOUNDED_PATTERN = (rf"{_FOUNDED_WORDS}\D{{0,25}}(19|20)\d\d|"
                   rf"(19|20)\d\d\D{{0,30}}{_FOUNDED_WORDS}")
_FOUNDED_RE = re.compile(FOUNDED_PATTERN, re.I)

# A city: one capitalised word, joined to more only by a hyphen or a real
# connector ("Frankfurt am Main", "Garmisch-Partenkirchen", "Bad Tölz"). Not by
# a plain space: German capitalises nouns, and "80802 München Geschäftsführer"
# is a city followed by a job title.
_CITY = (r"(?:(?:Bad|Sankt|St\.)\s)?[A-ZÄÖÜ][a-zäöüß]+"
         r"(?:-[A-ZÄÖÜ][a-zäöüß]+)*(?:\s(?:am|an der|im|ob der|bei)\s[A-ZÄÖÜ][a-zäöüß]+)?")
# Words that look like a city in "X-based" / "based in X" but are not one.
_NOT_CITY = {"cloud", "web", "software", "team", "research", "science", "data", "ai", "app",
             "browser", "subscription", "usage", "evidence", "project", "value", "cost",
             "the", "a", "an", "our", "germany", "europe", "deutschland", "switzerland",
             "schweiz", "austria", "österreich", "eu", "dach", "united", "north", "south",
             "new", "great", "global", "remote", "hybrid"}
LOCATION_PATTERNS = [
    re.compile(rf"\b(?:headquartered|based|located)\s+in\s+(?P<city>{_CITY})"),
    re.compile(rf"\b(?:mit\s+)?sitz\s+in\s+(?P<city>{_CITY})", re.I),
    re.compile(rf"\bheadquarters?\s*[:\-–]\s*(?P<city>{_CITY})", re.I),
    # "Munich-based AI company" — but not "agent-based workflow" (Bliro, Oct 2026):
    # only when a company noun follows within two words.
    re.compile(rf"\b(?P<city>{_CITY})-based\s+(?:[\w-]+\s+){{0,2}}?(?:startup|start-up|company|firm|"
               rf"unternehmen|scale-?up|spin-?off|team|provider|developer|maker|manufacturer|"
               rf"platform|venture|business)"),
    # Structured fields: the record ("City: Zurich"), profile pages ("Stadt: Kempten").
    re.compile(rf"\b(?:city|stadt|ort|hauptsitz)\s*:\s*(?P<city>{_CITY})", re.I),
]
# Postcode + city — only trusted on pages that are an address by nature
# (the company's imprint, a register entry, the record's address field).
# Same line only: "Founded 2024\nHeadquarters: Oslo" read "2024 Headquarters"
# as postcode + town (Resonyx, 14 Oct 2026). An address never breaks there.
POSTCODE_CITY = re.compile(rf"\b(?:D-|CH-|A-)?\d{{4,5}}[ \t]+(?P<city>{_CITY})")
_ADDRESS_KINDS = {"own_imprint", "registry", "manual"}

_MONEY = re.compile(
    r"(?:rais\w*|sammelt|erhält|erhielt|secur\w*|closes?|closed|funding\s+of|finanzierung\s+(?:von|über)|"
    r"(?:seed|series\s+[a-d]|pre-seed)\s+(?:round|runde)\s+of|investment\s+of)\D{0,25}?"
    r"(?P<cur1>[$€£]|eur|usd|chf)?\s?(?P<amt>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>million|millionen|mio\.?|mn|m|k|tausend|bn|billion|mrd\.?)\b\.?\s*"
    r"(?P<cur2>euro|eur|€|usd|dollars?|\$|chf|franken)?",
    re.I)


# ── Extraction ────────────────────────────────────────────────────────────────

def _snip(text: str, start: int, end: int) -> str:
    return " ".join(text[max(0, start - 80): end + 80].split())


def _num(s: str) -> Optional[float]:
    s = s.replace(".", "").replace(",", "") if re.fullmatch(r"\d{1,3}([.,]\d{3})+", s) else s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _team(text: str, src: Source) -> List[Candidate]:
    out = []
    # Longest match wins where patterns overlap ("über 30 Mitarbeiter" is
    # "30+", not also "30").
    matches = sorted((m for pat in TEAM_PATTERNS for m in pat.finditer(text)),
                     key=lambda m: (m.start(), -(m.end() - m.start())))
    taken: List[tuple] = []
    for m in matches:
        if any(m.start() < e and s0 < m.end() for s0, e in taken):
            continue
        taken.append((m.start(), m.end()))
        a, b = _num(m.group("a")), _num(m.group("b")) if m.group("b") else None
        if a is None or a >= 100000 or (1900 <= a <= 2100 and b is None):
            continue                        # a year or an id, not a headcount
        if b is not None and b < a:
            continue
        if m.group("plus") or (m.groupdict().get("over") and b is None):
            value, low, high = f"{int(a)}+", a, None
        elif b is not None:
            value, low, high = f"{int(a)}–{int(b)}", a, b
        else:
            value, low, high = str(int(a)), a, a
        out.append(Candidate("team_size", value, m.group(0).strip(), src.kind, src.url,
                             _snip(text, m.start(), m.end()), src.date, low, high))
    return out


def _founded(text: str, src: Source) -> List[Candidate]:
    out = []
    for m in _FOUNDED_RE.finditer(text):
        years = re.findall(r"(?:19|20)\d\d", m.group(0))
        if years:
            y = years[0]
            out.append(Candidate("founded", y, m.group(0).strip(), src.kind, src.url,
                                 _snip(text, m.start(), m.end()), src.date, float(y), float(y)))
    return out


def _location(text: str, src: Source) -> List[Candidate]:
    out = []
    pats = list(LOCATION_PATTERNS) + ([POSTCODE_CITY] if src.kind in _ADDRESS_KINDS else [])
    for pat in pats:
        for m in pat.finditer(text):
            city = m.group("city").strip()
            if city.split()[0].lower() in _NOT_CITY or len(city) < 3:
                continue
            out.append(Candidate("location", city, m.group(0).strip(), src.kind, src.url,
                                 _snip(text, m.start(), m.end()), src.date))
    return out


_UNIT = {"million": 1e6, "millionen": 1e6, "mio": 1e6, "mio.": 1e6, "mn": 1e6, "m": 1e6,
         "k": 1e3, "tausend": 1e3, "bn": 1e9, "billion": 1e9, "mrd": 1e9, "mrd.": 1e9}
_CUR = {"$": "USD", "usd": "USD", "dollar": "USD", "dollars": "USD", "€": "EUR", "eur": "EUR",
        "euro": "EUR", "£": "GBP", "chf": "CHF", "franken": "CHF"}


def _funding(text: str, src: Source) -> List[Candidate]:
    out = []
    for m in _MONEY.finditer(text):
        amt = _num(m.group("amt"))
        unit = _UNIT.get(m.group("unit").lower().rstrip("."), _UNIT.get(m.group("unit").lower()))
        cur = _CUR.get((m.group("cur1") or m.group("cur2") or "").lower())
        if amt is None or unit is None or not cur:
            continue                            # no currency -> not reliably money
        total = amt * unit
        value = f"{cur} {amt:g}{'M' if unit == 1e6 else 'k' if unit == 1e3 else 'bn'}"
        out.append(Candidate("funding_total", value, m.group(0).strip(), src.kind, src.url,
                             _snip(text, m.start(), m.end()), src.date, total, total))
    return out


_EXTRACTORS = {"team_size": _team, "founded": _founded, "location": _location, "funding_total": _funding}


# Pages that are about ONE company by nature: a fact on them is that company's.
# Everything else ("news": articles, listings, maps, newsletters) can name many
# companies — REEcover's search hit axomap.com, a map of recycling startups, and
# its "11-50 / 21 / 2-10 employees" were the NEIGHBOURS' headcounts.
_SINGLE_COMPANY_KINDS = {"manual", "deck", "own_site", "own_imprint", "linkedin", "registry",
                         "aggregator", "database"}
NAME_WINDOW = 200


# Search snippets glue distant parts of a page together with "..." / "[...]".
# Across that mark is effectively another page: REEcover's axomap snippet read
# "REEcover is an ... 11-50 employees (LinkedIn; ~21 employees visible) ...",
# where the headcounts belonged to other startups on the same map.
_ELISION = re.compile(r"\s(?:\.\.\.|…|\[\.\.\.\]|\[…\])\s")


def _about_the_company(text: str, raw: str, name: str) -> bool:
    i = text.find(raw)
    if i < 0:
        return True
    lo = max([m.end() for m in _ELISION.finditer(text, 0, i)] or [0])
    nxt = _ELISION.search(text, i + len(raw))
    hi = nxt.start() if nxt else len(text)
    window = text[max(lo, i - NAME_WINDOW): min(hi, i + len(raw) + NAME_WINDOW)]
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", window, re.I) is not None


def extract_candidates(sources: List[Source], name: Optional[str] = None) -> Dict[str, List[Candidate]]:
    """
    Every value every source gives for each field, in source order, with
    exact duplicates (same field, value, source URL) collapsed. With `name`,
    a fact on a multi-company page (kind "news") only counts if the company's
    name is within NAME_WINDOW characters of it.
    """
    out: Dict[str, List[Candidate]] = {f: [] for f in FIELDS}
    seen = set()
    for src in sources:
        text = src.text or ""
        if not text.strip():
            continue
        for f, fn in _EXTRACTORS.items():
            for c in fn(text, src):
                if name and src.kind not in _SINGLE_COMPANY_KINDS and not _about_the_company(text, c.raw, name):
                    continue
                key = (c.field, c.value.lower(), c.url)
                if key not in seen:
                    seen.add(key)
                    out[f].append(c)
    return out


def manual_sources(manual: dict) -> List[Source]:
    """Your own input, as a source of the highest kind — written so the
    patterns above read it the same way as any other source."""
    lines = []
    if manual.get("team_size"):
        lines.append(f"Employees: {manual['team_size']}")
    if manual.get("founded"):
        lines.append(f"Founded {manual['founded']}")
    if manual.get("location"):
        lines.append(f"Headquarters: {manual['location']}")
    return [Source("manual", "manual:your-input", "\n".join(lines))] if lines else []


def to_yaml(cands: Dict[str, List[Candidate]]) -> dict:
    """For the one-pager's `fact_candidates:` block — only fields with candidates."""
    return {f: [c.to_dict() for c in cs] for f, cs in cands.items() if cs}


# The same city in two languages is not a disagreement.
_CITY_SAME = {"munich": "münchen", "muenchen": "münchen", "zurich": "zürich", "zuerich": "zürich",
              "cologne": "köln", "koeln": "köln", "vienna": "wien", "nuremberg": "nürnberg",
              "nuernberg": "nürnberg", "hanover": "hannover", "geneva": "genf", "basle": "basel",
              "brunswick": "braunschweig", "duesseldorf": "düsseldorf", "frankfurt": "frankfurt am main"}


def value_key(field: str, value: str) -> str:
    v = " ".join(str(value).split()).lower()
    return _CITY_SAME.get(v, v) if field == "location" else v


def disagreements(cands: Dict[str, List[Candidate]]) -> Dict[str, List[str]]:
    """Fields where sources give more than one distinct value (F1 only REPORTS
    this; F2 decides). Team sizes count as distinct when their ranges don't
    overlap, so "11–50" and "28" agree but "6" and "28" don't."""
    out = {}
    for f, cs in cands.items():
        if f == "team_size":
            groups: List[Candidate] = []
            for c in cs:
                if not any(_overlap(c, g) for g in groups):
                    groups.append(c)
            if len(groups) > 1:
                out[f] = sorted({c.value for c in groups})
        else:
            vals = {value_key(f, c.value) for c in cs}
            if len(vals) > 1:
                out[f] = sorted({c.value for c in cs})
    return out


def _overlap(a: Candidate, b: Candidate) -> bool:
    al, ah = a.low or 0, a.high if a.high is not None else float("inf")
    bl, bh = b.low or 0, b.high if b.high is not None else float("inf")
    return al <= bh and bl <= ah


# ── Phase F2: decide by rule ──────────────────────────────────────────────────
# Which kind of source wins, per field (lower tier = more authoritative).
# Kinds not listed for a field can't establish it at all.
TIERS = {
    "team_size": {"manual": 0, "deck": 1, "own_site": 1, "own_imprint": 1, "linkedin": 2,
                  "news_fresh": 3, "registry": 4, "news": 5, "aggregator": 5, "database": 6},
    "founded":   {"manual": 0, "own_imprint": 1, "registry": 1, "deck": 2, "own_site": 2,
                  "news": 3, "news_fresh": 3, "linkedin": 3, "aggregator": 4, "database": 5},
    "location":  {"manual": 0, "own_imprint": 1, "registry": 2, "deck": 3, "own_site": 3,
                  "linkedin": 4, "news": 5, "news_fresh": 5, "aggregator": 6, "database": 7},
}
# The weakest tier that may still decide a CONFLICT on its own. Below it, a
# disagreement leaves the field empty for a person to settle.
CONFLICT_MAX_TIER = {"team_size": 3, "founded": 3, "location": 3}
# Kinds that may NOT print a value when they are the only source for it.
NOT_ALONE = {"team_size": {"database"}, "founded": set(), "location": set()}
FRESH_DAYS = 365

_KIND_LABEL = {"manual": "your input", "deck": "the pitch deck", "own_site": "the company's website",
               "own_imprint": "the company's Impressum", "linkedin": "LinkedIn", "registry": "a company register",
               "news": "a third-party page", "news_fresh": "a recent third-party page",
               "aggregator": "an investor database (often outdated)", "database": "the HubDrive database record",
               "jobboard": "a job board (not used for facts)",
               "model": "the model's draft"}


def kind_label(kind: str) -> str:
    return _KIND_LABEL.get(kind, kind)


def _effective_kind(c: Candidate, today=None) -> str:
    """News is only 'fresh' when it carries a date within FRESH_DAYS."""
    if c.kind != "news" or not c.date:
        return c.kind
    from datetime import date, datetime
    try:
        d = datetime.fromisoformat(str(c.date)[:10]).date()
    except ValueError:
        return c.kind
    return "news_fresh" if ((today or date.today()) - d).days <= FRESH_DAYS else "news"


def tier(field: str, c: Candidate) -> int:
    return TIERS[field].get(_effective_kind(c), 99)


@dataclass
class Decision:
    field: str
    value: Optional[str]                     # what the page prints (None = unknown)
    chosen: Optional[Candidate] = None
    alternatives: List[Candidate] = field(default_factory=list)
    conflict: bool = False
    approximate: bool = False                # printed with "ca." because sources disagree
    reason: str = ""                         # agreed | single | outranks | conflict | weak | none | manual

    def to_yaml(self) -> dict:
        out = {"value": self.value, "reason": self.reason, "conflict": self.conflict}
        if self.chosen is not None:
            out["source"] = {"kind": self.chosen.kind, "url": self.chosen.url, "snippet": self.chosen.snippet}
        if self.alternatives:
            out["alternatives"] = [{"value": a.value, "kind": a.kind, "url": a.url} for a in self.alternatives]
        return out


def _same(field: str, a: Candidate, b: Candidate) -> bool:
    if field == "team_size":
        return _overlap(a, b)
    if field == "founded":
        ya, yb = re.findall(r"(?:19|20)\d\d", a.value), re.findall(r"(?:19|20)\d\d", b.value)
        return bool(ya and yb and ya[0] == yb[0])
    return value_key(field, a.value) == value_key(field, b.value)


def decide(field: str, cands: List[Candidate]) -> Decision:
    """
    The value the page prints for `field`, by rule — never by the model alone.

      * your input always wins;
      * candidates that agree form a group; each group is as strong as its
        best-ranked source (TIERS);
      * one group only -> printed (unless its only support can't stand alone);
      * several groups -> printed only if the best group strictly outranks all
        others AND is at most CONFLICT_MAX_TIER; team size then gets "ca.";
        otherwise nothing is printed and a person decides.
    Bliro (Oct 2026): LinkedIn 28 vs PitchBook 6 + database 1–10 -> "ca. 28".
    """
    # Kinds with no tier for this field (job boards, …) can't establish it at all.
    real = [c for c in cands if c.kind != "model" and c.field == field and tier(field, c) < 99]
    model = [c for c in cands if c.kind == "model" and c.field == field]
    manual = [c for c in real if c.kind == "manual"]
    if manual:
        return Decision(field, manual[0].value, manual[0],
                        [c for c in real if c is not manual[0] and not _same(field, c, manual[0])],
                        False, False, "manual")
    if not real:
        return Decision(field, None, reason="none")

    groups: List[List[Candidate]] = []
    for c in sorted(real, key=lambda c: tier(field, c)):
        for g in groups:
            if any(_same(field, c, x) for x in g):
                g.append(c)
                break
        else:
            groups.append([c])
    ranked = sorted(groups, key=lambda g: (min(tier(field, c) for c in g), -len(g)))
    top = ranked[0]
    top_tier = min(tier(field, c) for c in top)
    best = min(top, key=lambda c: (tier(field, c), -(c.low or 0)))
    others = [c for g in ranked[1:] for c in g]

    # The model's own wording for the winning value (page language, qualifiers
    # like "2023 (Forschungsstart)") when it agrees with the sources.
    value = best.value
    for m in model:
        if _same(field, m, best):
            value = m.value
            break

    if len(ranked) == 1:
        kinds = {_effective_kind(c) for c in top}
        if kinds <= NOT_ALONE[field]:
            return Decision(field, None, best, top[1:], False, False, "weak")
        return Decision(field, value, best, [], False, False, "agreed" if len(top) > 1 else "single")

    second_tier = min(tier(field, c) for c in ranked[1])
    if top_tier < second_tier and top_tier <= CONFLICT_MAX_TIER[field]:
        return Decision(field, value, best, others, True, field == "team_size", "outranks")
    return Decision(field, None, None, [c for g in ranked for c in g], True, False, "conflict")


def model_candidates(drafted: dict, sources: List[Source]) -> List[Candidate]:
    """
    The model's meta values as candidates of kind "model" (never printed on
    their own). A location the model gives that appears in the company's OWN
    words (deck, website, Impressum) also becomes a candidate of that kind —
    decks rarely say "based in", they just say "Isny".
    """
    out = []
    for f in ("team_size", "founded", "location"):
        v = (drafted or {}).get(f)
        if not v:
            continue
        nums = [float(n) for n in re.findall(r"\d+", str(v))]
        out.append(Candidate(f, str(v), str(v), "model", "model:draft", "", None,
                             nums[0] if nums else None, (nums[-1] if nums else None)))
        if f == "location":
            keys = {value_key("location", v)} | {k for k, s in _CITY_SAME.items() if s == value_key("location", v)}
            for src in sources:
                # Not the imprint: it names the registry COURT's city too ("Amtsgericht
                # München" on Atira's, whose address is Gräfelfing). Its address is
                # read by POSTCODE_CITY instead.
                if src.kind not in ("deck", "own_site"):
                    continue
                for k in keys:
                    m = re.search(rf"(?<!\w){re.escape(k)}(?!\w)", src.text or "", re.I)
                    if m:
                        out.append(Candidate(f, str(v), m.group(0), src.kind, src.url,
                                             _snip(src.text, m.start(), m.end()), src.date))
                        break
    return out


# ── Phase F3: figures in the prose, checked in context ───────────────────────
# A bare-digit check passes "6 employees" because "6 bis 8 Stunden" exists.
# Here each figure must be found in a source NEXT TO the same thing: a shared
# content word, or the same unit. The page is often German while the sources
# are English, so units and common KPI nouns are mapped to one key.
_FIG_NUM = re.compile(r"(?<![\w.,])\d(?:[\d.,]*\d)?")      # "17.5" in "$17.5M"; not the 2 in "CO2"
_EQUIV = {
    "%": "pct", "prozent": "pct", "percent": "pct", "pct": "pct", "procent": "pct",
    "t": "tonne", "tonnen": "tonne", "tonne": "tonne", "tons": "tonne", "ton": "tonne", "tonnes": "tonne",
    "€": "eur", "eur": "eur", "euro": "eur", "$": "usd", "usd": "usd", "dollar": "usd", "dollars": "usd",
    "chf": "chf", "franken": "chf",
    "stunden": "hour", "stunde": "hour", "std": "hour", "h": "hour", "hours": "hour", "hour": "hour",
    "minuten": "minute", "minute": "minute", "minutes": "minute", "min": "minute",
    "tage": "day", "tagen": "day", "tag": "day", "days": "day", "day": "day",
    "wochen": "week", "woche": "week", "weeks": "week", "week": "week",
    "monate": "month", "monaten": "month", "monat": "month", "months": "month", "month": "month",
    "jahre": "year", "jahren": "year", "jahr": "year", "years": "year", "year": "year",
    "mio": "million", "millionen": "million", "million": "million", "millions": "million", "m": "million",
    "mrd": "billion", "milliarden": "billion", "billion": "billion", "bn": "billion",
    "kwh": "kwh", "mwh": "mwh", "gwh": "gwh", "kw": "kw", "mw": "mw",
    "fach": "times", "mal": "times", "x": "times", "times": "times",
    "kunden": "customer", "kunde": "customer", "customers": "customer", "customer": "customer",
    "clients": "customer", "client": "customer",
    "mitarbeiter": "employee", "mitarbeitende": "employee", "employees": "employee", "employee": "employee",
    "nutzer": "user", "users": "user", "user": "user",
    "patente": "patent", "patent": "patent", "patents": "patent",
    "standorte": "site", "sites": "site", "locations": "site",
    "emissionen": "emission", "emissions": "emission", "co2": "emission", "co₂": "emission",
    "kosten": "cost", "costs": "cost", "cost": "cost", "einsparung": "saving", "savings": "saving",
    "umsatz": "revenue", "revenue": "revenue", "conversion": "conversion", "konversion": "conversion",
    "effizienz": "efficiency", "efficiency": "efficiency", "energie": "energy", "energy": "energy",
    "wasser": "water", "water": "water", "abfall": "waste", "waste": "waste", "reststoffe": "waste",
    "pilot": "pilot", "piloten": "pilot", "pilotprojekte": "pilot", "pilots": "pilot",
    "loi": "loi", "lois": "loi", "absichtserklärungen": "loi",
}
_STOP = set("""der die das und oder mit von für auf ist sind wird werden eine einer einen dem den des
im in zu bei aus über pro als auch nur bis um the and or with for of on is are was were a an to in
at by from per as also only up than more mehr this that these diese dieser dieses durch ihre their its
sein seine einem""".split())


def _key(tok: str) -> Optional[str]:
    t = tok.lower().strip(".,;:()[]\"'")
    if t in _EQUIV:
        return _EQUIV[t]
    if len(t) < 4 or t in _STOP or not re.search(r"[a-zäöüß]", t):
        return None
    return t[:6]                                  # crude stem: "conversion"/"conversions"


def _keys(text: str) -> set:
    toks = re.findall(r"[%€$₂]|[A-Za-zÄÖÜäöüß₂]+", text)
    return {k for k in (_key(t) for t in toks) if k}


def _unit_after(text: str, end: int) -> Optional[str]:
    m = re.match(r"\s*([%€$]|[A-Za-zÄÖÜäöüß₂]+)", text[end:end + 20])
    return _EQUIV.get(m.group(1).lower()) if m else None


_SCALE = re.compile(r"\s?(k|K|Tsd\.?|tsd\.?|Mio\.?|Mrd\.?|M|Mn|million|Million|Millionen|bn|billion)(?![A-Za-zäöü])")
_SCALE_X = {"k": 1e3, "tsd": 1e3, "mio": 1e6, "m": 1e6, "mn": 1e6, "million": 1e6, "millionen": 1e6,
            "mrd": 1e9, "bn": 1e9, "billion": 1e9}


def _digit_forms(raw: str, text: str, end: int) -> set:
    """The ways a source number can be written out: its digits, and — when
    "k", "Tsd.", "Mio." … follows — the full value too. A deck's "30k € ACV"
    is the draft's "30.000 €" (Swiftron, 9 Dec 2026: flagged as missing)."""
    forms = {re.sub(r"\D", "", raw)}
    m = _SCALE.match(text[end:end + 12])
    if m:
        x = _SCALE_X.get(m.group(1).lower().rstrip("."), 0)
        num = raw.replace(".", "").replace(",", ".") if re.search(r",\d{1,2}$", raw) else raw.replace(",", "")
        try:
            v = float(num) * x
            if v and abs(v - round(v)) < 1e-6:
                forms.add(str(int(round(v))))
        except ValueError:
            pass
    return forms


@dataclass
class FigureIssue:
    number: str
    sentence: str
    problem: str                                  # missing | context | unit | third_party
    detail: str = ""


_THIRD_PARTY = {"news", "news_fresh", "aggregator", "database", "linkedin"}


def check_figures(text: str, sources: List[Source]) -> List[FigureIssue]:
    """Every figure in `text` (one section), checked against the sources in context."""
    issues = []
    for sent in re.split(r"(?<=[.!?])\s+", text or ""):
        for m in _FIG_NUM.finditer(sent):
            raw = m.group(0)
            digits = re.sub(r"\D", "", raw)
            if not digits:
                continue
            # Part of a name, not a figure: "Industrie 4.0", "Web 3.0", "Version 2".
            if re.search(r"(industrie|industry|web|version|v)\s*$", sent[max(0, m.start() - 12): m.start()], re.I):
                continue
            is_year = bool(re.fullmatch(r"(19|20)\d\d", raw))
            unit = _unit_after(sent, m.end())
            sent_keys = _keys(sent[:m.start()] + " " + sent[m.end():]) - {unit}
            hits = []                             # (source, window, ok_context, unit_ok)
            for src in sources:
                st = src.text or ""
                for sm in _FIG_NUM.finditer(st):
                    if digits not in _digit_forms(sm.group(0), st, sm.end()):
                        continue
                    win = st[max(0, sm.start() - 120): sm.end() + 120]
                    scale = _SCALE.match(st[sm.end(): sm.end() + 12])
                    # "30k €": the unit comes after the scale word
                    src_unit = _unit_after(st, sm.end() + (scale.end() if scale and digits != re.sub(r"\D", "", sm.group(0)) else 0))
                    unit_ok = (unit is None or src_unit == unit
                               or unit in _keys(st[sm.end(): sm.end() + 25])
                               or unit in _keys(st[max(0, sm.start() - 2): sm.start()]))   # "$17.5M"
                    shared = sent_keys & _keys(win)
                    hits.append((src, win, bool(shared) or (unit is not None and src_unit == unit), unit_ok))
            if not hits:
                issues.append(FigureIssue(raw, sent, "missing", "in no source — possibly calculated by the model"))
                continue
            good = [h for h in hits if h[2] and h[3]]
            if not good:
                if unit and not any(h[3] for h in hits):
                    issues.append(FigureIssue(raw, sent, "unit",
                                              f"the sources give {raw} only with another unit"))
                else:
                    ex = " ".join(hits[0][1].split())[:140]
                    issues.append(FigureIssue(raw, sent, "context",
                                              f"appears in a source, but about something else: “…{ex}…”"))
                continue
            if all(h[0].kind in _THIRD_PARTY for h in good) and not is_year:
                where = sorted({(domain(h[0].url) if str(h[0].url).startswith("http") else kind_label(h[0].kind))
                                for h in good})
                issues.append(FigureIssue(raw, sent, "third_party", "only from " + ", ".join(where)))
    return issues
