"""
One-pagers from the HubDrive database (no deck): the record is only a lead;
the website, the source article and targeted searches supply the facts.
No network, no model, no database: every outside call is stubbed.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager"))

import generate as gen    # noqa: E402
import research           # noqa: E402
import sitereader         # noqa: E402
import websearch as ws    # noqa: E402


# ── telling the company's own site apart from pages about it ─────────────────

@pytest.mark.parametrize("url,name,own", [
    ("https://bliro.io", "Bliro", True), ("https://getbliro.com", "Bliro", True),
    ("https://atira.ai/", "Atira GmbH", True), ("https://eidolamaterials.ch/", "Eidola Materials", True),
    ("https://www.hula.earth", "Hula Earth", True),
    ("https://www.munich-startup.de/news/atira-erhaelt-13-millionen", "Atira", False),
    ("https://tech.eu/2026/09/03/atira-raises", "Atira", False),
    ("https://atirahotels.com/management", "Atira", False),
])
def test_official_domain(url, name, own):
    assert sitereader.is_official_domain(url, name) is own


def test_a_namesakes_profile_page_is_dropped():
    """Searching 'Atira' returned CB Insights' page for 'Atira Hotels'."""
    hotels = {"title": "Atira Hotels - People", "url": "https://www.cbinsights.com/company/atira-hotels/people",
              "snippet": "Atira Hotels management team"}
    ours = {"title": "Atira", "url": "https://www.cbinsights.com/company/atira", "snippet": "Atira builds AI"}
    assert not ws._names_company(hotels, "Atira")
    assert ws._names_company(ours, "Atira")


def test_another_domain_on_the_same_name_is_another_company(monkeypatch):
    rep = ws.SearchReport(results=[
        {"url": "https://atira.ai/product", "title": "Atira", "snippet": "Atira"},
        {"url": "https://atirahotels.com/x", "title": "Atira Hotels", "snippet": "Atira"},
        {"url": "https://fortune.com/atira-raises", "title": "Atira raises", "snippet": "Atira"}])
    monkeypatch.setattr(ws, "_fetch", lambda u: "")
    ws.rebuild(rep, "Atira", "https://atira.ai/")
    assert [r["url"] for r in rep.results] == ["https://fortune.com/atira-raises"]


def test_third_party_pages_contribute_only_paragraphs_about_the_company():
    page = "Newsletter.\nQuilva raised 5M for robots.\nAtira raised 13M.\nIt automates RFQs.\nOther co sells shoes."
    assert sitereader.name_excerpt(page, "Atira") == "Atira raised 13M. It automates RFQs."


# ── the checklist of what a one-pager needs ──────────────────────────────────

def test_coverage_finds_what_is_there_and_what_is_not():
    text = ("Atira develops an AI platform for industrial sales. Customers include Siemens. "
            "It saves 40 % of quoting time. Founded in 2024, based in Munich. Sold as SaaS subscription.")
    c = research.coverage(text)
    assert c["product"] and c["traction"] and c["figures"] and c["founded"] and c["business_model"]
    assert c["location"]
    assert not c["competition"] and not c["team"]


def test_the_record_lead_leaves_out_founders_and_tags():
    rec = {"name": "Atira", "description": "AI for sales", "founders": ["Christian Lindner"],
           "tags": ["24 Hours"], "city": "Munich"}
    text = research.record_text(rec)
    assert "Lindner" not in text and "24 Hours" not in text and "City: Munich" in text


# ── research: free sources first, searches only for the gaps ─────────────────

