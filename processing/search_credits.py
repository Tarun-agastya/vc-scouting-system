"""
How much paid web-search credit is left, for the dashboard (27 Oct 2026).

Three paid providers back web search (ingestion/web_search.py for the
pipeline, templates/one_pager/websearch.py for one-pagers):

  Tavily  1,000 credits a month    real balance from its /usage API
  Serper  2,500 credits, one-time  real balance from its /account API
  Exa     a dollar credit          NO balance API — estimated as
                                   settings.exa_credit_usd minus everything
                                   both callers have recorded spending

Plus this month's spend per caller against the caps each caller enforces,
and whether the free self-hosted search (SearXNG) is up. The one-pager
ledger is READ as a file — the tool is never imported (isolation rule).
Answers are cached for CACHE_S so a dashboard poll doesn't call the APIs.
"""
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
ONEPAGER_LEDGER = ROOT / "templates" / "one_pager" / ".websearch" / "ledger.json"
CACHE_S = 60
_cache = {"at": 0.0, "data": None}


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _ledgers():
    from ingestion.web_search import _usage_file
    return _json(_usage_file()), _json(ONEPAGER_LEDGER)


def _tavily(key):
    if not key:
        return {"configured": False}
    import httpx
    try:
        r = httpx.get("https://api.tavily.com/usage", headers={"Authorization": f"Bearer {key}"}, timeout=10)
        r.raise_for_status()
        acct = r.json().get("account") or {}
        used, limit = int(acct.get("plan_usage") or 0), int(acct.get("plan_limit") or 0)
        return {"configured": True, "ok": True, "used": used, "limit": limit, "left": max(0, limit - used),
                "plan": acct.get("current_plan"), "resets": "monthly"}
    except Exception as exc:
        return {"configured": True, "ok": False, "error": type(exc).__name__}


def _serper(key):
    if not key:
        return {"configured": False}
    import httpx
    try:
        r = httpx.get("https://google.serper.dev/account", headers={"X-API-KEY": key}, timeout=10)
        r.raise_for_status()
        return {"configured": True, "ok": True, "left": int(r.json().get("balance") or 0),
                "limit": 2500, "resets": "never (one-time credit)"}
    except Exception as exc:
        return {"configured": True, "ok": False, "error": type(exc).__name__}


def _searxng(url):
    import httpx
    try:
        return httpx.get(f"{url.rstrip('/')}/healthz", timeout=3).status_code == 200
    except Exception:
        return False


def status(force: bool = False) -> dict:
    if not force and _cache["data"] and time.time() - _cache["at"] < CACHE_S:
        return _cache["data"]
    from config import settings

    month = datetime.now().strftime("%Y-%m")
    pipe, one = _ledgers()
    exa_spent = sum(float(m.get("exa_usd", 0)) for m in list(pipe.values()) + list(one.values()))
    exa = {"configured": bool(settings.exa_api_key)}
    if exa["configured"]:
        exa.update(ok=True, estimated=True, credit_usd=settings.exa_credit_usd,
                   spent_usd=round(exa_spent, 3),
                   left_usd=round(max(0.0, settings.exa_credit_usd - exa_spent), 3),
                   cost_per_search_usd=0.007,
                   resets="unknown — check dashboard.exa.ai")
        exa["left_searches"] = int(exa["left_usd"] / 0.007)

    p_month, o_month = pipe.get(month, {}), one.get(month, {})
    # Tavily's balance lags: on 22 Dec 2026 it still said 109 used after some
    # 800 searches in one morning. HubDrive's own count is the floor.
    tavily = _tavily(settings.tavily_api_key)
    if tavily.get("ok"):
        ours = int(p_month.get("tavily", 0)) + int(o_month.get("credits", 0))
        tavily["left"] = max(0, min(tavily["left"], tavily.get("limit", 0) - ours))
    data = {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "providers": {
            "exa": exa,
            "tavily": tavily,
            "serper": _serper(settings.serper_api_key),
        },
        "this_month": {
            "pipeline": {"exa_usd": round(float(p_month.get("exa_usd", 0)), 3),
                         "exa_cap_usd": settings.exa_monthly_usd,
                         "serper": int(p_month.get("serper", 0)),
                         "serper_cap": settings.serper_monthly_cap},
            "one_pager": {"exa_usd": round(float(o_month.get("exa_usd", 0)), 3),
                          "tavily": int(o_month.get("credits", 0)),
                          "serper": int(o_month.get("serper", 0))},
        },
        "free_search_up": _searxng(settings.searxng_url),
        "order": ["Exa", "Tavily", "Serper"],          # paid ones, in the order they are tried
    }
    _cache.update(at=time.time(), data=data)
    return data
