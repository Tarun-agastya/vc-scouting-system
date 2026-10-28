"""
The one-pager's web search must never run the shared Tavily credits out.
No network here: every provider and the balance check are stubbed.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager"))

import websearch as ws   # noqa: E402

HIT = {"title": "Acme Robotics raises seed", "url": "https://news.example/acme",
       "snippet": "Acme Robotics, founded 2021 in Ulm, raised 2 million."}
OTHER = {"title": "Acme Corp", "url": "https://other.example/x", "snippet": "Acme Corporation sells anvils."}
OWN = {"title": "Acme Robotics", "url": "https://www.acme-robotics.de/about", "snippet": "Acme Robotics home"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated ledger/cache; SearXNG empty; Tavily stubbed and counted."""
    monkeypatch.setattr(ws, "STATE_DIR", tmp_path)
    monkeypatch.setattr(ws, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(ws, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(ws, "_searxng", lambda q: [])
    monkeypatch.setattr(ws, "_fetch", lambda u: "")
    monkeypatch.setattr(ws, "_tavily_key", lambda: "k")
    calls = []
    monkeypatch.setattr(ws, "_tavily", lambda q, exclude=None: calls.append((q, exclude)) or [HIT, OTHER, OWN])
    monkeypatch.setattr(ws, "tavily_balance", lambda: {"used": 100, "limit": 1000, "left": 900})
    # Exa and Serper off unless a test turns them on — the real keys are in .env.
    monkeypatch.setattr(ws, "_exa_key", lambda: "")
    monkeypatch.setattr(ws, "_serper_key", lambda: "")
    monkeypatch.setattr(ws, "_exa", lambda q, exclude=None: pytest.fail("Exa called"))
    monkeypatch.setattr(ws, "_serper", lambda q, exclude=None: pytest.fail("Serper called"))
    monkeypatch.setattr(ws, "serper_balance", lambda: None)
    return calls


def test_paid_search_is_counted_and_capped_per_draft(env):
    rep = ws.search_company("Acme Robotics", "https://acme-robotics.de")
    assert rep.paid == len(env) == ws.MAX_SEARCHES_PER_DRAFT
    assert ws.used_this_month() == rep.paid


def test_regenerating_costs_nothing_thanks_to_the_cache(env):
    ws.search_company("Acme Robotics")
    before = len(env)
    rep = ws.search_company("Acme Robotics")
    assert len(env) == before and rep.paid == 0 and rep.cached == ws.MAX_SEARCHES_PER_DRAFT


def test_free_results_mean_no_paid_search(env, monkeypatch):
    monkeypatch.setattr(ws, "_searxng", lambda q: [HIT])
    rep = ws.search_company("Acme Robotics")
    assert env == [] and rep.paid == 0 and rep.free == ws.MAX_SEARCHES_PER_DRAFT


def test_the_pipeline_reserve_is_never_touched(env, monkeypatch):
    monkeypatch.setattr(ws, "tavily_balance",
                        lambda: {"used": 750, "limit": 1000, "left": ws.TAVILY_RESERVE})
    rep = ws.search_company("Acme Robotics")
    assert env == [] and rep.paid == 0
    assert any("reserved for the scouting pipeline" in n for n in rep.notes)


def test_unknown_balance_means_no_spending(env, monkeypatch):
    monkeypatch.setattr(ws, "tavily_balance", lambda: None)
    rep = ws.search_company("Acme Robotics")
    assert env == [] and any("could not be checked" in n for n in rep.notes)


def test_monthly_cap_stops_spending(env, monkeypatch):
    monkeypatch.setattr(ws, "used_this_month", lambda: ws.MONTHLY_CAP)
    rep = ws.search_company("Acme Robotics")
    assert env == [] and any("monthly limit" in n for n in rep.notes)


def test_paid_search_can_be_switched_off(env):
    rep = ws.search_company("Acme Robotics", allow_paid=False)
    assert env == [] and rep.paid == 0


def test_a_failed_tavily_call_is_not_charged(env, monkeypatch):
    monkeypatch.setattr(ws, "_tavily", lambda q, exclude=None: None)
    rep = ws.search_company("Acme Robotics")
    assert rep.paid == 0 and ws.used_this_month() == 0


def test_only_results_naming_the_company_are_kept_and_own_site_is_excluded(env):
    rep = ws.search_company("Acme Robotics", "https://www.acme-robotics.de")
    assert rep.urls == ["https://news.example/acme"], "other 'Acme's and the own site must be dropped"
    assert all(ex == "acme-robotics.de" for _, ex in env), "Tavily must be told to skip the own site"


def test_a_namesake_is_not_the_company():
    """'Studio Eidola, founded 2020' is a sister company; Eidola Materials was
    founded 2025. Keeping it would have put the wrong year on the page."""
    sister = {"title": "syntheticgeologies", "snippet": "Studio Eidola, founded in 2020 in Zürich"}
    assert not ws._names_company(sister, "Eidola Materials")


def test_search_never_raises_when_everything_is_down(env, monkeypatch):
    monkeypatch.setattr(ws, "tavily_balance", lambda: None)
    monkeypatch.setattr(ws, "_tavily", lambda q, exclude=None: None)
    rep = ws.search_company("Acme Robotics")
    assert rep.results == [] and rep.text == "" and rep.paid == 0


# ── Exa and Serper ───────────────────────────────────────────────────────────

@pytest.fixture
def chain(env, monkeypatch):
    """All three paid providers configured; each call recorded by name."""
    order = []
    monkeypatch.setattr(ws, "_exa_key", lambda: "e")
    monkeypatch.setattr(ws, "_serper_key", lambda: "s")
    monkeypatch.setattr(ws, "serper_balance", lambda: 2400)
    monkeypatch.setattr(ws, "_exa", lambda q, exclude=None: order.append("exa") or [HIT])
    monkeypatch.setattr(ws, "_tavily", lambda q, exclude=None: order.append("tavily") or [HIT])
    monkeypatch.setattr(ws, "_serper", lambda q, exclude=None: order.append("serper") or [HIT])
    return order


def test_exa_is_tried_first_and_charged_in_dollars(chain):
    rep = ws.search_company("Acme Robotics")
    assert chain == ["exa"] * ws.MAX_SEARCHES_PER_DRAFT and rep.paid == ws.MAX_SEARCHES_PER_DRAFT
    assert ws.exa_used_this_month() == pytest.approx(ws.EXA_COST_USD * rep.paid)
    assert ws.used_this_month() == 0, "Exa spend must not count against Tavily"


def test_a_failed_exa_call_falls_through_to_tavily(chain, monkeypatch):
    monkeypatch.setattr(ws, "_exa", lambda q, exclude=None: chain.append("exa") or None)
    rep = ws.search_company("Acme Robotics")
    assert chain[:2] == ["exa", "tavily"] and rep.paid == ws.MAX_SEARCHES_PER_DRAFT
    assert ws.exa_used_this_month() == 0 and ws.used_this_month() == rep.paid


def test_exa_monthly_budget_stops_exa(chain, monkeypatch):
    monkeypatch.setattr(ws, "exa_used_this_month", lambda: ws.EXA_MONTHLY_USD)
    ws.search_company("Acme Robotics")
    assert "exa" not in chain and chain[0] == "tavily"


def test_serper_is_last_and_keeps_the_pipeline_reserve(chain, monkeypatch):
    monkeypatch.setattr(ws, "_exa", lambda q, exclude=None: None)
    monkeypatch.setattr(ws, "_tavily", lambda q, exclude=None: None)
    rep = ws.search_company("Acme Robotics")
    assert chain == ["serper"] * ws.MAX_SEARCHES_PER_DRAFT
    assert ws.serper_used_this_month() == rep.paid

    chain.clear()
    monkeypatch.setattr(ws, "serper_balance", lambda: ws.SERPER_RESERVE)
    rep = ws.search(name="Acme Robotics", queries=["Acme Robotics team"])
    assert chain == [] and any("Serper" in n and "reserved" in n for n in rep.notes)


def test_unknown_serper_balance_means_no_serper(chain, monkeypatch):
    monkeypatch.setattr(ws, "_exa", lambda q, exclude=None: None)
    monkeypatch.setattr(ws, "_tavily", lambda q, exclude=None: None)
    monkeypatch.setattr(ws, "serper_balance", lambda: None)
    rep = ws.search_company("Acme Robotics")
    assert chain == [] and rep.paid == 0


def test_the_per_draft_limit_counts_every_provider(chain, monkeypatch):
    monkeypatch.setattr(ws, "_exa", lambda q, exclude=None: chain.append("exa") or None)
    rep = ws.search("Acme Robotics", ["a", "b", "c", "d"], max_paid=2)
    assert rep.paid == 2 and chain.count("tavily") == 2


def test_exa_and_serper_results_are_mapped_to_the_common_shape(monkeypatch):
    class R:
        def __init__(self, data): self._d = data
        def raise_for_status(self): pass
        def json(self): return self._d
    import httpx
    monkeypatch.setattr(ws, "_exa_key", lambda: "e")
    monkeypatch.setattr(ws, "_serper_key", lambda: "s")
    sent = {}
    def post(url, **kw):
        sent[url] = kw["json"]
        if "exa" in url:
            return R({"results": [{"url": "https://a.de", "title": "A", "highlights": ["Acme  raised", "2M"],
                                   "publishedDate": "2025-03-01T00:00:00.000Z"}, {"title": "no url"}]})
        return R({"organic": [{"link": "https://b.de", "title": "B", "snippet": "Acme", "date": "Mar 1, 2025"}]})
    monkeypatch.setattr(httpx, "post", post)
    assert ws._exa("q", exclude="acme.de") == [
        {"title": "A", "url": "https://a.de", "snippet": "Acme raised 2M", "published_date": "2025-03-01"}]
    assert sent[ws.EXA_SEARCH]["excludeDomains"] == ["acme.de"]
    assert ws._serper("q", exclude="acme.de") == [
        {"title": "B", "url": "https://b.de", "snippet": "Acme", "published_date": "Mar 1, 2025"}]
    assert sent[ws.SERPER_SEARCH]["q"] == "q -site:acme.de"


# ── Noise is not an answer (aquiAIo, Oct 2026) ───────────────────────────────

NOISE = {"title": "Hotels.com - Deals & Discounts", "url": "https://www.hotels.com/",
         "snippet": "Book hotels worldwide."}


def test_free_noise_falls_through_to_paid_search(env, monkeypatch):
    """SearXNG answered every query about 'aquiAIo' with unrelated pages; that
    must not count as an answer and stop the paid fallback."""
    monkeypatch.setattr(ws, "_searxng", lambda q: [NOISE])
    rep = ws.search_company("Acme Robotics")
    assert rep.paid == len(env) == ws.MAX_SEARCHES_PER_DRAFT
    assert "https://news.example/acme" in rep.urls and "https://www.hotels.com/" not in rep.urls


def test_cached_free_noise_does_not_block_a_later_paid_run(env, monkeypatch):
    monkeypatch.setattr(ws, "_searxng", lambda q: [NOISE])
    ws.search_company("Acme Robotics", allow_paid=False)
    assert env == []
    rep = ws.search_company("Acme Robotics")
    assert rep.paid == ws.MAX_SEARCHES_PER_DRAFT, "cached noise must not stand in for an answer"


def test_a_paid_empty_answer_is_never_bought_twice(env, monkeypatch):
    monkeypatch.setattr(ws, "_tavily", lambda q, exclude=None: env.append(q) or [])
    ws.search_company("Acme Robotics")
    before = len(env)
    rep = ws.search_company("Acme Robotics")
    assert len(env) == before and rep.paid == 0


def test_a_result_on_the_companys_own_domain_is_an_answer(env, monkeypatch):
    """No title or snippet naming it, but the domain is the name: that is how a
    missing website is found, so it is not noise."""
    monkeypatch.setattr(ws, "_searxng", lambda q: [{"title": "Home", "url": "https://acmerobotics.de/",
                                                    "snippet": "Welcome"}])
    rep = ws.search_company("Acme Robotics")
    assert env == [] and rep.paid == 0