@pytest.fixture
def offline(monkeypatch, tmp_path):
    """Stub every outside call; record which searches would have run."""
    calls = []
    site = sitereader.SiteRead(url="https://atira.ai/", pages=[(
        "https://atira.ai/", "Atira develops an AI platform for industrial sales teams. Customers include "
        "Siemens and Bosch. It cuts quoting time by 40 %. Sold as a SaaS subscription. "
        "Impressum: Atira GmbH, 80331 München. Founded in 2024.")])
    monkeypatch.setattr(sitereader, "read_site", lambda url: site)
    monkeypatch.setattr(sitereader, "read_article",
                        lambda url, name: ("Munich-based Atira raised 13M for AI in industrial sales.", ["https://atira.ai/"]))

    def fake_search(name, queries, website=None, *, allow_paid=True, max_paid=2, rep=None):
        rep = rep or ws.SearchReport()
        for q in queries:
            if q not in rep.queries:
                rep.queries.append(q)
                calls.append(q)
        return rep
    monkeypatch.setattr(research.websearch, "search", fake_search)
    monkeypatch.setattr(research.websearch, "all_result_urls", lambda rep: [])
    monkeypatch.setattr(research.websearch, "rebuild", lambda rep, name, website=None: None)
    return calls


def test_research_finds_the_website_free_and_searches_only_the_gaps(offline):
    rec = {"id": "x", "name": "Atira", "website": "https://www.munich-startup.de/news/atira",
           "source_url": "https://tech.eu/atira-raises", "city": "Munich"}
    res = research.run(rec, log=lambda m: None)
    assert res.website == "https://atira.ai/" and res.website_via == "a link in the source article"
    assert res.article.startswith("Munich-based Atira raised")
    assert res.missing == ["competition", "team"]
    gap_queries = [q for q in offline if q != research.FACTS_QUERY.format(name="Atira")]
    assert gap_queries == ["Atira competitors alternatives", "Atira team size employees",
                           "Atira linkedin employees"], \
        "only the uncovered items are searched for — plus LinkedIn when team size is unsettled (F4)"


def test_still_missing_items_become_open_questions(offline):
    res = research.run({"id": "x", "name": "Atira", "source_url": "https://tech.eu/a"}, log=lambda m: None)
    qs = research.missing_questions(res)
    assert any("Competitors" in q and "Your input" in q for q in qs)
    # Team size / founding year / location are asked once, field by field, by
    # generate.build_yaml — not a second time here.
    assert not any("Team size" in q for q in qs)


def test_a_team_number_must_sit_next_to_a_team_word():
    import facts
    c = facts.extract_candidates([facts.Source("own_site", "https://b.io", "spart 6 bis 8 Stunden pro Woche"),
                                  facts.Source("aggregator", "https://p", "bliro has 6 total employees")])
    assert [(x.value, x.kind) for x in c["team_size"]] == [("6", "aggregator")]


# ── generate.py --record end to end ───────────────────────────────────────────

def test_record_mode_writes_both_languages_with_sources_and_research(offline, tmp_path, monkeypatch):
    import yaml
    monkeypatch.setattr(gen, "DATA_DIR", tmp_path)
    monkeypatch.setattr(gen, "ASSETS_DIR", tmp_path / "assets")
    monkeypatch.setattr(gen, "DECKS_DIR", tmp_path / "decks")
    monkeypatch.setattr(gen.logo_fetch, "fetch_logo",
                        lambda url, out: {"found": False, "source": None, "path": None, "note": "none."})
    rec = tmp_path / "rec.json"
    rec.write_text(json.dumps({"id": "abc-1", "name": "Atira", "source_url": "https://tech.eu/a",
                               "city": "Munich", "description": "AI for industrial sales"}))
    monkeypatch.setattr(sys, "argv", ["generate.py", "--record", str(rec), "--no-llm"])
    assert gen.main() == 0
    de = yaml.safe_load((tmp_path / "atira.de.yaml").read_text(encoding="utf-8"))
    en = yaml.safe_load((tmp_path / "atira.en.yaml").read_text(encoding="utf-8"))
    assert de["source_record"] == {"id": "abc-1", "name": "Atira"} and en["source_record"]["id"] == "abc-1"
    assert de["website"] == "https://atira.ai/"
    assert any("HubDrive database record" in s and "lead only" in s for s in de["sources"])
    assert any("Website pages read: https://atira.ai/" in s for s in de["sources"])
    assert de["research"]["missing"] == ["competition", "team"]
    assert any("identified automatically" in q for q in de["review"]["open_questions"])


