"""
Browse search: one box that finds the startup you mean (27 Oct 2026).

WHY. The owner called search "one of the biggest bottlenecks" — slow,
unresponsive and not finding things. Measured that day, the server was never
the slow part (keyword ~50 ms, meaning ~60 ms); the RESULTS were the problem:

  * the whole query had to appear verbatim — "munich ai" found 0 startups,
    "battery recycling" 2, while a search by meaning found 8 good ones;
  * results came back A→Z, so the best match could be on page three;
  * no umlaut folding ("munchen" never found München) and no typo tolerance;
  * the meaning-based search was a separate mode behind a button.

HOW IT RANKS. Every word of the query must appear somewhere in the record
(name, tags, industry, city, short or long description), umlaut- and
case-folded, with the city synonyms field_policy already knows (munich ↔
münchen). Each hit scores by WHERE it landed — an exact name beats a name
prefix beats a tag beats a description. A misspelt name still matches by
fuzzy ratio. Then the query is embedded (~12 ms, local nomic-embed) and the
nearest records in Qdrant add a bonus — or appear on their own, marked
"related", when they are clearly relevant (score ≥ SEM_MIN; measured: noise
sits at 0.50–0.53, real matches from ~0.56). If Ollama or Qdrant are down
the keyword ranking stands alone.

SPEED. The searchable text of every record is held in memory and rebuilt
only when the table changes (row count / latest update) or after INDEX_TTL_S,
so a keystroke costs one cheap SQL check plus Python scoring over ~3k rows.
"""
import logging
import re
import threading
import time
import unicodedata
from functools import lru_cache
from typing import Optional

logger = logging.getLogger(__name__)

INDEX_TTL_S = 120
SEM_LIMIT = 60
SEM_MIN = 0.58            # a meaning-only match must score at least this
                          # (0.573 let food-delivery Lieferheld answer "Lieferscheine")
SEM_WINDOW = 0.08         # ...and be within this of the best meaning match
FUZZY_MIN = 82            # rapidfuzz ratio for a misspelt name

# Words that say nothing about WHICH startup ("startups in munich").
STOPWORDS = {
    "startup", "startups", "company", "companies", "gmbh", "ag", "ug", "inc", "the", "a", "an",
    "and", "or", "of", "for", "in", "on", "with", "to", "und", "oder", "der", "die", "das",
    "fur", "mit", "im", "in", "von", "zu", "ein", "eine",
}

# Field weights: where a query word lands says how relevant the record is.
WEIGHTS = {"name": 30, "tags": 12, "industry": 8, "tech": 8, "place": 8, "short": 5, "desc": 2}


def fold(s) -> str:
    """Lowercase, umlauts and accents removed, ß → ss, punctuation to spaces."""
    s = unicodedata.normalize("NFKD", str(s or "").lower().replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def _synonyms() -> dict:
    try:
        from processing.field_policy import _SYNONYMS
        both = dict(_SYNONYMS)
        both.update({v: k for k, v in _SYNONYMS.items()})
        return {fold(k): fold(v) for k, v in both.items()}
    except Exception:
        return {}


_SYN = _synonyms()


def terms(q: str) -> list:
    """The query's meaningful words, folded. ["munich", "ai"]"""
    words = [w for w in fold(q).split() if w not in STOPWORDS]
    return words or fold(q).split()


# ── In-memory index ──────────────────────────────────────────────────────────

_lock = threading.Lock()
_index = {"key": None, "built": 0.0, "rows": []}


def _signature(db):
    from sqlalchemy import func
    from database.models import Startup
    n, latest = db.query(func.count(Startup.id), func.max(Startup.updated_at)).one()
    return (n, latest)


def _build(db) -> list:
    from database.models import Startup
    cols = (Startup.id, Startup.name, Startup.short_description, Startup.description, Startup.tags,
            Startup.industry, Startup.sub_industry, Startup.tech_cluster, Startup.city, Startup.country,
            Startup.website)
    rows = []
    for (sid, name, short, desc, tags, ind, sub, tech, city, country, web) in db.query(*cols).all():
        rows.append({
            "id": str(sid),
            "name": fold(name),
            "name_raw": name or "",
            "tags": fold(" ".join(tags or [])),
            "industry": fold(f"{ind or ''} {sub or ''}"),
            "tech": fold(tech),
            "place": fold(f"{city or ''} {country or ''}"),
            "short": fold(short),
            "desc": fold(desc),
            "web": fold(web),
        })
        rows[-1]["all"] = " ".join(rows[-1][k] for k in ("name", "tags", "industry", "tech", "place", "short", "desc", "web"))
    return rows


def index(db) -> list:
    with _lock:
        sig = _signature(db)
        if _index["key"] != sig or time.time() - _index["built"] > INDEX_TTL_S:
            t = time.time()
            _index.update(key=sig, built=time.time(), rows=_build(db))
            logger.info(f"[Search] index rebuilt: {len(_index['rows'])} startups in {(time.time() - t) * 1000:.0f} ms")
        return _index["rows"]


def invalidate() -> None:
    with _lock:
        _index["key"] = None


# ── Scoring ──────────────────────────────────────────────────────────────────

def _word_in(word: str, text: str) -> int:
    """2 = whole word, 1 = inside a word (prefix or part), 0 = absent.
    A short word counts only whole or as a word's START: "ai" is not in
    "said", but "bau" is in "baustelle" (German compounds)."""
    if not text or word not in text:
        return 0
    if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text):
        return 2
    if len(word) > 3:
        return 1
    return 1 if len(word) == 3 and re.search(rf"(?<!\w){re.escape(word)}", text) else 0


