"""
The one door to a cloud model (GPT-6 Luna, through the company group's own
GPT service). OFF until data protection has approved it — and even then only
for tasks that read public information. Owner, 26 Nov / 1 Dec 2026.

Everything about it is in this module, and nothing else may call a cloud
model (tests/test_cloud_llm.py fails if another file tries):

  TASKS          every model task HubDrive has, each marked public or
                 private. A private task reads something that must never
                 leave this Mac — a partner's pasted email (pitch decks were
                 private too until the owner moved one-pagers to the cloud,
                 9 Dec 2026) — and
                 can't be sent to the cloud whatever the settings say.
  routed(task)   True only when the master switch is on, the service is set
                 up, the task is listed in settings.cloud_llm_tasks AND the
                 task is public.
  chat_json(...) one call (chat_text: the same, free-text answer), through
                 four steps in this order:
                   1. a private task is refused;
                   2. partner guard — if the text names a partner or a
                      private term of any use case, nothing is sent;
                   3. people's names become [PERSON_n] (reasoning/
                      pseudonymize.py) and come back in the answer;
                   4. emails and phone numbers are cut out.
                 The answer must match the schema, and the call is recorded
                 (task, which record, who, when, how many characters, how
                 many names were masked, ok or not — never the text itself)
                 in cloud_llm_calls. Raises CloudUnavailable on any failure
                 or refusal; every caller then uses the local model, so a
                 cloud outage changes nothing.

Settings (config/__init__.py, the key in .env only):
  cloud_llm_enabled    master switch, default False
  cloud_llm_base_url   OpenAI-compatible endpoint from IT (…/v1 or Azure's)
  cloud_llm_api_key    from IT; never printed, never logged
  cloud_llm_model      "gpt-6-luna"
  cloud_llm_tasks      comma-separated task names to send, e.g. "judge_fit"
  cloud_llm_auth       "bearer" (Authorization header) or "api-key" (Azure)

What colleagues see follows status() by itself: the Overview's "Company GPT"
card, and the User guide's promise (guide.js), which says "no data goes to
ChatGPT" only while no job is routed and lists the jobs once any is. The
nightly digest reports the month once it is on. RUNBOOK.md §8.1 has the
switch-off steps.
"""
import json
import logging
import re
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)


class CloudUnavailable(Exception):
    """The cloud model is off, not set up, refused, or failed — use the local one.
    `status` is the HTTP status when the service answered with an error."""

    def __init__(self, reason: str = "", status: Optional[int] = None):
        super().__init__(reason)
        self.status = status


# task → (label, private?). Public: reads only public text (pages, newsletters,
# what HubDrive stored from public sources). Private: never leaves the Mac.
TASKS = {
    "extract_startups":    ("Pull startups out of public pages and newsletters", False),
    "judge_entity":        ("“Is it a startup?” second opinion", False),
    "classify_startup":    ("Industry and tech-cluster labels", False),
    "web_verify_record":   ("Check a startup against web results", False),
    "judge_fit":           ("Ask HubDrive: judge how a startup fits a need", False),
    "write_search_queries": ("Ask HubDrive: write web searches for a need", False),
    "founding_year":       ("Founding year: is this passage about the same company?", False),
    "adjudicate":          ("Review Inbox: duplicate and field decisions", False),
    "full_check":          ("Full check: is every stored startup really a startup?", False),
    "inbox_agent":         ("Review Inbox agent: research and settle a question", False),
    "recheck_record":      ("Recheck a stored startup against its source text", False),
    "label_entities":      ("Label names in a text: startup, person, event…", False),
    "site_strategy":       ("Decide how to crawl a source site", False),
    "research_review":     ("Review Inbox: look a question up on the web", False),
    "explain_review":      ("Review Inbox: explain a review in plain words", False),
    "regional_enrich":     ("Regional companies: fill in facts from the web", False),
    "ping":                ("Connection test with a made-up sentence", False),
    # free-text features that had no task before G1 (15 Dec 2026)
    "scout_summary":       ("Search: a short report on the results", False),
    "analyze_startup":     ("Startup: an AI analysis of one record", False),
    "compare_startups":    ("Startup: compare with similar ones", False),
    "sector_report":       ("Sector report", False),
    "press_summary":       ("Press monitor: summarise an article", False),
    "match_rationale":     ("Matchmaking: why a startup fits an investor", False),
    # G3 (15 Dec 2026): sent only STRIPPED (reasoning/strip_private.py) — the
    # door strips it itself, and refuses when nobody said who the partner is.
    "breakdown_use_case":  ("Ask HubDrive: read a pasted partner email (partner, companies, people removed)", False),
    # The one-pager tool calls through its own door (templates/one_pager/
    # cloud.py — it may import nothing from HubDrive); owner 9 Dec 2026: decks
    # included. Listed here so the switch and the dashboard show them.
    "onepager_draft":      ("One-pager text from a pitch deck or website", False),
    "onepager_images":     ("One-pager: pick the two pictures", False),
    "outreach":            ("Outreach emails", True),
}
PRIVATE = {t for t, (_, private) in TASKS.items() if private}
# Tasks whose text is stripped inside the door before anything else happens.
STRIP_TASKS = {"breakdown_use_case"}
# G0 (owner, 15 Dec 2026): volume work on the fast model, judgement on the
# smart one. Everything not listed here is smart.
FAST_TASKS = {"extract_startups", "label_entities", "classify_startup", "site_strategy", "ping"}