def test_deck_and_record_are_mutually_exclusive(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["generate.py", "--name", "X"])
    assert gen.main() == 1
    assert "exactly one of --deck" in capsys.readouterr().out


# ── the batch limit in the API ────────────────────────────────────────────────

def test_the_api_refuses_more_than_max_batch():
    import asyncio
    from fastapi import HTTPException
    from api.routes import onepager as route

    body = route.FromDatabase(startup_ids=[f"id{i}" for i in range(route.MAX_BATCH + 1)])
    with pytest.raises(HTTPException) as e:
        asyncio.run(route.create_from_database(body))
    asyncio.set_event_loop(asyncio.new_event_loop())
    assert e.value.status_code == 422 and f"At most {route.MAX_BATCH}" in e.value.detail


def test_record_mode_keeps_fact_candidates_and_flags_disagreement(offline, tmp_path, monkeypatch):
    """F1 end to end: the YAML says where each value came from, and a
    disagreement between sources becomes the first open question."""
    import yaml
    monkeypatch.setattr(gen, "DATA_DIR", tmp_path)
    monkeypatch.setattr(gen, "ASSETS_DIR", tmp_path / "assets")
    monkeypatch.setattr(gen, "DECKS_DIR", tmp_path / "decks")
    monkeypatch.setattr(gen.logo_fetch, "fetch_logo",
                        lambda url, out: {"found": False, "source": None, "path": None, "note": "none."})
    web = ws.SearchReport(results=[
        {"url": "https://pitchbook.com/profiles/company/1", "text": "Atira has 6 total employees."},
        {"url": "https://www.linkedin.com/company/atira", "text": "Atira | Employees - Now: 28"}])
    real_run = research.run
    def run_with_web(rec, **kw):
        res = real_run(rec, **kw)
        res.web = web
        return res
    monkeypatch.setattr(gen.research, "run", run_with_web)
    rec = tmp_path / "rec.json"
    rec.write_text(json.dumps({"id": "abc-1", "name": "Atira", "source_url": "https://tech.eu/a",
                               "employee_count": "1-10"}))
    monkeypatch.setattr(sys, "argv", ["generate.py", "--record", str(rec), "--no-llm"])
    assert gen.main() == 0
    de = yaml.safe_load((tmp_path / "atira.de.yaml").read_text(encoding="utf-8"))
    team = {(c["value"], c["kind"]) for c in de["fact_candidates"]["team_size"]}
    assert {("6", "aggregator"), ("28", "linkedin"), ("1–10", "database")} <= team
    # F2: LinkedIn (28) outranks PitchBook (6) and the database (1–10).
    assert de["team_size"] == "ca. 28"
    assert de["facts"]["team_size"]["source"]["kind"] == "linkedin"
    q = next(q for q in de["review"]["open_questions"] if q.startswith("Team size: sources disagree"))
    assert "pitchbook.com" in q and "'ca. 28'" in q



# ── F4: finding the facts in the first place ──────────────────────────────────

def test_the_other_language_versions_navigation_is_read():
    from bs4 import BeautifulSoup
    html = ('<html><head><link rel="alternate" hreflang="en" href="https://bliro.io/en">'
            '<link rel="alternate" hreflang="de" href="https://bliro.io/de"></head>'
            '<body><a href="/en">EN</a><a href="https://other.com/en">x</a></body></html>')
    homes = sitereader._language_homes(BeautifulSoup(html, "html.parser"), "https://bliro.io/de")
    assert homes == ["https://bliro.io/en"]