_SUFFIXES = ("ungen", "ung", "en", "es", "er", "e", "s", "n")


def variants(word: str) -> list:
    """The word, its city synonym, and a crude stem for a long word, so
    "lieferscheine" finds "Lieferschein" and "startups" finds "startup"."""
    out = [word]
    if word in _SYN:
        out.append(_SYN[word])
    if len(word) > 6:
        for suf in _SUFFIXES:
            if word.endswith(suf) and len(word) - len(suf) >= 5:
                out.append(word[: -len(suf)])
                break
    return out


def _idf(rows: list, words: list) -> dict:
    """How much a word says: rare words count fully, a word in a third of all
    records ("ai", "software") barely — else "construction AI" ranks every
    company with AI in its name above the construction ones."""
    import math
    n = max(len(rows), 1)
    out = {}
    for w in words:
        alts = variants(w)
        df = sum(1 for r in rows if any(a in r["all"] for a in alts))
        out[w] = min(1.5, max(0.25, math.log((n + 1) / (df + 1)) / math.log(n / 20)))
    return out


def _keyword_score(row: dict, words: list, phrase: str, idf: dict) -> float:
    """0 if any word is missing from the whole record; else how well it matches."""
    total = 0.0
    for w in words:
        alts = variants(w)
        if not any(a in row["all"] for a in alts):
            return 0.0
        best = 0.0
        for alt in alts:
            for field, weight in WEIGHTS.items():
                hit = _word_in(alt, row[field])
                if hit:
                    best = max(best, weight * (1.0 if hit == 2 else 0.6))
            if _word_in(alt, row["web"]):
                best = max(best, WEIGHTS["name"] * 0.6)
        if best == 0:
            return 0.0
        total += best * idf.get(w, 1.0)
    name = row["name"]
    if name == phrase:
        total += 100
    elif name.startswith(phrase):
        total += 50
    elif phrase in name:
        total += 25
    return total


def _fuzzy_name_score(row: dict, phrase: str) -> float:
    """A misspelt name ("persnio") — only for short, name-like queries."""
    from rapidfuzz import fuzz
    r = max(fuzz.ratio(phrase, row["name"]), fuzz.partial_ratio(phrase, row["name"]) - 8
            if len(phrase) >= 5 else 0)
    return (r - FUZZY_MIN + 10) * 2 if r >= FUZZY_MIN else 0.0


@lru_cache(maxsize=512)
def _query_vector(q: str):
    from embeddings.embedder import embedder
    return tuple(embedder.embed(q))


def semantic_scores(q: str) -> dict:
    """{startup id: similarity} for the nearest records, or {} if unavailable."""
    try:
        from vector_db.qdrant_store import qdrant_store
        hits = qdrant_store.search_startups(list(_query_vector(q.strip().lower())), limit=SEM_LIMIT)
        return {str(h.id): float(h.score) for h in hits}
    except Exception as exc:
        logger.info(f"[Search] meaning search unavailable ({type(exc).__name__}); keyword only")
        return {}


def rank(db, q: str, allowed_ids: Optional[set] = None, *, sem: Optional[dict] = None) -> list:
    """
    [(id, score, how)] best first, where how is "name" | "keyword" | "fuzzy" |
    "related". `allowed_ids` = what the page's other filters let through
    (None = everything). `sem` = semantic_scores(q), fetched by the caller so
    it can put a time limit on it; None or {} = keyword only.
    """
    words = terms(q)
    phrase = fold(q)
    if not words:
        return []
    rows = index(db)
    sem = sem or {}
    idf = _idf(rows, words)
    sem_best = max(sem.values()) if sem else 0.0
    out, rest = [], []
    for row in rows:
        if allowed_ids is not None and row["id"] not in allowed_ids:
            continue
        kw = _keyword_score(row, words, phrase, idf)
        if not kw:
            rest.append(row)
            continue
        how = "name" if any(_word_in(w, row["name"]) for w in words) else "keyword"
        out.append((row["id"], kw + max(0.0, sem.get(row["id"], 0.0) - 0.5) * 200, how))

    # A misspelt name is only a likely reading when the words themselves
    # found (almost) nothing — "persnio", not "munich ai".
    name_like = len(words) <= 2 and len(phrase) >= 4 and len(out) < 3
    for row in rest:
        kw = _fuzzy_name_score(row, phrase) if name_like else 0.0
        s = sem.get(row["id"], 0.0)
        bonus = max(0.0, s - 0.5) * 200
        if kw:
            out.append((row["id"], kw + bonus, "fuzzy"))
        elif s >= SEM_MIN and s >= sem_best - SEM_WINDOW:
            out.append((row["id"], bonus, "related"))
    out.sort(key=lambda t: (-t[1], t[0]))
    return out


def suggest(db, q: str, limit: int = 8) -> list:
    """Name matches for a type-ahead (the ⌘K palette): [{id, name}] — no meaning search."""
    by_id = {r["id"]: r["name_raw"] for r in index(db)}
    return [{"id": i, "name": by_id[i], "how": how}
            for i, _, how in rank(db, q)[:limit]]
