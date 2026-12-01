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
  chat_json(...) one call: emails and phone numbers are cut out of the text
                 first, the answer must match the schema, and the call is
                 recorded (task, which record, who, when, how many characters,
                 ok or not — never the text itself) in cloud_llm_calls.
                 Raises CloudUnavailable on any failure; every caller then
                 uses the local model, so a cloud outage changes nothing.

Settings (config/__init__.py, the key in .env only):
  cloud_llm_enabled    master switch, default False
  cloud_llm_base_url   OpenAI-compatible endpoint from IT (…/v1 or Azure's)
  cloud_llm_api_key    from IT; never printed, never logged
  cloud_llm_model      "gpt-6-luna"
  cloud_llm_tasks      comma-separated task names to send, e.g. "judge_fit"
  cloud_llm_auth       "bearer" (Authorization header) or "api-key" (Azure)

When it is switched on for any task, update the User guide
(ui/static/js/views/guide.js), which still promises colleagues that no data
goes to a cloud AI.
"""
import json
import logging
import re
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
    from config import settings
    return (bool(settings.cloud_llm_enabled) and configured() and task in TASKS
            and task not in PRIVATE and task in listed_tasks())


def redact(text: str) -> str:
    """Data minimisation: no email address or phone number goes out, even
    from a public page."""
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text or ""))


def _record(task: str, ref: Optional[str], chars: int, ok: bool, ms: int, error: Optional[str]) -> None:
    from config import settings
    from database.connection import SessionLocal
    from database.models import CloudLLMCall
    from processing import actor

    db = SessionLocal()
    try:
        db.add(CloudLLMCall(task=task, ref=(ref or "")[:120] or None, by=actor.who_or_automatic(),
                            model=settings.cloud_llm_model, chars_sent=chars, ok=ok, ms=ms, error=error))
        db.commit()
    except Exception as exc:
        logger.warning(f"[CloudLLM] could not record a call: {type(exc).__name__}")
    finally:
        db.close()


def _post(url: str, headers: dict, body: dict, timeout: float) -> dict:
    import httpx
    r = httpx.post(url, headers=headers, json=body, timeout=timeout)
    r.raise_for_status()
    return r.json()


def chat_json(task: str, system: str, user: str, schema: dict, max_tokens: int = 1500,
              ref: Optional[str] = None, *, benchmark: bool = False) -> dict:
    """One structured call. `benchmark` lets scripts/bench_cloud_vs_local.py
    compare a public task before it is listed — the master switch and the
    private-task rule still apply."""
    from config import settings

    if task not in TASKS:
        raise CloudUnavailable(f"unknown task {task!r}")
    if task in PRIVATE:
        raise CloudUnavailable(f"{task} is private and never leaves this Mac")
    if not (settings.cloud_llm_enabled and configured()):
        raise CloudUnavailable("the cloud model is switched off")
    if not benchmark and task not in listed_tasks():
        raise CloudUnavailable(f"{task} is not switched on for the cloud model")

    system, user = redact(system), redact(user)
    base = settings.cloud_llm_base_url.rstrip("/")
    url = base if base.endswith("/chat/completions") or "?" in base else f"{base}/chat/completions"
    headers = ({"api-key": settings.cloud_llm_api_key} if settings.cloud_llm_auth == "api-key"
               else {"Authorization": f"Bearer {settings.cloud_llm_api_key}"})
    body = {"model": settings.cloud_llm_model, "temperature": 0, "max_completion_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": task, "schema": schema, "strict": False}}}
    started, chars = time.monotonic(), len(system) + len(user)
    try:
        data = _post(url, headers, body, settings.cloud_llm_timeout)
        out = json.loads(data["choices"][0]["message"]["content"])
    except Exception as exc:
        # The type only: an error message can echo the request.
        _record(task, ref, chars, False, int((time.monotonic() - started) * 1000), type(exc).__name__)
        logger.warning(f"[CloudLLM] {task} failed ({type(exc).__name__}); the local model takes over")
        raise CloudUnavailable(type(exc).__name__) from None
    _record(task, ref, chars, True, int((time.monotonic() - started) * 1000), None)
    return out


def status(db) -> dict:
    """For the dashboard and the owner: what is on, and what was sent."""
    from datetime import datetime
    from sqlalchemy import func
    from config import settings
    from database.models import CloudLLMCall

    month = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    calls = dict(db.query(CloudLLMCall.task, func.count()).filter(CloudLLMCall.at >= month)
                 .group_by(CloudLLMCall.task).all())
    failed = dict(db.query(CloudLLMCall.task, func.count()).filter(CloudLLMCall.at >= month,
                                                                   CloudLLMCall.ok.is_(False))
                  .group_by(CloudLLMCall.task).all())
    listed = listed_tasks()
    return {
        "enabled": bool(settings.cloud_llm_enabled), "configured": configured(), "model": settings.cloud_llm_model,
        "tasks": [{"task": t, "label": label, "private": private, "listed": t in listed, "routed": routed(t),
                   "calls_this_month": calls.get(t, 0), "failed_this_month": failed.get(t, 0)}
                  for t, (label, private) in TASKS.items()],
    }