def test_facts_and_imprint_pages_keep_more_text():
    long = "<html><body><article>" + ("Bliro facts sentence. " * 400) + "</article></body></html>"
    assert len(sitereader._extract(long, "https://bliro.io/en/facts")) > sitereader.PAGE_CHARS
    assert len(sitereader._extract(long, "https://bliro.io/en/solutions")) <= sitereader.PAGE_CHARS


def test_no_extra_linkedin_search_when_the_team_size_is_settled(offline, monkeypatch):
    site = sitereader.SiteRead(url="https://atira.ai/", pages=[(
        "https://atira.ai/company", "Atira GmbH, 80331 München. Founded in 2024. We are a team of 25 people "
        "building an AI platform for industrial sales. Customers include Siemens. 40 % faster. "
        "Sold as SaaS subscription, unlike manual processes.")])
    monkeypatch.setattr(sitereader, "read_site", lambda url: site)
    research.run({"id": "x", "name": "Atira", "source_url": "https://tech.eu/a"}, log=lambda m: None)
    assert "Atira linkedin employees" not in offline


# ── Website only: no deck, not in the database (8 Oct 2026, REVAMP CDI) ───────

def test_website_only_builds_from_the_web(offline, tmp_path, monkeypatch):
    import yaml
    monkeypatch.setattr(gen, "DATA_DIR", tmp_path)
    monkeypatch.setattr(gen, "ASSETS_DIR", tmp_path / "assets")
    monkeypatch.setattr(gen, "DECKS_DIR", tmp_path / "decks")
    monkeypatch.setattr(gen.logo_fetch, "fetch_logo",
                        lambda url, out: {"found": False, "source": None, "path": None, "note": "none."})
    monkeypatch.setattr(sys, "argv", ["generate.py", "--name", "Atira", "--url", "https://atira.ai/", "--no-llm"])
    assert gen.main() == 0
    de = yaml.safe_load((tmp_path / "atira.de.yaml").read_text(encoding="utf-8"))
    assert de["website"] == "https://atira.ai/"
    assert "source_record" not in de and de.get("research")
    assert any("No pitch deck or database record" in s for s in de["sources"])
    assert not any("HubDrive database record" in s for s in de["sources"])


def test_without_deck_record_or_website_it_refuses(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["generate.py", "--name", "X"])
    assert gen.main() == 1
    assert "--url" in capsys.readouterr().out


def test_js_built_navigation_is_probed_at_the_usual_addresses(monkeypatch):
    """REVAMP CDI: Impressum and 'Über uns' exist but no <a> links point there."""
    class R:
        def __init__(self, url, text): self.url, self.text = url, text
    pages = {"https://revamp-cdi.de/": "<html><title>REVAMP CDI</title><body><p>" + "AIES verbindet Maschinen. " * 20 + "</p></body></html>",
             "https://revamp-cdi.de/impressum.html": "<html><body><article>REVAMP CDI GmbH, Anton-Huber-Straße 20, 73430 Aalen. " * 3 + "</article></body></html>",
             "https://revamp-cdi.de/ueber-uns.html": "<html><body><article>Gründer Tom Röger verbindet Automatisierung und KI. " * 3 + "</article></body></html>"}
    def fake_get(url):
        if url not in pages:
            raise RuntimeError("404")
        return R(url, pages[url])
    monkeypatch.setattr(sitereader, "_get", fake_get)
    monkeypatch.setattr(sitereader, "_extract", lambda html, url: " ".join(
        __import__("re").sub("<[^>]+>", " ", html).split())[:2500])
    r = sitereader.read_site("https://revamp-cdi.de/")
    urls = [u for u, _ in r.pages]
    assert "https://revamp-cdi.de/impressum.html" in urls and "https://revamp-cdi.de/ueber-uns.html" in urls


