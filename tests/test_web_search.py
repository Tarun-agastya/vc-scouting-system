"""
ingestion/web_search.py — provider chain and the SearXNG fallback (11 Aug 2026).

No real network calls: httpx.get/post are monkeypatched with a small fake
response, so these run offline and don't depend on Docker/SearXNG actually
being up (the live container is verified separately, by hand, against the
real docker-compose service).
"""
import httpx
import pytest

from ingestion import web_search


class _FakeResponse:
    def __init__(self, json_data=None, status_code=200):
        self._json = json_data or {}
        self.status_code = status_code
        self.text = ""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=None, response=self)

    def json(self):
        return self._json


# ── provider order ───────────────────────────────────────────────────────────

def test_provider_order_is_paid_first_then_free():
    """Paid APIs first: SearXNG's Bing/Yep answered a startup query with
    unrelated pages, and callers stage facts from these results. Serper is the
    last paid one because its 2,500 credits are one-time."""
    names = [name for name, _ in web_search._PROVIDERS]
    assert names == ["exa", "tavily", "serper", "searxng", "duckduckgo"]


# ── SearXNG result parsing ───────────────────────────────────────────────────

def test_searxng_maps_content_field_to_snippet(monkeypatch):
    """SearXNG's JSON schema calls the field 'content', not 'snippet' like
    Tavily/DuckDuckGo — this is the one real translation this function does."""
    def fake_get(url, params=None, timeout=None):
        assert "/search" in url
        assert params["format"] == "json"
        return _FakeResponse({"results": [
            {"title": "Acme GmbH", "url": "https://acme.de", "content": "A widget maker."},
        ]})

    monkeypatch.setattr(web_search.httpx, "get", fake_get)
    out = web_search._search_searxng("Acme GmbH Memmingen", 5, 15.0)
    assert out == [{"title": "Acme GmbH", "url": "https://acme.de", "snippet": "A widget maker."}]


def test_searxng_drops_results_with_no_url(monkeypatch):
    monkeypatch.setattr(web_search.httpx, "get", lambda *a, **k: _FakeResponse(
        {"results": [{"title": "no url", "content": "x"}, {"title": "ok", "url": "https://x.de"}]}))
    out = web_search._search_searxng("q", 5, 15.0)
    assert len(out) == 1 and out[0]["url"] == "https://x.de"


def test_searxng_respects_max_results(monkeypatch):
    many = [{"title": str(i), "url": f"https://x{i}.de"} for i in range(10)]
    monkeypatch.setattr(web_search.httpx, "get", lambda *a, **k: _FakeResponse({"results": many}))
    assert len(web_search._search_searxng("q", 3, 15.0)) == 3


def test_searxng_bad_status_raises_and_is_caught_by_the_chain(monkeypatch):
    """A 403 (JSON format not enabled) or a container-down error must fall
    through to the next provider, never crash the caller."""
    def fake_get(*a, **k):
        return _FakeResponse(status_code=403)
    monkeypatch.setattr(web_search.httpx, "get", fake_get)
    with pytest.raises(Exception):
        web_search._search_searxng("q", 5, 15.0)


# ── fallthrough behaviour of search() ───────────────────────────────────────

def test_search_falls_through_tavily_to_searxng(monkeypatch):
    """No Tavily key configured -> SearXNG should be tried next and its
    result returned, without ever reaching DuckDuckGo."""
    from config import settings
    monkeypatch.setattr(settings, "tavily_api_key", None)

    calls = []
    def fake_searxng(query, max_results, timeout):
        calls.append("searxng")
        return [{"title": "t", "url": "https://x.de", "snippet": "s"}]
    def fake_ddg(*a, **k):
        calls.append("duckduckgo")
        raise AssertionError("should not reach DuckDuckGo")

    monkeypatch.setattr(web_search, "_search_searxng", fake_searxng)
    monkeypatch.setattr(web_search, "_search_duckduckgo", fake_ddg)
    monkeypatch.setattr(web_search, "_PROVIDERS", [
        ("tavily", web_search._search_tavily),
        ("searxng", fake_searxng),
        ("duckduckgo", fake_ddg),
    ])

    out = web_search.search("Acme GmbH")
    assert calls == ["searxng"]
    assert out and out[0]["url"] == "https://x.de"


def test_search_falls_through_all_three_to_empty_list(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(web_search, "_PROVIDERS", [
        ("tavily", boom), ("searxng", boom), ("duckduckgo", boom)])
    assert web_search.search("Acme GmbH") == []


# ── Exa and Serper (27 Oct 2026) ─────────────────────────────────────────────

@pytest.fixture
def paid(tmp_path, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "search_usage_path", str(tmp_path / "usage.json"))
    monkeypatch.setattr(settings, "exa_api_key", "e")
    monkeypatch.setattr(settings, "serper_api_key", "s")
    monkeypatch.setattr(settings, "exa_monthly_usd", 1.0)
    monkeypatch.setattr(settings, "serper_monthly_cap", 2)
    return settings


def test_exa_maps_highlights_and_records_its_real_cost(paid, monkeypatch):
    monkeypatch.setattr(web_search.httpx, "post", lambda *a, **k: _FakeResponse({
        "costDollars": {"total": 0.008},
        "results": [{"url": "https://a.de", "title": "A", "highlights": ["Acme  makes", "widgets."]},
                    {"title": "no url"}]}))
    out = web_search._search_exa("Acme", 5, 15.0)
    assert out == [{"title": "A", "url": "https://a.de", "snippet": "Acme makes widgets."}]
    assert web_search.usage_this_month()["exa_usd"] == pytest.approx(0.008)


def test_exa_stops_at_its_monthly_budget(paid, monkeypatch):
    monkeypatch.setattr(web_search, "usage_this_month", lambda: {"exa_usd": 1.0, "serper": 0})
    monkeypatch.setattr(web_search.httpx, "post", lambda *a, **k: pytest.fail("Exa called over budget"))
    with pytest.raises(web_search._SearchUnavailable):
        web_search._search_exa("Acme", 5, 15.0)


def test_serper_maps_organic_results_and_stops_at_its_cap(paid, monkeypatch):
    monkeypatch.setattr(web_search.httpx, "post", lambda *a, **k: _FakeResponse(
        {"organic": [{"link": "https://b.de", "title": "B", "snippet": "Acme"}]}))
    assert web_search._search_serper("Acme", 5, 15.0) == [
        {"title": "B", "url": "https://b.de", "snippet": "Acme"}]
    web_search._search_serper("Acme", 5, 15.0)
    with pytest.raises(web_search._SearchUnavailable):
        web_search._search_serper("Acme", 5, 15.0)
    assert web_search.usage_this_month()["serper"] == 2


def test_a_failed_paid_call_is_not_recorded(paid, monkeypatch):
    monkeypatch.setattr(web_search.httpx, "post", lambda *a, **k: _FakeResponse(status_code=402))
    with pytest.raises(Exception):
        web_search._search_exa("Acme", 5, 15.0)
    assert web_search.usage_this_month() == {"exa_usd": 0.0, "serper": 0, "tavily": 0}


def test_empty_searxng_falls_through_but_an_empty_paid_answer_is_final(monkeypatch):
    calls = []
    def provider(name, result):
        return name, lambda *a: calls.append(name) or result
    monkeypatch.setattr(web_search, "_PROVIDERS", [
        provider("searxng", []), provider("exa", []), provider("tavily", [{"url": "x"}])])
    assert web_search.search("Acme") == []
    assert calls == ["searxng", "exa"], "Exa's empty answer must not be paid for again at Tavily"
