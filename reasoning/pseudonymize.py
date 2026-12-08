"""
People's names are swapped for placeholders before any text goes to the
cloud model, and swapped back in its answer — on this Mac (owner, 8 Dec 2026:
"Swap them for placeholders"). Used only by reasoning/cloud_llm.py, so every
cloud call gets it and no caller can forget it.

    masked, mapping = mask(text, known=["Anna Berg"], keep=["Astra Labs"])
    answer = unmask(cloud_answer, mapping)        # [PERSON_1] -> Anna Berg

Where names are found, all locally:

  1. known names — every founder and every colleague stored in HubDrive
     (raw_data["founders"], Person; read once per 10 minutes) plus `known`,
     e.g. the founders of the record being judged;
  2. a title or role in front: "Dr. Vivien Karl", "Gründerin Anna Berg und
     Max Kühn", "CEO Jan Ott", and "Jan Ott (CEO)" / "Jan Ott, Gründer";
  3. spaCy's multilingual name recogniser (xx_ent_wiki_sm), when it is
     installed. Without it, 1 and 2 still run; scripts/pseudonymize_leakcheck.py
     measures what is left.

`keep` is never masked: the startup the task is about (a recogniser sometimes
reads "Astra Labs" as a person). A name is masked only as whole words, and
only when it has at least two words — a lone surname can be a company or a
place ("Müller", "Berg"), so it stays.
"""
import re
import time
import unicodedata
from typing import Iterable, Optional

_PLACEHOLDER = re.compile(r"\[?PERSON_(\d+)\]?")
_W = r"[A-ZÄÖÜ][\w'’-]+"                                    # one capitalised name word
_NAME = rf"{_W}(?:[ \t]+(?:von|van|de|der|zu)[ \t]+{_W}|[ \t]+{_W}){{1,2}}"   # two or three words, one line
_TITLES = r"(?:Dr\.?|Prof\.?|Dipl\.-Ing\.|Herr|Frau|Mr\.?|Mrs\.?|Ms\.?)"
_ROLES = (r"(?:CEO|CTO|COO|CFO|CPO|Co-?[Ff]ounder(?:in)?|[Ff]ounder|[Mm]itgründer(?:in)?|"
          r"[Gg]ründer(?:in)?|[Gg]eschäftsführer(?:in)?|Managing Director|[Vv]orstand|[Ii]nhaber(?:in)?)")
_JOIN = r"(?:[ \t]*,[ \t]*|[ \t]+(?:und|and|&)[ \t]+)"
# "Dr. Vivien Karl", "Prof. Dr. Jan Ott" (the title may also stand before one surname)
_BY_TITLE = re.compile(rf"\b{_TITLES}(?:[ \t]+{_TITLES})*[ \t]+({_NAME}|{_W})")
# "Gründerin Anna Berg und Max Kühn"
_BY_ROLE = re.compile(rf"\b{_ROLES}(?:s|innen)?:?[ \t]+({_NAME}(?:{_JOIN}{_NAME})*)")
# "Jan Ott (CEO)", "Jan Ott, Gründer"
_ROLE_AFTER = re.compile(rf"({_NAME})[ \t]*(?:,[ \t]*|\([ \t]*)(?:Co-|Mit)?{_ROLES}")

_CACHE_S = 600
_known_cache: tuple = (0.0, ())
_nlp = None
_nlp_tried = False


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower().replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def _build_variants() -> dict:
    """base letter -> every Latin letter that folds to it (é, ę, ć, ş, ğ, ø…)."""
    out = {}
    for cp in list(range(0x00C0, 0x0250)) + list(range(0x1E00, 0x1F00)):
        ch = chr(cp).lower()
        base = _fold(ch)
        if len(base) == 1 and base.isascii() and base.isalpha() and ch != base:
            out.setdefault(base, {base}).add(ch)
    out.update({"o": out.get("o", {"o"}) | {"ø"}, "d": out.get("d", {"d"}) | {"đ"},
                "l": out.get("l", {"l"}) | {"ł"}})
    return {b: "".join(sorted(v)) for b, v in out.items()}