def test_a_redirected_site_still_counts_as_the_companys_own():
    """blinkin.io redirects to blinkin.de (8 Oct 2026): its Impressum was read
    as a third-party page, so its address never counted."""
    res = research.Research(name="Blinkin", website="https://blinkin.io")
    res.site = sitereader.SiteRead(url="https://blinkin.de/", pages=[
        ("https://blinkin.de/de/imprint/", "BlinkIN GmbH Raphaelweg 5 85625 Baiern")])
    srcs = research.sources(res)
    assert [s.kind for s in srcs] == ["own_imprint"]
    import facts
    assert [c.value for c in facts.extract_candidates(srcs, "Blinkin")["location"]] == ["Baiern"]


# ── a website typed by a person ───────────────────────────────────────────────

@pytest.mark.parametrize("typed,clean", [
    ("kontext.security", "https://kontext.security"),
    ("  https://kontext.security/ ", "https://kontext.security/"),
    ("www.kontext.security", "https://www.kontext.security"),
])
def test_a_typed_website_is_cleaned(typed, clean):
    from api.routes import onepager as route
    assert route.normalize_website(typed) == clean


@pytest.mark.parametrize("typed", ["not a site", "kontext"])
def test_a_typed_non_website_is_refused(typed):
    from fastapi import HTTPException
    from api.routes import onepager as route
    with pytest.raises(HTTPException) as e:
        route.normalize_website(typed)
    assert e.value.status_code == 422


def test_a_listing_site_is_not_accepted_as_the_startups_website():
    from fastapi import HTTPException
    from api.routes import onepager as route
    with pytest.raises(HTTPException) as e:
        route.normalize_website("https://www.munich-startup.de/")
    assert "listing site" in e.value.detail


def test_a_bad_website_stops_the_batch_before_anything_is_saved(monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from api.routes import onepager as route

    saved = []
    monkeypatch.setattr(route, "_batch_names", lambda ids: {i: "X" for i in ids})
    monkeypatch.setattr(route, "save_website", lambda i, w: saved.append((i, w)))
    monkeypatch.setattr(route, "_batch_running", lambda: False)
    body = route.FromDatabase(startup_ids=["a", "b"], websites={"a": "good.example", "b": "not a site"})
    with pytest.raises(HTTPException) as e:
        asyncio.run(route.create_from_database(body))
    asyncio.set_event_loop(asyncio.new_event_loop())
    assert e.value.status_code == 422 and saved == []


# ── website identity: umlauts and bare domains (Oct 2026: Thüga, Invoice Converter) ──

@pytest.mark.parametrize("url,name,ok", [
    ("https://www.thuega.de", "Thüga", True),          # German transliteration ü -> ue
    ("https://thuga.de", "Thüga", True),               # plain unicode folding still works
    ("https://www.muellerbau.de", "Müllerbau GmbH", True),
    ("https://www.kontext.com", "Thüga", False),
    ("Invoice-Converter.com", "Invoice Converter", True),
])
def test_official_domain_handles_umlauts(url, name, ok):
    assert sitereader.is_official_domain(url, name) is ok


def test_a_website_without_scheme_becomes_a_full_url(monkeypatch):
    monkeypatch.setattr(research.sitereader, "read_site", lambda url: research.sitereader.SiteRead(url=url))
    monkeypatch.setattr(research.sitereader, "read_article", lambda url: None)
    res = research.run({"id": "x", "name": "Invoice Converter", "website": "Invoice-Converter.com"},
                       allow_web=False, log=lambda m: None)
    assert res.website == "https://Invoice-Converter.com"


def test_a_slow_or_refusing_page_never_holds_the_run(monkeypatch):
    """bbi-online.org answered 503 + Retry-After and held Syniotec's run 12 hours."""
    import httpx
    calls = []

    def fake_get(url, **kw):
        calls.append(kw.get("timeout"))
        return httpx.Response(503, headers={"Retry-After": "43200"}, text="busy",
                              request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    assert ws._fetch("https://www.bbi-online.org/x") == ""
    assert calls == [ws.FETCH_TIMEOUT_S]          # one bounded attempt, no retry loop
