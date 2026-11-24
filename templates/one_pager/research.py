"""
Research for one-pagers built from the HubDrive database (no pitch deck).

The database record is a lead, not a source — too thin to write a one-pager
from, and sometimes wrong (see sitereader.py). So this works from what a
one-pager NEEDS (FORMAT.md) and goes looking for whatever is missing:

  REQUIREMENTS — each item a one-pager needs, how to tell whether the
  material already covers it (a transparent pattern check — no model call,
  no credits), and the web search that fills the gap.

Order, cheapest and most reliable first:
  1. the record (lead) and its source article, cut to the paragraphs that
     name the company (free);
  2. the company's own website — homepage, about/team/product pages and the
     Impressum (free). Missing from the record? Found from the first search's
     results, but only a domain that IS the company's name;
  3. web searches ONLY for the items still uncovered, through the guarded
     cache -> SearXNG -> Exa/Tavily/Serper path, at most MAX_PAID_SEARCHES per startup;
  4. whatever is still missing is reported item by item, so a person knows
     exactly what to add in "Your input" — never filled with a guess.

Same isolation contract as the rest of this tool: no pipeline imports, no
database access (the API hands the record over as a JSON file).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import facts
import identity
import sitereader
import websearch

# More than the deck flow's 2: here the web is the main source, not a
# supplement. Still per startup, still under the monthly cap and the pipeline
# reserve in websearch.py.
MAX_PAID_SEARCHES = int(os.environ.get("ONEPAGER_RECORD_MAX_SEARCHES", "4"))

_FIG = r"\d[\d.,]*\s*(%|prozent|percent|t\b|tonnen|tons?|kwh|mwh|gwh|€|eur|euro|chf|\$|mio|million|x\b|-?fach|stunden|hours|minuten|minutes|tage|days)"

# Shared with facts.py, which owns it (one definition of "a founding year").
FOUNDED_PATTERN = facts.FOUNDED_PATTERN

# key, label (shown to a person), coverage pattern (de + en), query, where it lands
REQUIREMENTS = [
    {"key": "product", "label": "What the product is and how it works",
     "pattern": r"(platform|plattform|software|technolog|verfahren|process|develops|entwickelt|"
                r"system|solution|lösung|produkt|product|anlage|device|gerät)",
     "query": "{name} product technology how it works", "section": "loesung"},
    {"key": "figures", "label": "Concrete figures for 'Mehrwerte' (savings, %, volumes)",
     "pattern": _FIG,
     "query": "{name} results savings percent impact", "section": "mehrwerte"},
    {"key": "competition", "label": "Competitors or the usual alternative",
     "pattern": r"(wettbewerb|competitor|konkurren|alternative|im gegensatz|unlike|compared to|"
                r"instead of|anstatt|statt |herkömmlich|conventional|traditional)",
     "query": "{name} competitors alternatives", "section": "usp"},
    {"key": "traction", "label": "Customers, pilots, partners or other traction",
     "pattern": r"(kunde|customer|client|pilot|partner|\bloi\b|absichtserkl|referenz|reference|"
                r"nutzer|users|deployed|im einsatz|auftrag|contract|award|preis gewonnen|won)",
     "query": "{name} customers pilot partners", "section": "zielgruppe"},
    {"key": "business_model", "label": "Business model (what is sold, to whom)",
     "pattern": r"(pricing|preis|price|abo|subscription|lizenz|licen[cs]|saas|verkauf|verkauft|"
                r"sells|sale|leasing|fee|gebühr|per month|pro monat|revenue|umsatz|b2b|b2c)",
     "query": "{name} business model pricing", "section": "geschaeftsmodell"},
    {"key": "background", "label": "Founders' background, history, funding or awards ('Prestige')",
     "pattern": r"(gründer|founder|ausgründung|spin-?off|investor|finanzierung|funding|seed|series [a-d]\b|"
                r"\brais(ed|es)\b|award|auszeichnung|gewinner|winner|accelerator|inkubator|incubator)",
     "query": "{name} founders background funding investors", "section": "prestige"},
    {"key": "founded", "label": "Founding year",
     "pattern": FOUNDED_PATTERN,
     "query": "{name} founded year founders", "section": "meta"},
    {"key": "location", "label": "Location",
     "pattern": r"(\b\d{4,5}\s+[A-ZÄÖÜ][a-zäöüß]+|headquarter|based in|sitz in|mit sitz|standort|"
                r"located in|aus [A-ZÄÖÜ][a-zäöüß]+\b)",
     "query": "{name} startup founded founders location team", "section": "meta"},
    {"key": "team", "label": "Team size",
     "pattern": r"(\b\d+\s*(mitarbeit|employees|people|personen|köpfe|team members|fte)|"
                r"team (of|von|aus) \d+|\d+\s*[-–]\s*\d+\s*(employees|mitarbeiter))",
     "query": "{name} team size employees", "section": "meta"},
]


# The first search for every startup: the facts a record most often lacks.
FACTS_QUERY = "{name} startup founded founders location team"
TEAM_QUERY = "{name} linkedin employees"


def coverage(text: str) -> Dict[str, bool]:
    t = text or ""
    return {r["key"]: bool(re.search(r["pattern"], t, re.I)) for r in REQUIREMENTS}


def _label(key: str) -> str:
    return next(r["label"] for r in REQUIREMENTS if r["key"] == key)


@dataclass
class Research:
    name: str
    website: Optional[str] = None
    website_via: Optional[str] = None          # "database" | "web search" | "your input"
    site: Optional[sitereader.SiteRead] = None
    article_url: Optional[str] = None
    article: str = ""
    web: Optional[websearch.SearchReport] = None
    covered: Dict[str, bool] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    record: dict = field(default_factory=dict)
    rejected: List[tuple] = field(default_factory=list)      # (url, reason) — F5
    warnings: List[str] = field(default_factory=list)        # first in open_questions

    @property
    def missing(self) -> List[str]:
        return [k for k, ok in self.covered.items() if not ok]

    @property
    def summary(self) -> dict:
        return {"covered": [k for k, ok in self.covered.items() if ok],
                "missing": self.missing,
                "website_found_via": self.website_via,
                "searches": {"paid": self.web.paid if self.web else 0,
                             "cached": self.web.cached if self.web else 0,
                             "free": self.web.free if self.web else 0}}


def record_text(rec: dict) -> str:
    """The database record as a lead block for the model. Founders and tags
    are left out on purpose: they are the fields most often wrong in practice
    (a politician listed as Atira's founder; "Investment, Security" as
    REEcover's tags), and a one-pager doesn't print either."""
    lines = []
    for key, label in (("name", "Name"), ("short_description", "Short description"),
                       ("description", "Description"), ("industry", "Industry"),
                       ("business_model", "Business model"), ("city", "City"),
                       ("country", "Country"), ("address", "Address"),
                       ("founded_year", "Founded"), ("employee_count", "Employees"),
                       ("funding_stage", "Funding stage"), ("total_funding_usd", "Total funding (USD)")):
        v = rec.get(key)
        if v not in (None, "", []):
            lines.append(f"{label}: {v}")
    return "\n".join(lines)


def spelling_variants(name: str, text: str) -> List[str]:
    """Other spellings of a one-word name in the record's own source text.
    Portfolio pages have typos: UnternehmerTUM's tile is headed "aquiAIo" and
    its text says "aquAIo" — the real name (its domain was aquaio.de). Near
    spellings only: same first two letters, 85% similar."""
    import difflib

    n = sitereader.norm_name(name)
    if len(n) < 5 or len(str(name).split()) > 1:
        return []
    out = set()
    for w in re.findall(r"\w[\w.-]*\w", text or ""):
        nw = sitereader._norm(w)
        if nw != n and len(nw) >= 4 and nw[:2] == n[:2] and difflib.SequenceMatcher(None, nw, n).ratio() >= 0.85:
            out.add(w)
    return sorted(out)


def run(rec: dict, *, website: Optional[str] = None, website_via: str = "your input",
        allow_web: bool = True, allow_paid: bool = True, log=print) -> Research:
    """Gather the material for one startup. Never raises."""
    name = str(rec.get("name") or "").strip()
    res = Research(name=name, record=rec)

    # 1. Website: yours > the record's (if it really is the company's own) > search.
    if website:
        res.website, res.website_via = website, website_via
    elif rec.get("website") and sitereader.is_official_domain(rec["website"], name):
        res.website, res.website_via = rec["website"], "database"
    # "Invoice-Converter.com" (no scheme) reads fine as a domain but can't be
    # fetched — the logo lookup and the site reader both need a full URL.
    if res.website and not re.match(r"^https?://", str(res.website), re.I):
        res.website = "https://" + str(res.website).strip().lstrip("/")

    # 2. The source article behind the record, name-filtered. A record whose
    # "website" is really an article about the company (Atira's) counts too.
    # Its links are the first (free) place to find a missing website.
    for u in (rec.get("source_url"), rec.get("website")):
        if u and u != res.website and str(u).startswith("http") and not res.article:
            text, links = sitereader.read_article(u, name)
            if text:
                res.article_url, res.article = u, text
            if not res.website:
                found = sitereader.discover_website(name, links)
                if found:
                    res.website, res.website_via = found, "a link in the source article"
                    log(f"✓ Website found in the source article: {found}")

    # 3. First search round: the company facts. Also how a missing website is
    # found — and if that round didn't turn it up, one search asking for it.
    if allow_web:
        res.web = websearch.search(name, [FACTS_QUERY.format(name=name)], res.website,
                                   allow_paid=allow_paid, max_paid=MAX_PAID_SEARCHES)
        if not res.website:
            hint = " ".join(str(rec.get(k) or "") for k in ("city", "industry")).strip()
            for q in ([] if sitereader.discover_website(name, websearch.all_result_urls(res.web))
                      else [f"{name} {hint} official website".replace("  ", " ")]):
                websearch.search(name, [q], None, allow_paid=allow_paid,
                                 max_paid=MAX_PAID_SEARCHES, rep=res.web)
            found = sitereader.discover_website(name, websearch.all_result_urls(res.web))
            if found:
                res.website, res.website_via = found, "web search"
                websearch.rebuild(res.web, name, found)
                log(f"✓ Website found via web search: {found}")

    # 3b. The name found nothing, but the source text spells it another way:
    # one search for that spelling. The page keeps the record's name — only a
    # person renames — but is told about the other spelling.
    variants = spelling_variants(name, " ".join(
        [str(rec.get(k) or "") for k in ("source_excerpt", "short_description", "description")] + [res.article]))
    for v in variants[:1]:
        res.warnings.append(f"The source also writes the name as '{v}'. If that is the company's real "
                            f"name, correct the name and regenerate.")
        if allow_web and not res.web.results and not res.website:
            log(f"• Nothing found for '{name}' — searching the source's other spelling '{v}'")
            websearch.search(v, [FACTS_QUERY.format(name=v)], None, allow_paid=allow_paid,
                             max_paid=MAX_PAID_SEARCHES, rep=res.web)
            found = sitereader.discover_website(v, websearch.all_result_urls(res.web))
            if found:
                res.website, res.website_via = found, f"web search for '{v}'"
                websearch.rebuild(res.web, name, found)
                log(f"✓ Website found via web search: {found}")

    # 4. The company's own site (free, the richest source).
    if res.website:
        res.site = sitereader.read_site(res.website)
        if res.site.ok:
            log(f"✓ Website read: {len(res.site.pages)} page(s), {len(res.site.text)} characters")
        else:
            res.notes.append(res.site.note or "The website could not be read.")
            log(f"! {res.site.note}")
    else:
        res.notes.append("No official website found (the record has none, and no search result's "
                         "domain matches the company name). Add it in 'Your input' and regenerate.")
        log("! No official website found")

    # 5. Search only for what is still missing, most important first.
    res.covered = coverage(material(rec, res))
    if allow_web and res.missing:
        queries = []
        for r in REQUIREMENTS:
            q = r["query"].format(name=name)
            if r["key"] in res.missing and q not in queries and q not in res.web.queries:
                queries.append(q)
        if queries:
            log(f"• Researching gaps: {', '.join(_label(k) for k in res.missing)}")
            websearch.search(name, queries, res.website, allow_paid=allow_paid,
                             max_paid=MAX_PAID_SEARCHES, rep=res.web)
        res.covered = coverage(material(rec, res))
    # F5: drop third-party pages that name the company but carry none of its
    # identity anchors (its domain, its city, words it uses about itself).
    _identity_filter(res, rec, log)

    # F4: team size unsettled (sources disagree, or only an investor database or
    # our record says anything)? One more search, for LinkedIn's live count —
    # inside the same per-startup cap.
    if allow_web and res.web is not None:
        team = facts.decide("team_size", facts.extract_candidates(sources(res), name)["team_size"])
        weak = team.reason in ("conflict", "weak", "none") or (
            team.chosen is not None and team.chosen.kind in ("aggregator", "database"))
        q = TEAM_QUERY.format(name=name)
        if weak and q not in res.web.queries:
            log("• Team size unsettled — one search for LinkedIn's count")
            websearch.search(name, [q], res.website, allow_paid=allow_paid,
                             max_paid=MAX_PAID_SEARCHES, rep=res.web)
            _identity_filter(res, rec, log)
    if res.web:
        res.notes.extend(res.web.notes)
        if not res.website and not res.web.results and res.web.queries:
            res.warnings.insert(0,
                f"Next to nothing about {name} exists online: no website, and no search result "
                f"names it{'' if res.web.paid else ' (free search only)'}. The company may have "
                f"closed or been renamed — check that it still exists before using this page.")
    return res


def anchors_for(res: Research, rec: dict) -> "identity.Anchors":
    pages = list(res.site.pages) if (res.site and res.site.ok) else []
    own, urls = [t for _, t in pages], [u for u, _ in pages]
    if not own:     # no own site: the record's description is the only self-description
        own = [str(rec.get("short_description") or ""), str(rec.get("description") or "")]
        urls = None
    return identity.build(res.name, res.website, own, [rec.get("city")], urls)


def _identity_filter(res: Research, rec: dict, log) -> None:
    anchors = anchors_for(res, rec)
    if res.web is not None:
        for url, why in websearch.apply_identity(res.web, res.name, anchors):
            res.rejected.append((url, why))
    if res.article:
        ok, why = identity.check(res.article, res.article_url, anchors)
        if not ok:
            res.rejected.append((res.article_url, why))
            res.article, res.article_url = "", None
    if res.rejected:
        log(f"• Identity check rejected {len(res.rejected)} page(s) as not about {res.name}")


def sources(res: Research) -> List["facts.Source"]:
    """Every source research gathered, one by one and labelled by kind — for
    facts.extract_candidates, so each fact keeps where it came from."""
    # The domain the site actually lives on (after redirects), so its own pages
    # are "own_site"/"own_imprint", never third-party.
    own = (facts.domain(res.site.url) if (res.site and res.site.ok) else None) or \
        (facts.domain(res.website) if res.website else None)
    out = []
    if res.record and res.record.get("id"):          # website-only runs have no record
        out.append(facts.Source("database", f"hubdrive://startup/{res.record.get('id')}",
                                record_text(res.record)))
    if res.article:
        out.append(facts.Source(facts.classify_url(res.article_url, own), res.article_url, res.article))
    if res.site and res.site.ok:
        for url, text in res.site.pages:
            out.append(facts.Source(facts.classify_url(url, own), url, text))
    if res.web:
        out.extend(web_sources(res.web, own))
    return out


def web_sources(web: "websearch.SearchReport", own: Optional[str]) -> List["facts.Source"]:
    return [facts.Source(facts.classify_url(r["url"], own), r["url"],
                         r.get("text") or f"{r.get('title', '')}. {r.get('snippet', '')}",
                         r.get("published_date"))
            for r in web.results]


def material(rec: dict, res: Research, *, with_web: bool = True) -> str:
    """Everything gathered, labelled by how far to trust it."""
    parts = ([f"[HubDrive database record — collected automatically, may be incomplete or wrong]\n{record_text(rec)}"]
             if rec.get("id") else [])
    if res.article:
        parts.append(f"[Source article: {res.article_url}]\n{res.article}")
    if res.site and res.site.ok:
        parts.append(f"[Company website: {res.website}]\n{res.site.text}")
    if with_web and res.web and res.web.text:
        parts.append(f"[Web search — third-party sources]\n{res.web.text}")
    return "\n\n".join(parts)


def missing_questions(res: Research) -> List[str]:
    """One open question per item still uncovered, saying where to add it."""
    out = []
    for key in res.missing:
        if key in ("founded", "location", "team", "figures"):
            continue            # generate.build_yaml asks for these, field by field / per section
        out.append(f"Not found anywhere (database, website, web search): {_label(key)}. "
                   f"Add it in 'Your input' and regenerate, or the section stays thin.")
    return out
