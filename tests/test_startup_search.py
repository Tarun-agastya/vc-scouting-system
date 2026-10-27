"""
Browse search (27 Oct 2026): every word anywhere, umlauts folded, typos in
names, best match first, meaning-only matches marked. Pure — the index is a
small fake and the meaning scores are handed in, so no DB, Ollama or Qdrant.
"""
import pytest

from processing import startup_search as ss


def _row(i, name, short="", desc="", tags=(), industry="", city="", country="Germany", web=""):
    r = {"id": i, "name": ss.fold(name), "name_raw": name, "tags": ss.fold(" ".join(tags)),
         "industry": ss.fold(industry), "tech": "", "place": ss.fold(f"{city} {country}"),
         "short": ss.fold(short), "desc": ss.fold(desc), "web": ss.fold(web)}
    r["all"] = " ".join(r[k] for k in ("name", "tags", "industry", "tech", "place", "short", "desc", "web"))
    return r


ROWS = [
    _row("p", "Personio", "HR software for SMEs", city="München", industry="HR Tech"),
    _row("f", "Factorial", "HR platform, a Personio competitor", city="Barcelona", country="Spain"),
    _row("t", "tozero", "Battery recycling for lithium", tags=["battery", "recycling"], city="Munich"),
    _row("a", "AI+MUNICH", "Munich AI community", city="Munich"),
    _row("s", "Saidly", "Said what you said", city="Berlin"),
    _row("b", "BauPay", "Payments for Baustellen", city="Ulm"),
    _row("h", "Thüga", "Municipal utilities network", city="München"),
    _row("r", "Rebaba", "Second-life energy storage", city="Stockholm", country="Sweden"),
]


@pytest.fixture(autouse=True)
def fake_index(monkeypatch):
    monkeypatch.setattr(ss, "index", lambda db: ROWS)


def ids(q, sem=None, allowed=None):
    return [i for i, _, _ in ss.rank(None, q, allowed, sem=sem)]


def test_exact_name_comes_first_then_mentions():
    assert ids("Personio") == ["p", "f"]


def test_every_word_must_appear_somewhere_not_as_one_phrase():
    assert ids("munich ai") == ["a"], "used to need the literal phrase 'munich ai'"


def test_umlauts_and_city_synonyms_fold():
    assert ids("thuga") == ["h"]
    assert set(ids("munchen hr")) == {"p"}
    assert "p" in ids("munich hr"), "Munich finds a record stored as München"


def test_a_misspelt_name_still_finds_it_and_says_so():
    (hit,) = ss.rank(None, "persnio", sem={})
    assert hit[0] == "p" and hit[2] == "fuzzy"


def test_a_short_word_is_not_found_inside_another():
    assert "s" not in ids("ai"), '"ai" must not match "said"'
    assert ids("bau") == ["b"], "but a 3-letter word may start a compound (Baustellen)"


def test_meaning_adds_close_records_marked_related():
    out = ss.rank(None, "battery recycling", sem={"r": 0.62, "t": 0.60, "s": 0.51})
    assert [i for i, _, _ in out] == ["t", "r"]
    assert dict((i, how) for i, _, how in out) == {"t": "keyword", "r": "related"}


def test_weak_meaning_matches_are_left_out():
    assert ids("energy storage xyz", sem={"r": 0.57}) == [], "below SEM_MIN is noise"


def test_other_filters_are_respected():
    assert ids("Personio", allowed={"f"}) == ["f"]


def test_nothing_for_nonsense():
    assert ids("xyzzy qwerty", sem={}) == []


def test_fold_and_terms():
    assert ss.fold("Straße & Café-Bar") == "strasse cafe bar"
    assert ss.terms("startups in Munich") == ["munich"]
