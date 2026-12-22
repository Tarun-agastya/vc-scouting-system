"""
What HubDrive tracks — region (owner decision, 22 Dec 2026) and entity type
(7 Oct 2026).

  * Region: DACH only (Germany, Austria, Switzerland). Everything else, the
    rest of the EU included, is not ingested. A record with NO known country
    stays (we can't tell), unless its city is plainly outside (London, New
    York, Tel Aviv...); so does one whose foreign country contradicts a DACH
    city ("Sweden", Köln) — one of the two was read wrongly.
  * Entity type: hubs, accelerators, founder centres, technology parks,
    associations (e.V.), foundations, chambers and public bodies are not
    startups — deleted, and stopped at ingestion.
  * Investors are deliberately NOT touched here — the owner has a separate
    plan for them.

One module so the cleanup script, the ingestion gate and the Browse priority
sort all apply the same rule.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

DACH = {"germany", "deutschland", "de", "austria", "osterreich", "at", "switzerland", "schweiz",
        "suisse", "svizzera", "ch"}
EU = {"france", "spain", "espana", "italy", "italia", "netherlands", "nederland", "the netherlands",
      "belgium", "belgie", "belgique", "luxembourg", "ireland", "portugal", "denmark", "danmark",
      "sweden", "sverige", "finland", "suomi", "estonia", "latvia", "lithuania", "poland", "polska",
      "czech republic", "czechia", "slovakia", "slovenia", "croatia", "hungary", "romania",
      "bulgaria", "greece", "cyprus", "malta", "fr", "es", "it", "nl", "be", "lu", "ie", "pt", "dk",
      "se", "fi", "ee", "lv", "lt", "pl", "cz", "sk", "si", "hr", "hu", "ro", "bg", "gr", "cy", "mt"}
# Countries we know are outside (the rest are simply "not recognised" -> kept).
OUTSIDE = {"united kingdom", "uk", "gb", "great britain", "england", "scotland", "wales",
           "northern ireland", "united states", "us", "usa", "united states of america", "canada",
           "india", "israel", "norway", "iceland", "ukraine", "belarus", "russia", "china",
           "singapore", "japan", "australia", "brazil", "turkey", "uae", "united arab emirates",
           "north macedonia", "serbia", "south korea", "korea", "mexico", "argentina", "nigeria",
           "kenya", "south africa", "egypt", "pakistan", "indonesia", "vietnam", "hong kong",
           "taiwan", "new zealand", "chile", "colombia", "saudi arabia", "qatar", "moldova", "georgia"}
_FLAGS = {"🇩🇪": "germany", "🇦🇹": "austria", "🇨🇭": "switzerland", "🇬🇧": "united kingdom",
          "🇺🇸": "united states", "🇫🇷": "france", "🇪🇸": "spain", "🇮🇹": "italy", "🇳🇱": "netherlands"}
# Cities that place a country-less record outside the EU.
OUTSIDE_CITIES = {"london", "manchester", "edinburgh", "cambridge uk", "oxford", "new york", "nyc",
                  "san francisco", "palo alto", "boston", "seattle", "austin", "los angeles",
                  "chicago", "toronto", "vancouver", "montreal", "tel aviv", "bangalore", "bengaluru",
                  "mumbai", "delhi", "singapore", "oslo", "reykjavik", "kyiv", "kiev", "dubai",
                  "sydney", "melbourne", "tokyo", "beijing", "shanghai"}


# Cities that contradict a country outside DACH (see in_scope).
DACH_CITIES = {"berlin", "munich", "munchen", "hamburg", "cologne", "koln", "frankfurt", "frankfurt am main",
               "stuttgart", "dusseldorf", "leipzig", "dresden", "karlsruhe", "heidelberg", "augsburg", "nuremberg",
               "nurnberg", "aachen", "darmstadt", "vienna", "wien", "graz", "linz", "innsbruck", "zurich", "basel",
               "bern", "geneva", "geneve", "genf", "lausanne", "zug", "st gallen"}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return " ".join(s.lower().replace(".", "").split())


def region(country: Optional[str], city: Optional[str] = None) -> str:
    """'dach' | 'eu' | 'outside' | 'unknown'. Mixed values ('Austria, Germany',
    'UK and North Macedonia') take the best part — a startup in Germany AND
    elsewhere is a DACH startup."""
    raw = str(country or "").strip()
    for flag, name in _FLAGS.items():
        raw = raw.replace(flag, f" {name} ")
    parts = [p for p in re.split(r"[,/;&]|\band\b|\bund\b", _norm(raw)) if p.strip()]
    found = set()
    for p in (x.strip() for x in parts):
        if p in DACH:
            found.add("dach")
        elif p in EU:
            found.add("eu")
        elif p in OUTSIDE:
            found.add("outside")
    for tier in ("dach", "eu", "outside"):
        if tier in found:
            return tier
    if _norm(city) in OUTSIDE_CITIES:
        return "outside"
    return "unknown"


# One name per country, however a record spells it ("Deutschland", "GERMANY", 🇩🇪).
_SAME = {"deutschland": "Germany", "de": "Germany", "osterreich": "Austria", "at": "Austria",
         "schweiz": "Switzerland", "suisse": "Switzerland", "svizzera": "Switzerland", "ch": "Switzerland",
         "fr": "France", "es": "Spain", "espana": "Spain", "it": "Italy", "italia": "Italy",
         "nl": "Netherlands", "nederland": "Netherlands", "the netherlands": "Netherlands",
         "be": "Belgium", "belgie": "Belgium", "belgique": "Belgium", "lu": "Luxembourg", "ie": "Ireland",
         "pt": "Portugal", "dk": "Denmark", "danmark": "Denmark", "se": "Sweden", "sverige": "Sweden",
         "fi": "Finland", "suomi": "Finland", "finnland": "Finland", "ee": "Estonia", "lv": "Latvia",
         "lt": "Lithuania", "pl": "Poland", "polska": "Poland", "cz": "Czech Republic",
         "czechia": "Czech Republic", "sk": "Slovakia", "si": "Slovenia", "hr": "Croatia", "hu": "Hungary",
         "ro": "Romania", "bg": "Bulgaria", "gr": "Greece", "cy": "Cyprus", "mt": "Malta",
         "uk": "United Kingdom", "gb": "United Kingdom", "great britain": "United Kingdom",
         "grobritannien": "United Kingdom", "england": "United Kingdom", "scotland": "United Kingdom",
         "wales": "United Kingdom", "northern ireland": "United Kingdom",
         "us": "United States", "usa": "United States", "united states of america": "United States",
         "uae": "United Arab Emirates"}
DACH_NAMES = ("Germany", "Austria", "Switzerland")


def countries(country: Optional[str]) -> list:
    """The countries a stored value names, one spelling each: "Germany, USA" →
    ["Germany", "United States"]. A value that names none is kept as it is."""
    raw = str(country or "").strip()
    for flag, name in _FLAGS.items():
        raw = raw.replace(flag, f" {name} ")
    parts = [p.strip() for p in re.split(r"[,/;&]|\band\b|\bund\b", _norm(raw))]
    return list(dict.fromkeys(_SAME.get(p) or p.title() for p in parts if p))


def in_place(country: Optional[str], place: str) -> bool:
    """Does a stored country match the Browse filter: "dach", "none" (no
    country stored) or a country name?"""
    names = countries(country)
    if place == "none":
        return not names
    if place == "dach":
        return any(n in DACH_NAMES for n in names)
    return place in names


def in_scope(country: Optional[str], city: Optional[str] = None) -> bool:
    """May HubDrive store it? DACH, or not known to be elsewhere."""
    where = region(country, city)
    if where == "unknown":                       # "Finnland", "Großbritannien": spellings region() doesn't list
        where = next((r for r in map(region, countries(country)) if r != "unknown"), where)
    if where == "outside" and not country:
        return False                             # placed by its city alone
    return where in ("dach", "unknown") or _norm(city).split(",")[0].strip() in DACH_CITIES


# ── Hubs, accelerators and associations ───────────────────────────────────────
# Matched on the NAME, where the entity type is stated ("e.V.", "Gründerzentrum",
# "Accelerator"). Deliberately narrow: a startup called "Hubify" or "Campus AI"
# must survive, so these are whole words, and "hub"/"campus" only in phrases
# that name a place or programme.
_HUB_PATTERNS = [
    # Not "gGmbH" on its own: social startups use that legal form too
    # (socialbee gGmbH, 7 Oct 2026). Known hubs that ARE gGmbHs are named below.
    r"\be\.\s?v\.?(?=\s|$)|\bev$|\bverein\b|\bverband\b",
    r"\b(campus founders|zollhof|unternehmertum|werk1|wayra|plug and play|startup autobahn|"
    r"startplatz|social impact lab|impact hub)\b",
    r"\b(stiftung|foundation)\b",
    r"\b(ihk|handelskammer|handwerkskammer|kammer)\b",
    r"\b(gründerzentrum|gruenderzentrum|gründungszentrum|existenzgründungszentrum|"
    r"existenzgründungzentrum|technologiezentrum|innovationszentrum|technologie-und gründerzentrum|"
    r"technology and founder center|founder center|startup center|entrepreneurship center)\b",
    r"\b(hightechpark|technologiepark|technology park|science park|innovationspark|gewerbepark)\b",
    r"\b(accelerator|akzelerator|inkubator|incubator)\b",
    r"\b(wirtschaftsförderung|wirtschaftsfoerderung|agentur für arbeit|landratsamt|landkreis|"
    r"regierung von|ministerium|bundesministerium)\b",
    r"\b(denkfabrik|coworking|co-working|makerspace)\b",
    r"\b(center|centre|zentrum|institut|institute)\s+(for|für|of)\b",
    r"\b(startup|gründer|founder|innovation|digital|greentech|business)[- ]?hub\b",
    r"\bhub\s+(gmbh|ev|e\.v)\b",
]
_HUB_RE = re.compile("|".join(f"(?:{p})" for p in _HUB_PATTERNS), re.I)

# Investors: recognised only so they are LEFT ALONE (owner's separate plan).
_INVESTOR_RE = re.compile(r"\b(capital|kapital|ventures?|venture partners|fund|fonds|invest|"
                          r"business angels?|beteiligung\w*|vc)\b", re.I)


def hub_or_association(name: str) -> Optional[str]:
    """The matched words when `name` names a hub/accelerator/association/public
    body, else None. Investors never match (they're kept for the owner's plan)."""
    n = str(name or "")
    if _INVESTOR_RE.search(n):
        return None
    m = _HUB_RE.search(n)
    return m.group(0).strip() if m else None


def priority_points(country: Optional[str], city: Optional[str] = None) -> int:
    """Region points for the Browse priority sort: DACH 2, EU 1, else 0."""
    return {"dach": 2, "eu": 1}.get(region(country, city), 0)
