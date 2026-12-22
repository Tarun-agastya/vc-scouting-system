"""The dashboard's credits card: real balances where the provider has an API,
an honest estimate for Exa, and nothing breaks when a provider is down."""
import json

from processing import search_credits as sc


def test_exa_left_is_credit_minus_both_callers_spend(monkeypatch, tmp_path):
    from config import settings
    monkeypatch.setattr(settings, "exa_api_key", "e")
    monkeypatch.setattr(settings, "exa_credit_usd", 10.0)
    monkeypatch.setattr(sc, "_ledgers", lambda: ({"2026-09": {"exa_usd": 1.0}, "2026-10": {"exa_usd": 0.5}},
                                                 {"2026-10": {"exa_usd": 0.25, "credits": 3}}))
    monkeypatch.setattr(sc, "_tavily", lambda k: {"configured": True, "ok": True, "left": 7, "limit": 1000})
    monkeypatch.setattr(sc, "_serper", lambda k: {"configured": False})
    monkeypatch.setattr(sc, "_searxng", lambda u: True)
    out = sc.status(force=True)
    exa = out["providers"]["exa"]
    assert exa["estimated"] and exa["spent_usd"] == 1.75 and exa["left_usd"] == 8.25
    assert exa["left_searches"] == int(8.25 / 0.007)
    assert out["providers"]["serper"] == {"configured": False}
    json.dumps(out)                       # must be JSON-serialisable for the API


def test_an_unreachable_provider_is_reported_not_raised(monkeypatch):
    import httpx

    def boom(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx, "get", boom)
    assert sc._tavily("k") == {"configured": True, "ok": False, "error": "ConnectError"}
    assert sc._serper("k")["ok"] is False
    assert sc._tavily(None) == {"configured": False}


def test_our_own_count_wins_when_tavilys_balance_lags(monkeypatch):
    from datetime import datetime
    month = datetime.now().strftime("%Y-%m")
    monkeypatch.setattr(sc, "_ledgers", lambda: ({month: {"tavily": 880}}, {month: {"credits": 20}}))
    monkeypatch.setattr(sc, "_tavily", lambda k: {"configured": True, "ok": True, "left": 891, "limit": 1000})
    monkeypatch.setattr(sc, "_serper", lambda k: {"configured": False})
    monkeypatch.setattr(sc, "_searxng", lambda u: True)
    assert sc.status(force=True)["providers"]["tavily"]["left"] == 100