def tier(task: str) -> str:
    return "fast" if task in FAST_TASKS else "smart"


def model_for(task: str, level: Optional[str] = None) -> str:
    """The model this call uses: its tier's model — but the smart tier runs on
    the fast model once the month's budget is at the downgrade mark (or
    paused, for what a person started)."""
    from config import settings
    level = level or budget_level()
    if tier(task) == "fast" or level in ("downgrade", "pause"):
        return settings.cloud_llm_model_fast
    return settings.cloud_llm_model_smart


def prices() -> dict:
    """{model: (input, cached input, output)} in $ per 1M tokens."""
    from config import settings
    try:
        raw = json.loads(settings.cloud_llm_prices or "{}")
        return {m: tuple(float(x) for x in v) for m, v in raw.items() if len(v) == 3}
    except (ValueError, TypeError):
        return {}


def cost_usd(model: str, tokens_in: int, tokens_cached: int, tokens_out: int) -> float:
    """What one call cost. A model with no known price counts at the most
    expensive known price, so an unknown model can't spend unseen."""
    table = prices()
    p_in, p_cached, p_out = table.get(model) or max(table.values(), key=lambda v: v[2], default=(2.0, 0.1, 10.0))
    cached = max(0, min(tokens_cached, tokens_in))
    return ((tokens_in - cached) * p_in + cached * p_cached + tokens_out * p_out) / 1e6

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?:\+|\b00)\d[\d\s/().-]{6,}\d|\b0\d{2,5}[\s/-]?\d{3,}[\s-]?\d{2,}")


def configured() -> bool:
    from config import settings
    return bool(settings.cloud_llm_base_url and settings.cloud_llm_api_key)


def setup_report() -> dict:
    """What is set up, for scripts/cloud_llm_ping.py — yes/no only, never the
    key or the address."""
    from config import settings
    return {"enabled": bool(settings.cloud_llm_enabled), "address_set": bool(settings.cloud_llm_base_url),
            "key_set": bool(settings.cloud_llm_api_key), "auth": settings.cloud_llm_auth,
            "model": settings.cloud_llm_model}


def list_models() -> list:
    """The model names this key may use (GET …/models) — sends no text at
    all, so it is safe before anything is approved. For the connection test.
    Raises CloudUnavailable (with the HTTP status) on failure."""
    import httpx
    from config import settings

    if not configured():
        raise CloudUnavailable("not set up")
    base = settings.cloud_llm_base_url.rstrip("/")
    if base.endswith("/chat/completions") or "?" in base:
        raise CloudUnavailable("this address has no model list (Azure deployment)")
    headers = ({"api-key": settings.cloud_llm_api_key} if settings.cloud_llm_auth == "api-key"
               else {"Authorization": f"Bearer {settings.cloud_llm_api_key}"})
    try:
        r = httpx.get(f"{base}/models", headers=headers, timeout=20)
        r.raise_for_status()
        return sorted(m.get("id", "") for m in (r.json().get("data") or []) if m.get("id"))
    except Exception as exc:
        code = getattr(getattr(exc, "response", None), "status_code", None)
        raise CloudUnavailable(type(exc).__name__ + (f" {code}" if code else ""), status=code) from None


def cloud_only() -> bool:
    """llm_mode == cloud: every public job on the company GPT, never a local model."""
    from config import settings
    return (settings.llm_mode or "").strip().lower() == "cloud"


def listed_tasks() -> set:
    from config import settings
    if cloud_only():
        return {t for t in TASKS if t not in PRIVATE}
    return {t.strip() for t in (settings.cloud_llm_tasks or "").split(",") if t.strip()}


def routed(task: str) -> bool:
    """True when this call should go to the cloud: switched on, set up,
    listed, public — and not resting after a failure or over the budget."""
    from config import settings
    # In cloud mode there is no local model to rest on, so a rest after a
    # failure doesn't route anything away; the caller retries instead.
    return (bool(settings.cloud_llm_enabled) and configured() and task in TASKS
            and task not in PRIVATE and task in listed_tasks()
            and (cloud_only() or not cooling_down()) and not paused_for_this_call())


def routed_all(*tasks: str) -> bool:
    """True only when every one of these tasks goes to the cloud — a step that
    makes several model calls may skip the GPU lock only then."""
    return bool(tasks) and all(routed(t) for t in tasks)


# ── C3: cool-down, budget, side by side ──────────────────────────────────────
_lock = threading.Lock()
_cooldown_until = 0.0
_budget_cache = {"at": -1e9, "usd": 0.0, "month": "", "notified": set()}
_BUDGET_REFRESH_S = 30


def cooling_down() -> bool:
    return time.monotonic() < _cooldown_until


def _trip_cooldown(reason: str) -> None:
    """After a failed send the cloud rests (settings.cloud_llm_cooldown_s), so
    an outage turns into a few minutes of local work under the GPU lock —
    not hundreds of failing calls, each falling back without the lock."""
    global _cooldown_until
    from config import settings
    with _lock:
        _cooldown_until = time.monotonic() + max(0, settings.cloud_llm_cooldown_s)
    logger.warning(f"[CloudLLM] {reason}: the local model takes over for "
                   f"{settings.cloud_llm_cooldown_s // 60} min")