_TWO = {"ä": "ae", "ö": "oe", "ü": "ue"}


_VARIANTS: dict = {}


def _loose(word: str) -> str:
    """A regex for one name word that also matches its other spellings:
    António/Antonio, Großmann/Grossmann, Kühn/Kuehn/Kuhn."""
    global _VARIANTS
    if not _VARIANTS:
        _VARIANTS = _build_variants()
    out = []
    for ch in word.rstrip("."):
        low = ch.lower()
        if low == "ß":
            out.append("(?:ß|ss)")
            continue
        base = _fold(low) or low
        if low in _TWO:
            out.append(f"(?:[{_VARIANTS.get(base, base)}]|{_TWO[low]})")
        elif base in _VARIANTS and len(base) == 1:
            out.append(f"[{_VARIANTS[base]}]")
        else:
            out.append(re.escape(ch))
    return "".join(out)


def founder_names_in(raw_founders) -> list:
    """Founder names from Startup.raw_data["founders"]: a list of names (or
    of {"name": …}), or now and then one string "A, B und C"."""
    if isinstance(raw_founders, str):
        raw_founders = re.sub(r"[\[\]'\"]", " ", raw_founders)      # "['Richard Eckl']"
        raw_founders = re.split(r"\s*(?:,|;|/|\bund\b|\band\b|&)\s*", raw_founders)
    out = []
    for f in raw_founders or []:
        if isinstance(f, dict):
            f = f.get("name")
        if isinstance(f, str) and f.strip():
            f = re.sub(r"^[\[\]'\"\s]+|[\[\]'\"\s]+$", "", f)
            if f:
                out.append(" ".join(f.split()))
    return out


def record_people(record) -> list:
    """The founders of one Startup (or dict) — passed to the cloud call as
    known names, so they are masked even on a page the recogniser misreads."""
    raw = getattr(record, "raw_data", None) if not isinstance(record, dict) else record.get("raw_data")
    founders = (raw or {}).get("founders") if isinstance(raw, dict) else None
    if founders is None and isinstance(record, dict):
        founders = record.get("founders")
    return founder_names_in(founders)


def load_stored_names(db) -> set:
    """Every person's name HubDrive holds: founders (raw_data["founders"] —
    the Founder table is unused), the Founder table should it ever fill, and
    colleagues (Person)."""
    from sqlalchemy import text as sql
    from database.models import Founder, Person

    found = set()
    for (raw,) in db.execute(sql("SELECT (raw_data::jsonb)->'founders' FROM startups "
                                 "WHERE raw_data IS NOT NULL AND (raw_data::jsonb) ? 'founders'")).all():
        found.update(founder_names_in(raw))
    for (n,) in db.query(Founder.name).all():
        found.add(n)
    for (n,) in db.query(Person.name).all():
        found.add(n)
    return {" ".join(str(n).split()) for n in found if n and len(str(n).split()) >= 2}


def _stored_names() -> tuple:
    """Stored people's names, two words or more, longest first; read once per 10 minutes."""
    global _known_cache
    at, names = _known_cache
    if names and time.monotonic() - at < _CACHE_S:
        return names
    found = set()
    try:
        from database.connection import SessionLocal
        db = SessionLocal()
        try:
            found = load_stored_names(db)
        finally:
            db.close()
    except Exception:
        pass   # no database (a script, a test): patterns and spaCy still run
    names = tuple(sorted(found, key=len, reverse=True))
    _known_cache = (time.monotonic(), names)
    return names


def _recogniser():
    global _nlp, _nlp_tried
    if not _nlp_tried:
        _nlp_tried = True
        try:
            import spacy
            _nlp = spacy.load("xx_ent_wiki_sm")
        except Exception:
            _nlp = None
    return _nlp


def ner_available() -> bool:
    return _recogniser() is not None


def _fold_de(s: str) -> str:
    """The German spelling without umlauts: ä->ae, ö->oe, ü->ue, ß->ss."""
    s = str(s or "").lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    return _fold(s)


