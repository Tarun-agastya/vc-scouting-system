"""
Phase F5 (plans/ONE_PAGER_FACT_INTEGRITY_PLAN.md) — is a third-party page
really about THIS company?

Matching the name is not enough: "Atira" also names a hotel group and a job
board's employer; a listing page names dozens of startups. A page is used only
if, besides the name, it carries one IDENTITY ANCHOR of the company:

  * its own domain (atira.ai), or
  * its city (from the imprint / own site / deck / record, in both languages), or
  * at least two DISTINCTIVE words of its own site or deck — the words it
    keeps using about itself ("orchestrierung", "seltene erden", "voice agents").

Rejected pages are kept in a list with the reason, so a person can see what
was thrown away and why. Stdlib only; no pipeline imports.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import List, Optional, Set

import facts

_GENERIC = set("""
gmbh company unternehmen website cookies cookie datenschutz privacy impressum imprint kontakt contact
startup startups solution solutions lösung lösungen product products produkt produkte platform plattform
software service services customer customers kunden kunde team teams business mehr more about über
unsere unser their with mit und oder that this diese dieser diesen werden wurde haben have your ihre
technology technologie innovation innovative digital digitale information informationen news blog
deutschland germany europe europa world welt online home startseite login newsletter jobs karriere career
ihrer ihren ihre ihrem unser unsere unseren direkt dabei damit diese dieser dieses durch einer eines einem
keine nicht noch schon sowie wenn wird werden wurde zwischen ohne unter innerhalb jeder jede jedes alle allen
mehr weniger sehr hier heute immer bereits können kann müssen sollen sowohl außerdem zudem einfach schnell
which where there these those about other every their would could should after before between without
""".split())


@dataclass
class Anchors:
    name: str
    domain: Optional[str] = None
    cities: Set[str] = field(default_factory=set)
    words: Set[str] = field(default_factory=set)

    def describe(self) -> str:
        return (f"domain {self.domain or '—'}; cities {', '.join(sorted(self.cities)) or '—'}; "
                f"words {', '.join(sorted(self.words)[:8]) or '—'}")


def _stem(w: str) -> str:
    return w.lower()[:7]


def distinctive_words(texts: List[str], name: str, n: int = 15) -> Set[str]:
    """The words the company keeps using about itself (stems), minus the generic."""
    nm = re.sub(r"[^a-z0-9]", "", name.lower())
    count = Counter()
    for t in texts:
        for w in re.findall(r"[A-Za-zÄÖÜäöüß]{5,}", t or ""):
            lw = w.lower()
            if lw in _GENERIC or re.sub(r"[^a-z0-9]", "", lw) == nm:
                continue
            count[_stem(lw)] += 1
    return {w for w, c in count.most_common(n) if c >= 2}


def build(name: str, website: Optional[str], own_texts: List[str], extra_cities: List[str],
          own_urls: Optional[List[str]] = None) -> Anchors:
    a = Anchors(name=name, domain=facts.domain(website) if website else None)
    # Only an Impressum page gets the postcode rule — on any other page "1000
    # Funktionsweise" would read as a city (Retavi, 8 Oct 2026).
    urls = own_urls or [""] * len(own_texts)
    srcs = [facts.Source(facts.classify_url(u, a.domain) if u else "own_site", u or "own:x", t)
            for u, t in zip(urls, own_texts)]
    for c in facts.extract_candidates(srcs)["location"]:
        extra_cities.append(c.value)
    for city in extra_cities:
        if city:
            k = facts.value_key("location", str(city).split(",")[0].strip())
            a.cities.add(k)
            a.cities.update(src for src, dst in facts._CITY_SAME.items() if dst == k)
    a.words = distinctive_words(own_texts, name)
    return a


def check(text: str, url: str, anchors: Anchors) -> tuple:
    """(ok, reason). `text` is everything we have of the page (title, snippet, excerpt)."""
    t = (text or "").lower()
    if anchors.domain and (anchors.domain in t or anchors.domain in (url or "").lower()):
        return True, f"mentions {anchors.domain}"
    for c in anchors.cities:
        if re.search(rf"(?<!\w){re.escape(c)}(?!\w)", t):
            return True, f"mentions {c}"
    found = {w for w in anchors.words if re.search(rf"(?<!\w){re.escape(w)}", t)}
    if len(found) >= 2:
        return True, f"mentions {', '.join(sorted(found)[:3])}"
    if not anchors.domain and not anchors.cities and not anchors.words:
        return True, "no anchors known yet"           # nothing to check against: keep
    return False, ("names the company but none of its identity anchors ("
                   f"{anchors.describe()}) — probably another company with the same name, or a listing")