def _repo_file(*parts) -> str:
    import os
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), *parts)


def _usage() -> dict:
    """Dollars spent this month — the call log's cost_usd plus the one-pager
    tool's own log — read at most every 30 s; calls made in between are added
    in memory (_count)."""
    from datetime import datetime
    month = datetime.utcnow().strftime("%Y-%m")
    if time.monotonic() - _budget_cache["at"] < _BUDGET_REFRESH_S and _budget_cache["month"] == month:
        return _budget_cache
    from sqlalchemy import func
    from database.connection import SessionLocal
    from database.models import CloudLLMCall

    start = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    db = SessionLocal()
    try:
        usd = float(db.query(func.coalesce(func.sum(CloudLLMCall.cost_usd), 0.0))
                    .filter(CloudLLMCall.at >= start).scalar() or 0.0)
    finally:
        db.close()
    usd += _onepager_month(start)["usd"]
    with _lock:
        if _budget_cache["month"] != month:
            _budget_cache["notified"] = set()
        _budget_cache.update(at=time.monotonic(), usd=usd, month=month)
    _write_state()
    return _budget_cache


def budget_level() -> str:
    """ok · downgrade (≥ cloud_llm_downgrade_at of the month's budget) · pause
    (≥ 100%). A spend that can't be read counts as pause: don't spend blind."""
    from config import settings
    try:
        usd = _usage()["usd"]
    except Exception:
        return "pause"
    budget = max(0.0, float(settings.cloud_llm_monthly_usd or 0))
    if budget <= 0 or usd >= budget:
        level = "pause"
    elif usd >= budget * settings.cloud_llm_downgrade_at:
        level = "downgrade"
    else:
        level = "ok"
    if level != "ok":
        _notify_once(level, usd, budget)
    return level


def paused_for_this_call() -> bool:
    """At pause, background work stops until the 1st; what a person started
    (Ask, one-pagers, a click in the dashboard) still runs, on the fast model."""
    from processing import actor
    return budget_level() == "pause" and actor.who() is None


def over_budget() -> bool:
    """Kept for callers that ask the old question: is spending stopped here?"""
    return paused_for_this_call()


def _count(usd: float) -> None:
    with _lock:
        _budget_cache["usd"] += usd


def _write_state() -> None:
    """logs/cloud_budget.json — the level and spend for the isolated one-pager
    tool (templates/one_pager/cloud.py), which has no database access."""
    from config import settings
    try:
        usd = _budget_cache["usd"]
        budget = float(settings.cloud_llm_monthly_usd or 0)
        level = ("pause" if budget <= 0 or usd >= budget
                 else "downgrade" if usd >= budget * settings.cloud_llm_downgrade_at else "ok")
        state = {"month": _budget_cache["month"], "usd": round(usd, 4), "budget": budget, "level": level,
                 "fast": settings.cloud_llm_model_fast, "smart": settings.cloud_llm_model_smart}
        path = _repo_file("logs", "cloud_budget.json")
        import os
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump(state, f)
        os.replace(path + ".tmp", path)
    except Exception:
        pass


def _notify_once(level: str, usd: float, budget: float) -> None:
    """One email per level per month to the digest recipients (owner, 15 Dec
    2026). Remembered in logs/cloud_budget_alerts.json so a restart doesn't
    send it again."""
    month = _budget_cache.get("month") or ""
    key = f"{month}:{level}"
    if key in _budget_cache["notified"]:
        return
    path = _repo_file("logs", "cloud_budget_alerts.json")
    try:
        sent = set(json.load(open(path)))
    except Exception:
        sent = set()
    _budget_cache["notified"] |= sent
    if key in sent:
        return
    _budget_cache["notified"].add(key)
    try:
        with open(path, "w") as f:
            json.dump(sorted(_budget_cache["notified"]), f)
    except OSError:
        pass
    threading.Thread(target=_send_budget_mail, args=(level, usd, budget), daemon=True).start()


def _send_budget_mail(level: str, usd: float, budget: float) -> None:
    from config import settings
    to = [r.strip() for r in (settings.digest_recipients or "").split(",") if r.strip()]
    what = ("Judgement jobs now run on the fast model until the 1st." if level == "downgrade" else
            "Background jobs (crawling, rechecks, explanations) are paused until the 1st; what people "
            "start (Ask HubDrive, one-pagers) keeps working on the fast model.")
    logger.warning(f"[CloudLLM] budget {level}: ${usd:.2f} of ${budget:.0f} — {what}")
    if not to:
        return
    try:
        from email.mime.text import MIMEText
        from ingestion.gmail_auth import get_smtp_connection
        msg = MIMEText(f"The company GPT has used ${usd:.2f} of this month's ${budget:.0f}.\n\n{what}\n\n"
                       f"Dashboard → Overview → Company GPT shows the details.", "plain", "utf-8")
        msg["Subject"] = f"HubDrive: company GPT at {round(100 * usd / budget)}% of the monthly budget"
        msg["From"], msg["To"] = settings.gmail_address, ", ".join(to)
        conn = get_smtp_connection()
        try:
            conn.sendmail(settings.gmail_address, to, msg.as_string())
        finally:
            conn.quit()
    except Exception as exc:
        logger.warning(f"[CloudLLM] budget email failed: {type(exc).__name__}")