def _split_names(group: str) -> list:
    return [p.strip() for p in re.split(_JOIN, group) if p.strip()]


_NAME_WORD = re.compile(r"^(?:[A-ZÀ-ÖØ-ÞĀ-ſ][\w'’-]*\.?|von|van|de|der|del|da|di|zu|ten|ter)$")


def _looks_like_name(span: str) -> bool:
    """The recogniser's guesses must look like a name: 2-4 words on one line,
    each capitalised (or a particle like "von"), no digits. It tagged
    "CO2-armen Beton" as a person in testing (8 Dec 2026)."""
    if "\n" in span:
        return False
    words = span.split()
    return (2 <= len(words) <= 4 and not any(c.isdigit() for c in span)
            and all(_NAME_WORD.match(w) for w in words) and words[0][0].isupper())


def find_names(text: str, known: Iterable[str] = ()) -> list:
    """Every person's name found in the text, as written there."""
    text = text or ""
    out = []
    # a name counts as present in either spelling (Kühn, Kuhn, Kuehn)
    texts = (f" {_fold(text)} ", f" {_fold_de(text)} ")
    for n in list(known or ()) + list(_stored_names()):
        n = " ".join(str(n or "").split())
        if len(n.split()) >= 2 and any(f" {v} " in t for v in (_fold(n), _fold_de(n)) for t in texts):
            out.append(n)
    for m in _BY_TITLE.finditer(text):
        out.append(m.group(0).strip())          # keep the title: "Dr. Karl" is a person, "Karl" alone may not be
    for m in _BY_ROLE.finditer(text):
        out.extend(_split_names(m.group(1)))
    for m in _ROLE_AFTER.finditer(text):
        out.append(m.group(1))
    nlp = _recogniser()
    if nlp is not None:
        try:
            for ent in nlp(text[:100_000]).ents:
                if ent.label_ == "PER" and _looks_like_name(ent.text):
                    out.append(" ".join(ent.text.split()))
        except Exception:
            pass
    return out


def mask(text: str, known: Iterable[str] = (), keep: Iterable[str] = (),
         mapping: Optional[dict] = None) -> tuple:
    """(masked text, mapping {placeholder: name}). Pass the same `mapping` for
    several texts of one call so a name gets the same placeholder in each."""
    mapping = {} if mapping is None else mapping
    text = text or ""
    # `keep` protects the startup's name from a mistaken person-detection —
    # but not when the name IS a known person (a record named "Suna Tamboga").
    people = {_fold(n) for n in list(known or ()) + list(mapping.values()) + list(_stored_names())}
    kept = {_fold(k) for k in keep or () if k and _fold(k) not in people}
    by_name = {_fold(v): k for k, v in mapping.items()}
    names = []
    # names already found in another text of this call count as known here
    for n in find_names(text, list(known or ()) + list(mapping.values())):
        f = _fold(n)
        if not f or (f not in people and any(f == k or f" {f} " in f" {k} " or f" {k} " in f" {f} "
                                             for k in kept)):
            continue
        if f not in {_fold(x) for x in names}:
            names.append(n)
    # longest first, so "Anna Maria Berg" is replaced before "Anna Maria"
    for n in sorted(names, key=len, reverse=True):
        f = _fold(n)
        ph = by_name.get(f)
        if ph is None:
            ph = f"[PERSON_{len(mapping) + 1}]"
            mapping[ph] = n
            by_name[f] = ph
        words = [_loose(w) for w in n.split()]
        pattern = re.compile(r"(?<![\w])" + r"[\s._-]+".join(words) + r"\.?(?![\w])", re.IGNORECASE)
        text = pattern.sub(ph, text)
    return text, mapping


def unmask(obj, mapping: dict):
    """Put the names back into the cloud's answer (strings, lists, dicts)."""
    if not mapping:
        return obj
    if isinstance(obj, str):
        return _PLACEHOLDER.sub(lambda m: mapping.get(f"[PERSON_{m.group(1)}]", m.group(0)), obj)
    if isinstance(obj, list):
        return [unmask(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: unmask(v, mapping) for k, v in obj.items()}
    return obj
