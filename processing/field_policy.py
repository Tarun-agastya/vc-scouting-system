"""
Shared field-resolution policy for the review pipeline (Phase Z, 12 Aug 2026).

WHY THIS MODULE EXISTS. Two paths decide "is this incoming value worth a
human's attention": processing/storage.py's ingest diff and
processing/web_verifier.py's verdict. They had already drifted — the 12 Aug
empty-field fix landed in web_verifier only, so ingest kept staging
uncontested fills as reviews and the queue kept refilling. Putting the
policy in one importable place is the fix for that class of bug, not a
tidiness exercise.

MEASURED PROBLEM THIS SOLVES (12 Aug, live queue):
  - ~100 new field_update reviews/day, 1,443 over 14 days.
  - description + short_description alone were 996 of 1,591 field proposals
    in 7 days — 63% — because every re-crawl reworded the LLM prose just
    enough to clear _text_changed's similarity gate.
  - Sampling those conflicts showed they are NOT competing facts but
    different LEVELS OF DETAIL, and the newer value is as often a
    downgrade as an upgrade:
      Heliatek   "Organische Solarfolien."  ->  full description   (take new)
      Knowmanity full description  ->  "Preserves valuable corporate
                                        knowledge."                (keep old)
    A human clicking through 700 of those adds nothing a deterministic rule
    can't capture, which is what better_freetext() below is.

THE SAFETY RULE EVERY CALLER MUST HONOUR. A review's stored `old` is a
snapshot frozen when that review was created, NOT a live reference. The
12 Aug cleanup trusted it and silently clobbered 130 fields across 92
startups (post-mortem: scripts/revert_multi_candidate_clobbers.py). So:
  1. group by (master_id, field) across ALL pending rows before deciding;
  2. re-read the master's live value immediately before writing;
  3. never auto-apply when >1 distinct candidate value exists — hand those
     to the grouped picker (GET /reviews/grouped) instead.
This module gives you the per-value decisions; enforcing 1-3 is the
caller's job, and tests/test_field_policy.py locks in that expectation.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

# Trivial rewording threshold. At or above this similarity the two texts say
# the same thing and nothing should happen at all — this is the long-standing
# behaviour of storage._text_changed, deliberately preserved.
TRIVIAL_REWORD_RATIO = 90

# How much longer the challenger must be before we switch. Below this margin
# neither value is clearly richer, so stability wins over churn — otherwise
# two near-equal descriptions ping-pong on every re-crawl forever.
LENGTH_MARGIN = 1.20

# Found live while dry-running the Phase Z backlog drain (12 Aug), BEFORE
# applying anything: CarbonInsights' English short_description
# ("Automates CO2 emission data collection...") would have been silently
# replaced by a longer GERMAN candidate purely because it was longer — 95 of
# 339 non-empty applies in the live backlog were a cross-language swap of
# this shape (28%). Length is not a valid informativeness proxy across a
# language boundary: a longer German sentence isn't "richer" than a shorter
# English one, they're incomparable. _detect_language + the guard in
# better_freetext below stop a length comparison from ever being attempted
# across a detected language mismatch — the existing value is kept rather
# than guessed away, same as a genuine tie.
_DE_STOPWORDS = {
    "der", "die", "das", "und", "für", "fur", "mit", "von", "zu", "ist",
    "sind", "eine", "einen", "einer", "unternehmen", "wir", "auf", "im",
    "sich", "durch", "werden", "wird", "auch", "bei", "als", "aus", "nicht",
}
_EN_STOPWORDS = {
    "the", "and", "for", "with", "of", "to", "is", "are", "a", "an",
    "company", "we", "on", "in", "by", "provides", "offers", "that", "as",
    "its", "their", "was", "were", "this",
}
_WORD_RE = re.compile(r"[a-zà-ÿ]+")


def _detect_language(text: str) -> Optional[str]:
    """Crude DE/EN stopword-overlap detector. Returns None when inconclusive
    (too short, or an equal/zero match on both sides) rather than guessing —
    an unresolved language is treated as "don't know", not as a match."""
    words = set(_WORD_RE.findall(text.lower()))
    de = len(words & _DE_STOPWORDS)
    en = len(words & _EN_STOPWORDS)
    if de == en:
        return None
    return "de" if de > en else "en"

# Locale variants seen re-staging indefinitely on the live queue because
# _diff_fields compares with exact strip+lower equality. Deliberately a small
# EXPLICIT map rather than fuzzy matching: funding_stage values like "Seed"
# and "Series A" are short and must stay distinct, and a fuzzy comparator
# tuned loose enough to catch Munich/München would collapse those too.
_SYNONYMS = {
    "deutschland": "germany",
    "muenchen": "munich",
    "munchen": "munich",
    "koeln": "cologne",
    "koln": "cologne",
    "wien": "vienna",
    "zuerich": "zurich",
    # Added 30 Sep after the Deduplicate dry run held "Pflegewächter" for a
    # "conflicting city (Hanover vs Hannover)" — one city, two spellings. Keys
    # are the diacritic-folded, lowercased form norm_value() produces.
    "hannover": "hanover",
    "nuernberg": "nuremberg",
    "nurnberg": "nuremberg",
    "braunschweig": "brunswick",
    "frankfurt am main": "frankfurt",
    "duesseldorf": "dusseldorf",
    # countries, German <-> English
    "oesterreich": "austria",
    "osterreich": "austria",
    "schweiz": "switzerland",
    "niederlande": "netherlands",
    "vereinigtes koenigreich": "united kingdom",
    "vereinigtes konigreich": "united kingdom",
    "uk": "united kingdom",
    "usa": "united states",
    "vereinigte staaten": "united states",
}


def is_empty(v) -> bool:
    """A field with nothing in it. 0 counts as empty — it's never a real
    founded_year/employee_count, only an extraction artefact."""
    return v is None or v == "" or v == 0


def split_proposal(proposed: dict) -> tuple:
    """
    Split {field: {old, new, ...}} into (fills, conflicts).

    fills     — old value was empty; nothing to adjudicate, just a gap closed.
    conflicts — a real, populated value would be overwritten; needs a human.

    NOTE the caller must still apply the multi-candidate guard from this
    module's docstring before writing a fill: "old was empty" is necessary
    but NOT sufficient, because several pending reviews can each truthfully
    report an empty old while proposing different values.
    """
    fills, conflicts = {}, {}
    for attr, p in proposed.items():
        (fills if is_empty(p.get("old")) else conflicts)[attr] = p
    return fills, conflicts


def norm_value(v, *, field: str = None) -> str:
    """
    Comparison form for non-free-text fields: NFKD diacritic-fold, lowercase,
    collapse whitespace, then map known locale synonyms. Used so a pure
    locale variant ("München" vs "Munich", "Deutschland" vs "Germany") is not
    mistaken for new information and re-staged on every single re-crawl.

    Comparison only — never write this back to a record. The stored value
    keeps its real spelling.

    `field="funding_stage"` additionally folds hyphens to spaces ("Series-C"
    vs "Series C", "Series-A2" vs "Series A2") — most of the pending
    funding_stage reviews sampled (29 Sep) were this exact formatting
    difference. Deliberately scoped to this one field rather than applied
    everywhere: address and contact_info both use hyphens meaningfully
    ("12-14", a phone number), and collapsing them there would hide a real
    difference rather than a formatting one.
    """
    if v is None:
        return ""
    s = unicodedata.normalize("NFKD", str(v).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    if field == "funding_stage":
        s = s.replace("-", " ")
        s = re.sub(r"\bstage\b", "", s)            # "Seed-Stage" is "Seed" (15 Dec 2026)
    s = " ".join(s.split())
    if field == "country" and s in _ISO2:
        s = _ISO2[s]                                # "ES" is "Spain" (15 Dec 2026)
    return _SYNONYMS.get(s, s)


# Two-letter country codes as extraction sometimes writes them (15 Dec 2026:
# "Spain" vs "ES", "Netherlands" vs "NL" sat in the Review Inbox). Comparison
# only, used for the country field.
_ISO2 = {
    "de": "germany", "at": "austria", "ch": "switzerland", "fr": "france", "it": "italy", "es": "spain",
    "pt": "portugal", "nl": "netherlands", "be": "belgium", "lu": "luxembourg", "dk": "denmark",
    "se": "sweden", "no": "norway", "fi": "finland", "is": "iceland", "ie": "ireland",
    "gb": "united kingdom", "pl": "poland", "cz": "czech republic", "sk": "slovakia", "hu": "hungary",
    "si": "slovenia", "hr": "croatia", "ro": "romania", "bg": "bulgaria", "gr": "greece", "ee": "estonia",
    "lv": "latvia", "lt": "lithuania", "mt": "malta", "cy": "cyprus", "us": "united states",
    "ca": "canada", "il": "israel", "tr": "turkey", "ua": "ukraine", "rs": "serbia",
}


def _ratio(a: str, b: str) -> float:
    try:
        from rapidfuzz import fuzz
        return fuzz.token_sort_ratio(a.lower(), b.lower())
    except ImportError:
        return 100.0 if a.strip().lower() == b.strip().lower() else 0.0


def better_freetext(old, new) -> Optional[str]:
    """
    Pick the more informative of two free-text values, or None for "no
    meaningful change — do nothing".

    Returns the winning STRING (which may be `old`, meaning "keep what we
    have and stop re-proposing this"), or None when the two are equivalent.

    Rules, in order:
      - new empty                  -> None   (never blank out a real value)
      - old empty                  -> new    (a plain fill)
      - similarity >= 90           -> None   (trivial reword, ignore)
      - detected language mismatch -> old    (can't compare length across
                                              languages — see _detect_language)
      - new is >=20% longer        -> new    (a genuine upgrade)
      - otherwise                  -> old    (keep; stability beats churn)

    Length is the proxy for informativeness. It is crude but it was measured
    against the real failure cases and gets both directions right (Heliatek
    upgrade, Knowmanity downgrade) — see this module's docstring. It is also
    deterministic and explainable, which matters more here than being clever:
    this runs unattended on every ingest. The language guard exists because
    length stops being a valid proxy the moment the two texts aren't even in
    the same language (see _DE_STOPWORDS' docstring for the live CarbonInsights
    case this was found against).
    """
    old_s = "" if old is None else str(old).strip()
    new_s = "" if new is None else str(new).strip()

    if not new_s:
        return None
    if not old_s:
        return new_s
    if _ratio(old_s, new_s) >= TRIVIAL_REWORD_RATIO:
        return None
    old_lang, new_lang = _detect_language(old_s), _detect_language(new_s)
    if old_lang and new_lang and old_lang != new_lang:
        return old_s
    if len(new_s) >= len(old_s) * LENGTH_MARGIN:
        return new_s
    return old_s


# Tags harvested from newsletters arrive as hashtags — "#Finanzierung",
# "#Instagram", "#Moverloop". 158 of them were sitting in the pending queue on
# 23 Sep. The bare word is worth keeping; the hash is formatting from another
# medium and makes "#Biotech" and "Biotech" look like different tags.
_HASHTAG_RE = re.compile(r"^#+")


def clean_tag(tag) -> str:
    """Strip hashtag formatting and surrounding whitespace. '' if nothing left."""
    return _HASHTAG_RE.sub("", str(tag or "").strip()).strip()


def merge_list_field(old, new) -> Optional[list]:
    """
    Union two list-valued fields, or None when there is nothing to change.

    Measured on the live queue (23 Sep): of 517 pending list-field reviews —
    462 tags and 55 founders — **every single one was lossless**. 295 filled a
    field that was empty; 222 added entries to an existing list. Not one
    proposed dropping a value, so not one of them was a decision. A human
    clicking approve 517 times was performing a union by hand.

    So list fields get the same treatment `better_freetext` already gives
    description: merge deterministically, and only involve a person when
    something would actually be LOST.

    Order is preserved — existing entries first, new ones appended — and
    matching is case-insensitive after hashtag stripping, so "#Biotech",
    "Biotech" and "biotech" collapse to one. Returns None when the union
    equals what is already stored, so an unchanged re-crawl stages nothing.
    """
    old_list = safe_string_list(old)
    new_list = safe_string_list(new)

    merged, seen = [], set()
    for item in list(old_list) + list(new_list):
        cleaned = clean_tag(item)
        if not cleaned:
            continue
        k = cleaned.casefold()
        if k in seen:
            continue
        seen.add(k)
        merged.append(cleaned)

    current = [clean_tag(i) for i in old_list if clean_tag(i)]
    if [i.casefold() for i in merged] == [i.casefold() for i in current]:
        return None          # nothing new — don't stage, don't rewrite
    return merged


def safe_string_list(value) -> list:
    """
    Coerce a tags/founders-shaped value into a proper list[str] — never
    shred a string into its individual characters.

    Found live 14 Aug 2026: ~100 Startup.tags rows (plus a handful of
    raw_data.founders) held a list of SINGLE-CHARACTER strings —
    ['[', "'", 'D', 'e', 'e', 'p', ...] instead of ['Deeptech', 'KI']. Root
    cause: several call sites (processing/storage.py's _diff_fields,
    _fill_empty_fields, _insert_master; api/routes/reviews.py's
    _apply_field_updates) read/write master.tags with a bare `list(x or [])`
    / `set(x or [])` / direct assignment, all of which silently assume x is
    already a real list. The FIRST time x was ever a bare string for any
    reason, `list("['Deeptech', 'KI']")` shredded it into characters — and
    every read/write after that faithfully carried the shred forward
    (a corrupted list is still "a list", so nothing downstream ever
    noticed). This is the one place that decides what a tags/founders value
    IS before anything touches it as a list; every call site above now
    routes through this instead of trusting the stored type.

    Real tags/founders are always a list of actual words/names (never
    single characters in practice), so:
      - a genuine list -> keep only non-empty string items
      - a list where EVERY item is a single character -> it's shredded;
        rejoin the characters (this recovers 100% of the original
        information, verified against all 98 real corrupted rows before
        this shipped — see scripts/repair_shredded_list_fields.py) and
        parse the reconstructed Python-list-repr back into a real list
      - a bare string that itself parses as a Python-list-repr -> same
        recovery, one join short
      - any other bare string -> treat the WHOLE string as one tag, never
        iterate its characters
      - anything else / empty -> []
    """
    import ast

    if value is None:
        return []

    if isinstance(value, list):
        if value and all(isinstance(v, str) and len(v) <= 1 for v in value):
            value = "".join(value)  # shredded -- fall through to string recovery below
        else:
            return [v.strip() for v in value if isinstance(v, str) and v.strip()]

    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = ast.literal_eval(stripped)
            except (ValueError, SyntaxError):
                parsed = None
            if isinstance(parsed, list):
                return [v.strip() for v in parsed if isinstance(v, str) and v.strip()]
        return [stripped] if stripped else []

    return []


def is_noise_change(field: str, old, new) -> bool:
    """
    True when a proposed change is not a change anyone should be asked about.

    Measured 30 Sep on the 77 field reviews left in the inbox: 18 were the
    same website DOMAIN with a different path (one article URL on a listing
    site vs another) and 4 were one value containing the other ("Munich" vs
    "Munich, Düsseldorf, Cologne"). None of those is a decision.

      website        same registrable domain. Identity is name + domain, so a
                     different path leaves the record's identity untouched.
      city / address one value contains the other after normalising. The
        / country    stored value is kept — it is the record's own, and the
                     proposal adds nothing the reviewer could act on.

    Pure, and shared by the ingest diff and the drain script so the two can
    never disagree about what counts as noise.
    """
    o = "" if old is None else str(old).strip()
    n = "" if new is None else str(new).strip()
    if not o or not n:
        return False                       # a fill is handled elsewhere, never noise
    if field == "website":
        from processing.deduplicator import extract_domain
        do, dn = extract_domain(o), extract_domain(n)
        return bool(do) and do == dn
    if field in ("city", "address", "country"):
        no, nn = norm_value(o), norm_value(n)
        return bool(no and nn) and (no in nn or nn in no)
    return False