def map_ordered(tasks, fn, items) -> list:
    """fn over items, in order, as [(True, result) | (False, exception)].
    Side by side (settings.cloud_llm_concurrency threads) when every task in
    `tasks` goes to the cloud; one at a time otherwise, exactly as before —
    the local model has one GPU."""
    from concurrent.futures import ThreadPoolExecutor
    from config import settings

    def one(item):
        try:
            return True, fn(item)
        except Exception as exc:
            return False, exc

    items = list(items)
    width = max(1, int(settings.cloud_llm_concurrency or 1))
    if len(items) < 2 or width == 1 or not routed_all(*([tasks] if isinstance(tasks, str) else tasks)):
        return [one(i) for i in items]
    with ThreadPoolExecutor(max_workers=width, thread_name_prefix="cloud") as pool:
        return list(pool.map(one, items))


def redact(text: str) -> str:
    """Data minimisation: no email address or phone number goes out, even
    from a public page."""
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text or ""))


_CONTACT_PH = re.compile(r"\[?(EMAIL|PHONE)_(\d+)\]?")


def _contact_placeholders(text: str, cmap: dict) -> str:
    """Emails and phone numbers -> [EMAIL_n] / [PHONE_n], the same number for
    the same value; `cmap` collects them to be put back into the answer.
    Done FIRST, before people's names are swapped — the trial on 15 Dec 2026
    showed why: "cedric.leppla@acyla-digital.de" had its name part swapped,
    the address was then no longer recognised, and its domain went out. And
    with a bare "[email]" the model could only write that back as the
    startup's contact, which HubDrive then proposed as an update."""
    by_value = {v: k for k, v in cmap.items()}

    def put(kind):
        def sub(m):
            v = m.group(0)
            if v not in by_value:
                n = sum(1 for k in cmap if k.startswith(f"[{kind}_")) + 1
                by_value[v] = f"[{kind}_{n}]"
                cmap[by_value[v]] = v
            return by_value[v]
        return sub
    text = _EMAIL.sub(put("EMAIL"), text or "")
    return _PHONE.sub(put("PHONE"), text)


def _restore_contacts(obj, cmap: dict):
    if not cmap:
        return obj
    if isinstance(obj, str):
        return _CONTACT_PH.sub(lambda m: cmap.get(f"[{m.group(1)}_{m.group(2)}]", m.group(0)), obj)
    if isinstance(obj, list):
        return [_restore_contacts(x, cmap) for x in obj]
    if isinstance(obj, dict):
        return {k: _restore_contacts(v, cmap) for k, v in obj.items()}
    return obj


_CACHE_S = 600
_partner_cache: tuple = (0.0, None)


def partner_terms() -> list:
    """Every partner name and every private term (the partner, people, emails
    — use_case.breakdown["private_terms"]) of every use case, read once per
    10 minutes. Raises when the database can't be read: without the list we
    can't tell whether a text names a partner, so nothing may be sent."""
    global _partner_cache
    at, terms = _partner_cache
    if terms is not None and time.monotonic() - at < _CACHE_S:
        return terms
    from database.connection import SessionLocal
    from database.models import UseCase

    db = SessionLocal()
    try:
        found = set()
        for partner, breakdown in db.query(UseCase.partner, UseCase.breakdown).all():
            if partner:
                found.add(partner)
            for t in (breakdown or {}).get("private_terms") or []:
                if isinstance(t, str) and t.strip():
                    found.add(t)
    finally:
        db.close()
    from reasoning.strip_private import PLACEHOLDER
    # A stripping placeholder stored as a term (16 Dec: "PARTNER") names no
    # one, and as a guard word it refused every text with the word "partner".
    terms = sorted({" ".join(t.split()) for t in found if len(" ".join(t.split())) >= 3
                    and not PLACEHOLDER.fullmatch(t.strip())})
    _partner_cache = (time.monotonic(), terms)
    return terms


def names_a_partner(text: str, terms=None) -> bool:
    """True when the text contains a partner name or a private term, as whole
    words, ignoring case, accents and punctuation (the web-search guard's rule)."""
    from processing.query_guard import _has_words
    return any(_has_words(text, t) for t in (partner_terms() if terms is None else terms))


_last = threading.local()


def last_usage() -> dict:
    """Tokens of this thread's last cloud call ({"in", "out"}) — for the
    benchmark's cost figures."""
    return dict(getattr(_last, "usage", None) or {"in": 0, "out": 0})


def _record(task: str, ref: Optional[str], chars: int, ok: bool, ms: int, error: Optional[str],
            names_masked: int = 0, tokens_in: int = 0, tokens_out: int = 0, *,
            model: Optional[str] = None, tokens_cached: int = 0, usd: float = 0.0) -> None:
    from config import settings
    from database.connection import SessionLocal
    from database.models import CloudLLMCall
    from processing import actor

    db = SessionLocal()
    try:
        db.add(CloudLLMCall(task=task, ref=(ref or "")[:120] or None, by=actor.who_or_automatic(),
                            model=model or model_for(task), chars_sent=chars, ok=ok, ms=ms, error=error,
                            names_masked=names_masked, tokens_in=tokens_in, tokens_out=tokens_out,
                            tokens_cached=tokens_cached, cost_usd=usd))
        db.commit()
    except Exception as exc:
        logger.warning(f"[CloudLLM] could not record a call: {type(exc).__name__}")
    finally:
        db.close()


