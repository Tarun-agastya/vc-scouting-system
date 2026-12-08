"""
The one door to a cloud model (GPT-6 Luna, through the company group's own
GPT service). OFF until data protection has approved it — and even then only
for tasks that read public information. Owner, 26 Nov / 1 Dec 2026.

Everything about it is in this module, and nothing else may call a cloud
model (tests/test_cloud_llm.py fails if another file tries):

  TASKS          every model task HubDrive has, each marked public or
                 private. A private task reads something that must never
                 leave this Mac — a partner's pasted email, a pitch deck — and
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
    """The cloud model is off, not set up, refused, or failed — use the local one."""


# task → (label, private?). Public: reads only public text (pages, newsletters,
# what HubDrive stored from public sources). Private: never leaves the Mac.
TASKS = {
    "extract_startups":    ("Pull startups out of public pages and newsletters", False),
    "judge_entity":        ("“Is it a startup?” second opinion", False),
    "classify_startup":    ("Industry and tech-cluster labels", False),
    "web_verify_record":   ("Check a startup against web results", False),
    "judge_fit":           ("Ask HubDrive: judge how a startup fits a need", False),
    "write_search_queries": ("Ask HubDrive: write web searches for a need", False),
    "adjudicate":          ("Review Inbox: duplicate and field decisions", False),
    "recheck_record":      ("Recheck a stored startup against its source text", False),
    "label_entities":      ("Label names in a text: startup, person, event…", False),
    "site_strategy":       ("Decide how to crawl a source site", False),
    "research_review":     ("Review Inbox: look a question up on the web", False),
    "explain_review":      ("Review Inbox: explain a review in plain words", False),
    "regional_enrich":     ("Regional companies: fill in facts from the web", False),
    "ping":                ("Connection test with a made-up sentence", False),
    "breakdown_use_case":  ("Ask HubDrive: read a pasted partner email", True),
    "onepager_draft":      ("One-pager text from a pitch deck", True),
    "outreach":            ("Outreach emails", True),
}
PRIVATE = {t for t, (_, private) in TASKS.items() if private}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?:\+|\b00)\d[\d\s/().-]{6,}\d|\b0\d{2,5}[\s/-]?\d{3,}[\s-]?\d{2,}")


def configured() -> bool:
    from config import settings
    return bool(settings.cloud_llm_base_url and settings.cloud_llm_api_key)


def listed_tasks() -> set:
    from config import settings
    return {t.strip() for t in (settings.cloud_llm_tasks or "").split(",") if t.strip()}


def routed(task: str) -> bool:
    """True when this call should go to the cloud: switched on, set up,
    listed, public — and not resting after a failure or over the budget."""
    from config import settings
    return (bool(settings.cloud_llm_enabled) and configured() and task in TASKS
            and task not in PRIVATE and task in listed_tasks()
            and not cooling_down() and not over_budget())


def routed_all(*tasks: str) -> bool:
    """True only when every one of these tasks goes to the cloud — a step that
    makes several model calls may skip the GPU lock only then."""
    return bool(tasks) and all(routed(t) for t in tasks)


# ── C3: cool-down, budget, side by side ──────────────────────────────────────
_lock = threading.Lock()
_cooldown_until = 0.0
_budget_cache = {"at": -1e9, "calls_today": 0, "chars_month": 0}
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


def _usage() -> dict:
    """Calls sent today and characters sent this month, from cloud_llm_calls,
    read at most every 30 s; calls made in between are added in memory."""
    if time.monotonic() - _budget_cache["at"] < _BUDGET_REFRESH_S:
        return _budget_cache
    from datetime import datetime
    from sqlalchemy import func
    from database.connection import SessionLocal
    from database.models import CloudLLMCall

    now = datetime.utcnow()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    db = SessionLocal()
    try:
        sent = CloudLLMCall.chars_sent > 0          # refusals send nothing and don't count
        calls = db.query(func.count(CloudLLMCall.id)).filter(CloudLLMCall.at >= day, sent).scalar() or 0
        chars = db.query(func.coalesce(func.sum(CloudLLMCall.chars_sent), 0)).filter(
            CloudLLMCall.at >= month).scalar() or 0
    finally:
        db.close()
    with _lock:
        _budget_cache.update(at=time.monotonic(), calls_today=int(calls), chars_month=int(chars))
    return _budget_cache


def over_budget() -> bool:
    from config import settings
    try:
        u = _usage()
    except Exception:
        return True          # can't tell what was spent: don't spend more
    return (u["calls_today"] >= settings.cloud_llm_daily_calls
            or u["chars_month"] >= settings.cloud_llm_monthly_chars)


def _count(chars: int) -> None:
    with _lock:
        _budget_cache["calls_today"] += 1
        _budget_cache["chars_month"] += chars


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
    terms = sorted({" ".join(t.split()) for t in found if len(" ".join(t.split())) >= 3})
    _partner_cache = (time.monotonic(), terms)
    return terms


def names_a_partner(text: str, terms=None) -> bool:
    """True when the text contains a partner name or a private term, as whole
    words, ignoring case, accents and punctuation (the web-search guard's rule)."""
    from processing.query_guard import _has_words
    return any(_has_words(text, t) for t in (partner_terms() if terms is None else terms))


def _record(task: str, ref: Optional[str], chars: int, ok: bool, ms: int, error: Optional[str],
            names_masked: int = 0) -> None:
    from config import settings
    from database.connection import SessionLocal
    from database.models import CloudLLMCall
    from processing import actor

    db = SessionLocal()
    try:
        db.add(CloudLLMCall(task=task, ref=(ref or "")[:120] or None, by=actor.who_or_automatic(),
                            model=settings.cloud_llm_model, chars_sent=chars, ok=ok, ms=ms, error=error,
                            names_masked=names_masked))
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
    mapping: dict = {}
    user, mapping = pseudonymize.mask(user, known_names, keep, mapping)
    system, mapping = pseudonymize.mask(system, known_names, keep, mapping)
    user, mapping = pseudonymize.mask(user, known_names, keep, mapping)
    return redact(system), redact(user), mapping


def chat_json(task: str, system: str, user: str, schema: dict, max_tokens: int = 1500,
              ref: Optional[str] = None, *, benchmark: bool = False,
              known_names=(), keep=()) -> dict:
    """One structured call. `benchmark` lets scripts/bench_cloud_vs_local.py
    compare a public task before it is listed — the master switch and the
    private-task rule still apply.

    `known_names`: people's names the caller knows are in the text (e.g. the
    record's founders), masked even if no other rule finds them. `keep`: the
    startup's own name, never masked."""
    fmt = {"type": "json_schema", "json_schema": {"name": task, "schema": schema, "strict": False}}
    return _call(task, system, user, fmt, max_tokens, ref, benchmark, known_names, keep)


def chat_text(task: str, system: str, user: str, max_tokens: int = 1500,
              ref: Optional[str] = None, *, benchmark: bool = False,
              known_names=(), keep=()) -> str:
    """Like chat_json, for a free-text answer (the review explainer). Same
    four steps; the names come back in the text."""
    return _call(task, system, user, None, max_tokens, ref, benchmark, known_names, keep)


def _call(task, system, user, response_format, max_tokens, ref, benchmark, known_names, keep):
    from reasoning import pseudonymize
    from config import settings

    if task not in TASKS:
        raise CloudUnavailable(f"unknown task {task!r}")
    if task in PRIVATE:
        raise CloudUnavailable(f"{task} is private and never leaves this Mac")
    if not (settings.cloud_llm_enabled and configured()):
        raise CloudUnavailable("the cloud model is switched off")
    if not benchmark and task not in listed_tasks():
        raise CloudUnavailable(f"{task} is not switched on for the cloud model")
    if over_budget():
        _record(task, ref, 0, False, 0, "budget")
        raise CloudUnavailable("budget")
    if cooling_down():
        raise CloudUnavailable("cooling_down")

    try:
        system, user, mapping = prepare(system or "", user or "", known_names, keep)
    except CloudUnavailable as exc:
        # Refused before anything was sent; recorded so the owner sees it.
        _record(task, ref, 0, False, 0, str(exc))
        logger.info(f"[CloudLLM] {task} kept local ({exc})")
        raise
    base = settings.cloud_llm_base_url.rstrip("/")
    url = base if base.endswith("/chat/completions") or "?" in base else f"{base}/chat/completions"
    headers = ({"api-key": settings.cloud_llm_api_key} if settings.cloud_llm_auth == "api-key"
               else {"Authorization": f"Bearer {settings.cloud_llm_api_key}"})
    body = {"model": settings.cloud_llm_model, "temperature": 0, "max_completion_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if response_format is not None:
        body["response_format"] = response_format
    started, chars = time.monotonic(), len(system) + len(user)
    _count(chars)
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
        content = data["choices"][0]["message"]["content"]
        out = json.loads(content) if response_format is not None else str(content or "").strip()
        if response_format is None and not out:
            raise ValueError("empty answer")
    except Exception as exc:
        # The type only: an error message can echo the request.
        _record(task, ref, chars, False, int((time.monotonic() - started) * 1000), type(exc).__name__,
                len(mapping))
        _trip_cooldown(f"{task} failed ({type(exc).__name__})")
        raise CloudUnavailable(type(exc).__name__) from None
    _record(task, ref, chars, True, int((time.monotonic() - started) * 1000), None, len(mapping))
    return pseudonymize.unmask(out, mapping)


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
    calls = sum(v["calls"] for v in by_task.values())
    failed = sum(v["failed"] for v in by_task.values())
    listed = listed_tasks()
    try:
        budget_hit = over_budget()
    except Exception:
        budget_hit = True
    return {
        "enabled": bool(settings.cloud_llm_enabled), "configured": configured(), "model": settings.cloud_llm_model,
        "live": any(routed(t) for t in TASKS),
        "cooling_down": cooling_down(), "over_budget": bool(settings.cloud_llm_enabled and budget_hit),
        "month": {
            "calls": calls, "failed": failed, "chars_sent": int(chars), "names_masked": int(masked),
            # sent nothing: the text named a partner (or the list couldn't be read)
            "refused_partner": refused.get("partner_term", 0) + refused.get("partner_check_failed", 0),
            "stopped_budget": refused.get("budget", 0),
        },
        "today": {"calls": int(calls_today)},
        "caps": {"daily_calls": settings.cloud_llm_daily_calls,
                 "monthly_chars": settings.cloud_llm_monthly_chars,
                 "concurrency": settings.cloud_llm_concurrency},
        "last_error": ({"task": last_err.task, "error": last_err.error,
                        "at": last_err.at.isoformat() + "Z"} if last_err else None),
        "never_sent": ["the pasted partner email and what is read from it",
                       "the partner's name", "pitch decks",
                       "people's names (replaced before sending)", "email addresses and phone numbers"],
        "tasks": [{"task": t, "label": label, "private": private, "listed": t in listed, "routed": routed(t),
                   "calls_this_month": by_task[t]["calls"], "failed_this_month": by_task[t]["failed"]}
                  for t, (label, private) in TASKS.items()],
    }