def _retry_after(exc) -> Optional[float]:
    """Seconds to wait when the service said 429 (too many requests), else None."""
    resp = getattr(exc, "response", None)
    if getattr(resp, "status_code", None) != 429:
        return None
    try:
        return min(10.0, max(0.0, float((resp.headers or {}).get("Retry-After", 2))))
    except (TypeError, ValueError):
        return 2.0


def _refused_param(resp) -> str:
    """' param=temperature code=unsupported_value' from an OpenAI-style error
    answer — the name of the refused setting and the error code only."""
    try:
        err = (resp.json() or {}).get("error") or {}
    except Exception:
        return ""
    out = ""
    for key in ("param", "code"):
        v = err.get(key)
        if isinstance(v, str) and re.fullmatch(r"[\w.\[\]-]{1,60}", v):
            out += f" {key}={v}"
    return out


def _post(url: str, headers: dict, body: dict, timeout: float) -> dict:
    import httpx
    r = httpx.post(url, headers=headers, json=body, timeout=timeout)
    r.raise_for_status()
    return r.json()


def prepare(system: str, user: str, known_names=(), keep=()) -> tuple:
    """Steps 2-4 without sending: (system, user, mapping). Raises
    CloudUnavailable("partner_term") when the text names a partner. Used by
    chat_json, and by tests and the leak check to see exactly what would go."""
    from reasoning import pseudonymize

    try:
        refused = names_a_partner(f"{system}\n{user}")
    except Exception:
        raise CloudUnavailable("partner_check_failed") from None
    if refused:
        raise CloudUnavailable("partner_term")
    # One mapping for the whole call; the user text is masked again last so a
    # name first found in the system text is masked there too.
    # Contact details first (see _contact_placeholders), then people's names.
    contacts: dict = {}
    user = _contact_placeholders(user, contacts)
    system = _contact_placeholders(system, contacts)
    mapping: dict = {}
    user, mapping = pseudonymize.mask(user, known_names, keep, mapping)
    system, mapping = pseudonymize.mask(system, known_names, keep, mapping)
    user, mapping = pseudonymize.mask(user, known_names, keep, mapping)
    mapping.update(contacts)         # restored after the answer (_restore_contacts)
    return redact(system), redact(user), mapping


_STRICT_KEYS = {"type", "properties", "required", "items", "enum", "additionalProperties", "description",
                "anyOf", "$defs", "$ref", "const"}


def strictify(schema: dict) -> dict:
    """The schema as OpenAI's strict structured outputs want it: every object
    closed (additionalProperties false) with every key required, and only
    keywords strict mode understands. The answer then always has the shape —
    no repair, no missing keys (G0, 15 Dec 2026)."""
    if not isinstance(schema, dict):
        return schema
    out = {k: v for k, v in schema.items() if k in _STRICT_KEYS}
    if out.get("type") == "object" or "properties" in out:
        props = {k: strictify(v) for k, v in (out.get("properties") or {}).items()}
        out.update(type="object", properties=props, required=list(props), additionalProperties=False)
    if "items" in out:
        out["items"] = strictify(out["items"])
    return out


def chat_json(task: str, system: str, user: str, schema: dict, max_tokens: int = 1500,
              ref: Optional[str] = None, *, benchmark: bool = False,
              known_names=(), keep=(), strip: Optional[dict] = None) -> dict:
    """One structured call. `benchmark` lets scripts/bench_cloud_vs_local.py
    compare a public task before it is listed — the master switch and the
    private-task rule still apply.

    `known_names`: people's names the caller knows are in the text (e.g. the
    record's founders), masked even if no other rule finds them. `keep`: the
    startup's own name, never masked."""
    fmt = {"type": "json_schema", "json_schema": {"name": task, "schema": strictify(schema), "strict": True}}
    return _call(task, system, user, fmt, max_tokens, ref, benchmark, known_names, keep, strip)


def chat_text(task: str, system: str, user: str, max_tokens: int = 1500,
              ref: Optional[str] = None, *, benchmark: bool = False,
              known_names=(), keep=()) -> str:
    """Like chat_json, for a free-text answer (the review explainer). Same
    four steps; the names come back in the text."""
    return _call(task, system, user, None, max_tokens, ref, benchmark, known_names, keep)


def _gate(task: str, ref: Optional[str], benchmark: bool = False) -> str:
    """Everything that must hold before anything is sent; returns the model
    to use. Raises CloudUnavailable otherwise."""
    from config import settings

    if task not in TASKS:
        raise CloudUnavailable(f"unknown task {task!r}")
    if task in PRIVATE:
        raise CloudUnavailable(f"{task} is private and never leaves this Mac")
    if not (settings.cloud_llm_enabled and configured()):
        raise CloudUnavailable("the cloud model is switched off")
    if not benchmark and task not in listed_tasks():
        raise CloudUnavailable(f"{task} is not switched on for the cloud model")
    level = budget_level()
    if level == "pause" and paused_for_this_call():
        _record(task, ref, 0, False, 0, "budget_paused")
        raise CloudUnavailable("budget_paused")
    if cooling_down() and not cloud_only():
        raise CloudUnavailable("cooling_down")
    return model_for(task, level)


def _endpoint(path: str) -> tuple:
    """(url, headers) for "chat/completions" or "responses" on the configured service."""
    from config import settings
    base = settings.cloud_llm_base_url.rstrip("/")
    if path == "chat/completions" and (base.endswith("/chat/completions") or "?" in base):
        url = base
    else:
        root = base[: -len("/chat/completions")] if base.endswith("/chat/completions") else base
        url = f"{root}/{path}"
    headers = ({"api-key": settings.cloud_llm_api_key} if settings.cloud_llm_auth == "api-key"
               else {"Authorization": f"Bearer {settings.cloud_llm_api_key}"})
    return url, headers


def _call(task, system, user, response_format, max_tokens, ref, benchmark, known_names, keep, strip=None):
    from reasoning import pseudonymize
    from config import settings

    model = _gate(task, ref, benchmark)

    strip_map = {}
    if task in STRIP_TASKS:
        # The partner's email: stripped here, whatever the caller did. Without
        # a partner name AND without someone confirming there is none, nothing goes.
        from reasoning import strip_private
        strip = strip or {}
        if not (strip.get("partner") or strip.get("no_partner")):
            _record(task, ref, 0, False, 0, "partner_unknown")
            raise CloudUnavailable("partner_unknown")
        user, strip_map, _removed = strip_private.strip(user or "", partner=strip.get("partner"))
    try:
        system, user, mapping = prepare(system or "", user or "", known_names, keep)
    except CloudUnavailable as exc:
        # Refused before anything was sent; recorded so the owner sees it.
        _record(task, ref, 0, False, 0, str(exc))
        logger.info(f"[CloudLLM] {task} kept local ({exc})")
        raise
    if mapping or strip_map:
        # G2: tell the model what the placeholders are, so it keeps them
        system += ("\n\nSome details of this text were replaced by placeholders such as [PERSON_1], [PARTNER] "
                   "or [COMPANY_1]. Where you use such a detail, write its placeholder exactly as given; never "
                   "guess what it stands for and never invent a new one.")
    url, headers = _endpoint("chat/completions")
    body = {"model": model,
            "max_completion_tokens": max(max_tokens, settings.cloud_llm_min_output_tokens),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if settings.cloud_llm_temperature is not None:
        body["temperature"] = settings.cloud_llm_temperature
    if settings.cloud_llm_reasoning_effort:
        body["reasoning_effort"] = settings.cloud_llm_reasoning_effort
    if response_format is not None:
        body["response_format"] = response_format
    started, chars = time.monotonic(), len(system) + len(user)
    try:
        try:
            data = _post(url, headers, body, settings.cloud_llm_timeout)
        except Exception as exc:
            wait = _retry_after(exc)
            if wait is None:
                raise
            # Rate limited: wait once as the service asks (at most 10 s), then
            # either it works or the local model takes over. Never a retry storm.
            time.sleep(wait)
            data = _post(url, headers, body, settings.cloud_llm_timeout)
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ValueError("answer_cut_off")         # hit the output limit mid-answer
        content = choice["message"]["content"]
        out = json.loads(content) if response_format is not None else str(content or "").strip()
        if response_format is None and not out:
            raise ValueError("empty answer")
    except Exception as exc:
        # The type, HTTP status and which setting was refused — never the
        # error's message, which can echo the request.
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", None)
        what = type(exc).__name__ + (f" {code}" if code else "") + _refused_param(resp)
        if isinstance(exc, ValueError) and str(exc) in ("answer_cut_off", "empty answer"):
            what = str(exc).replace(" ", "_")     # our own fixed words, never request text
        _record(task, ref, chars, False, int((time.monotonic() - started) * 1000), what[:80], len(mapping),
                model=model)
        _trip_cooldown(f"{task} failed ({what})")
        raise CloudUnavailable(what, status=code) from None
    usage = data.get("usage") or {}
    t_in, t_out = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    t_cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    usd = cost_usd(model, t_in, t_cached, t_out)
    _count(usd)
    _last.usage = {"in": t_in, "out": t_out, "cached": t_cached, "usd": usd, "model": model}
    _record(task, ref, chars, True, int((time.monotonic() - started) * 1000), None, sum(1 for k in mapping if k.startswith("[PERSON_")), t_in, t_out,
            model=model, tokens_cached=t_cached, usd=usd)
    out = pseudonymize.unmask(out, mapping)
    out = _restore_contacts(out, {k: v for k, v in mapping.items() if _CONTACT_PH.fullmatch(k)})
    if strip_map:
        from reasoning import strip_private
        out = strip_private.restore(out, strip_map)
    return out


_PLACEHOLDER_NOTE = ("\n\nSome details of this text were replaced by placeholders such as [PERSON_1] or "
                     "[EMAIL_1]. Where you use such a detail — in your answer or in a tool's arguments — write "
                     "its placeholder exactly as given; never guess what it stands for and never invent one.")


def chat_tools(task: str, system: str, user: str, tools: list, run_tool, *, final: str = "decide",
               max_turns: int = 8, max_tokens: int = 3000, ref: Optional[str] = None,
               known_names=(), keep=()) -> dict:
    """
    A tool-using conversation (the Review Inbox agent, plans/AGENTIC_INBOX_PLAN.md
    A1), on the Responses API — the company key refuses function tools with
    reasoning on chat/completions (tested 15 Dec 2026).

    `tools`: [{"name", "description", "parameters"}] — one of them is `final`.
    `run_tool(name, args) -> str` runs every other tool locally. The same four
    steps as chat_json apply to EVERYTHING that goes out: the first message
    and every tool result (partner guard -> contact placeholders -> people's
    names -> redaction), with ONE mapping for the whole conversation, so the
    model's tool arguments and its final answer get the real values back.
    Nothing is stored at the service (store: false); its reasoning comes back
    encrypted and is passed along each turn.

    Returns {"decision": final's args or None, "turns", "steps": [{tool, args}],
    "model", "usd"}. Raises CloudUnavailable when nothing could be sent or a
    call failed; a partner term in a tool result stops the conversation.
    """
    from reasoning import pseudonymize
    from config import settings

    model = _gate(task, ref)
    try:
        system, user, mapping = prepare(system or "", user or "", known_names, keep)
    except CloudUnavailable as exc:
        _record(task, ref, 0, False, 0, str(exc))
        raise
    contacts = {k: v for k, v in mapping.items() if _CONTACT_PH.fullmatch(k)}
    names = {k: v for k, v in mapping.items() if k not in contacts}
    system += _PLACEHOLDER_NOTE

    def real(obj):
        return _restore_contacts(pseudonymize.unmask(obj, names), contacts)

    def outgoing(text: str) -> str:
        if names_a_partner(text):
            _record(task, ref, 0, False, 0, "partner_term")
            raise CloudUnavailable("partner_term")
        text = _contact_placeholders(text, contacts)
        text, _ = pseudonymize.mask(text, known_names, keep, names)
        return redact(text)

    defs = [{"type": "function", "name": t["name"], "description": t.get("description", ""),
             "parameters": strictify(t["parameters"]), "strict": True} for t in tools]
    items = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    url, headers = _endpoint("responses")
    steps, usd_total, nudged = [], 0.0, False
    for turn in range(1, max_turns + 1):
        body = {"model": model, "input": items, "tools": defs, "store": False,
                "include": ["reasoning.encrypted_content"],
                "max_output_tokens": max(max_tokens, settings.cloud_llm_min_output_tokens)}
        if settings.cloud_llm_reasoning_effort:
            body["reasoning"] = {"effort": settings.cloud_llm_reasoning_effort}
        if turn == max_turns:
            body["tool_choice"] = {"type": "function", "name": final}     # the last turn must answer
        chars = sum(len(json.dumps(i, ensure_ascii=False)) for i in items)
        started = time.monotonic()
        try:
            try:
                data = _post(url, headers, body, settings.cloud_llm_timeout)
            except Exception as exc:
                wait = _retry_after(exc)
                if wait is None:
                    raise
                time.sleep(wait)
                data = _post(url, headers, body, settings.cloud_llm_timeout)
            if data.get("status") == "incomplete":
                raise ValueError("answer_cut_off")
        except Exception as exc:
            resp = getattr(exc, "response", None)
            code = getattr(resp, "status_code", None)
            what = type(exc).__name__ + (f" {code}" if code else "") + _refused_param(resp)
            if isinstance(exc, ValueError) and str(exc) in ("answer_cut_off", "empty answer"):
                what = str(exc).replace(" ", "_")     # our own fixed words, never request text
            _record(task, ref, chars, False, int((time.monotonic() - started) * 1000), what[:80], len(names),
                    model=model)
            _trip_cooldown(f"{task} failed ({what})")
            raise CloudUnavailable(what, status=code) from None
        usage = data.get("usage") or {}
        t_in, t_out = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
        t_cached = int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
        usd = cost_usd(model, t_in, t_cached, t_out)
        usd_total += usd
        _count(usd)
        _last.usage = {"in": t_in, "out": t_out, "cached": t_cached, "usd": usd, "model": model}
        _record(task, ref, chars, True, int((time.monotonic() - started) * 1000), None, len(names), t_in, t_out,
                model=model, tokens_cached=t_cached, usd=usd)

        output = data.get("output") or []
        items.extend(o for o in output if o.get("type") in ("reasoning", "function_call", "message"))
        calls = [o for o in output if o.get("type") == "function_call"]
        for c in calls:
            if c.get("name") == final:
                try:
                    args = json.loads(c.get("arguments") or "{}")
                except ValueError:
                    args = None
                return {"decision": real(args), "turns": turn, "steps": steps, "model": model, "usd": usd_total}
        if not calls:
            if nudged:
                break
            nudged = True
            items.append({"role": "user", "content": f"Answer by calling the {final} tool now."})
            continue
        for c in calls:
            try:
                args = real(json.loads(c.get("arguments") or "{}"))
            except ValueError:
                args = {}
            steps.append({"tool": c.get("name"), "args": args})
            try:
                result = str(run_tool(c.get("name"), args))
            except Exception as exc:
                result = f"tool error: {type(exc).__name__}"
            items.append({"type": "function_call_output", "call_id": c.get("call_id"),
                          "output": outgoing(result)})
    return {"decision": None, "turns": max_turns, "steps": steps, "model": model, "usd": usd_total}


def _onepager_month(month) -> dict:
    """The one-pager tool's calls this month, from its own log
    (logs/onepager_cloud_calls.jsonl — it has no database access)."""
    import os
    from datetime import datetime
    path = _repo_file("logs", "onepager_cloud_calls.jsonl")
    out = {"by_task": {}, "chars": 0, "today": 0, "usd": 0.0}
    day = datetime.utcnow().strftime("%Y-%m-%d")
    try:
        with open(path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                at = str(r.get("at") or "")
                if at[:10] < month.strftime("%Y-%m-%d"):
                    continue
                t = out["by_task"].setdefault(r.get("task") or "?", {"calls": 0, "failed": 0})
                t["calls"] += 1
                t["failed"] += 0 if r.get("ok") else 1
                out["chars"] += int(r.get("chars") or 0)
                out["usd"] += float(r.get("usd") or 0) or cost_usd(r.get("model") or "", int(r.get("tokens_in") or 0),
                                                                    int(r.get("tokens_cached") or 0),
                                                                    int(r.get("tokens_out") or 0))
                out["today"] += 1 if at[:10] == day else 0
    except OSError:
        pass
    return out


def status(db) -> dict:
    """For the dashboard, the User guide and the digest: what is on, what was
    sent this month, what was kept back, and the caps — never what was sent."""
    from datetime import datetime
    from sqlalchemy import func
    from config import settings
    from database.models import CloudLLMCall

    now = datetime.utcnow()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    in_month = CloudLLMCall.at >= month
    sent = CloudLLMCall.chars_sent > 0
    by_task = {t: {"calls": 0, "failed": 0} for t in TASKS}
    for task, ok, n in (db.query(CloudLLMCall.task, CloudLLMCall.ok, func.count())
                        .filter(in_month, sent).group_by(CloudLLMCall.task, CloudLLMCall.ok).all()):
        if task in by_task:
            by_task[task]["calls"] += n
            if not ok:
                by_task[task]["failed"] += n
    refused = dict(db.query(CloudLLMCall.error, func.count())
                   .filter(in_month, CloudLLMCall.chars_sent == 0, CloudLLMCall.error.isnot(None))
                   .group_by(CloudLLMCall.error).all())
    chars, masked = db.query(func.coalesce(func.sum(CloudLLMCall.chars_sent), 0),
                             func.coalesce(func.sum(CloudLLMCall.names_masked), 0)).filter(in_month).one()
    calls_today = db.query(func.count(CloudLLMCall.id)).filter(CloudLLMCall.at >= day, sent).scalar() or 0
    last_err = (db.query(CloudLLMCall).filter(in_month, sent, CloudLLMCall.ok.is_(False))
                .order_by(CloudLLMCall.at.desc()).first())
    op = _onepager_month(month)
    for task, v in op["by_task"].items():
        if task in by_task:
            by_task[task]["calls"] += v["calls"]
            by_task[task]["failed"] += v["failed"]
    chars += op["chars"]
    calls_today += op["today"]
    calls = sum(v["calls"] for v in by_task.values())
    failed = sum(v["failed"] for v in by_task.values())
    listed = listed_tasks()
    level = budget_level()
    try:
        spent = float(_usage()["usd"])
    except Exception:
        spent = None
    return {
        "enabled": bool(settings.cloud_llm_enabled), "configured": configured(), "model": settings.cloud_llm_model,
        "live": any(routed(t) for t in TASKS),
        "cooling_down": cooling_down(),
        "level": level, "over_budget": bool(settings.cloud_llm_enabled and level == "pause"),
        "spend": {"usd": None if spent is None else round(spent, 4), "budget_usd": settings.cloud_llm_monthly_usd,
                  "downgrade_at_usd": round(settings.cloud_llm_monthly_usd * settings.cloud_llm_downgrade_at, 2)},
        "models": {"fast": settings.cloud_llm_model_fast, "smart": settings.cloud_llm_model_smart,
                   "smart_now": model_for("judge_fit", level)},
        "month": {
            "calls": calls, "failed": failed, "chars_sent": int(chars), "names_masked": int(masked),
            # sent nothing: the text named a partner (or the list couldn't be read)
            "refused_partner": refused.get("partner_term", 0) + refused.get("partner_check_failed", 0),
            "stopped_budget": refused.get("budget", 0),
        },
        "today": {"calls": int(calls_today)},
        "caps": {"monthly_usd": settings.cloud_llm_monthly_usd, "concurrency": settings.cloud_llm_concurrency},
        "last_error": ({"task": last_err.task, "error": last_err.error,
                        "at": last_err.at.isoformat() + "Z"} if last_err else None),
        "never_sent": ["the pasted partner email and what is read from it",
                       "the partner's name",
                       "people's names (replaced before sending)", "email addresses and phone numbers"],
        "tasks": [{"task": t, "label": label, "private": private, "listed": t in listed, "routed": routed(t),
                   "tier": tier(t),
                   "calls_this_month": by_task[t]["calls"], "failed_this_month": by_task[t]["failed"]}
                  for t, (label, private) in TASKS.items()],
    }
