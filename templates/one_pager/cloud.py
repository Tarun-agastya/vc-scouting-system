"""
The one-pager tool's door to the company GPT (GPT-6 Luna) — Dec 2026.

The owner moved one-pager writing to ChatGPT (9 Dec 2026: "better and faster",
decks included) and lets it pick the two pictures. The tool stays ISOLATED
(FORMAT.md §7, tests/test_one_pager_isolation.py): it imports nothing from
HubDrive, so it has its own small client here instead of reasoning/cloud_llm.py.
The same rules, kept here by hand:

  * switched by the same .env settings as the rest of HubDrive:
      CLOUD_LLM_ENABLED=true, CLOUD_LLM_BASE_URL, CLOUD_LLM_API_KEY, CLOUD_LLM_AUTH,
      CLOUD_LLM_MODEL, and CLOUD_LLM_TASKS listing
        onepager_draft    the text (draft, translation, shorter claim)
        onepager_images   choosing the two pictures
  * email addresses and phone numbers are cut out before anything is sent;
  * every call is logged WITHOUT its text, in logs/onepager_cloud_calls.jsonl
    (read into the dashboard's Company GPT card by reasoning/cloud_llm.status);
  * any failure returns None, and the caller uses the local model as before.

The key is read from the environment or from the project's .env file, and is
never printed or logged.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
LOG = ROOT / "logs" / "onepager_cloud_calls.jsonl"
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?:\+|\b00)\d[\d\s/().-]{6,}\d|\b0\d{2,5}[\s/-]?\d{3,}[\s-]?\d{2,}")
_lock = threading.Lock()
_cfg: Optional[dict] = None
# For one run of the generator (sanitize.py): what may leave the Mac.
_redactor = None
_off_reason: Optional[str] = None


# Content marks: llm.py wraps the deck / source text it puts into a prompt, so
# only that is masked and HubDrive's own instructions ("60–90 words") stay
# readable. A message without marks is masked whole — a forgotten mark can
# only hide too much, never let something through.
_C0, _C1 = "\ue000", "\ue001"


def content(text: str) -> str:
    return f"{_C0}{text or ''}{_C1}"


def _mask_message(text: str) -> str:
    if _redactor is None:
        return text.replace(_C0, "").replace(_C1, "")
    if _C0 not in text:
        return _redactor.mask(text)
    import re as _re
    return _re.sub(_C0 + r"(.*?)" + _C1, lambda m: _redactor.mask(m.group(1)), text, flags=_re.S).replace(
        _C0, "").replace(_C1, "")


def use_redactor(redactor) -> None:
    """Everything sent from now on passes through redactor.mask, and every
    answer through redactor.unmask (the deck's chosen parts as placeholders)."""
    global _redactor
    _redactor = redactor


def off_for_this_run(reason: str) -> None:
    """Nothing from this run goes to the company GPT (e.g. nobody said whether
    the deck holds sensitive data); the local model writes it."""
    global _off_reason
    _off_reason = reason


def _settings() -> dict:
    """CLOUD_LLM_* from the environment, else from the project's .env."""
    global _cfg
    if _cfg is not None:
        return _cfg
    vals = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(errors="ignore").splitlines():
            m = re.match(r"\s*(CLOUD_LLM_[A-Z_]+|LLM_MODE)\s*=\s*(.*?)\s*$", line)
            if m:
                vals[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    for k, v in os.environ.items():
        if k.startswith("CLOUD_LLM_") or k == "LLM_MODE":
            vals[k] = v
    _cfg = {
        "enabled": vals.get("CLOUD_LLM_ENABLED", "").lower() in ("1", "true", "yes", "on"),
        "url": vals.get("CLOUD_LLM_BASE_URL", "").rstrip("/"),
        "key": vals.get("CLOUD_LLM_API_KEY", ""),
        "auth": vals.get("CLOUD_LLM_AUTH", "bearer") or "bearer",
        "model": vals.get("CLOUD_LLM_MODEL", "gpt-6-luna") or "gpt-6-luna",
        # G0 (15 Dec 2026): one-pagers are judgement work — the smart tier,
        # the fast one when the month's budget is at its downgrade mark.
        "smart": vals.get("CLOUD_LLM_MODEL_SMART", "") or "gpt-6.1-sol",
        "fast": vals.get("CLOUD_LLM_MODEL_FAST", "") or "gpt-6-luna",
        "prices": vals.get("CLOUD_LLM_PRICES", ""),
        "tasks": {t.strip() for t in vals.get("CLOUD_LLM_TASKS", "").split(",") if t.strip()},
        "timeout": float(vals.get("CLOUD_LLM_TIMEOUT", "") or 90),
        "mode": (vals.get("LLM_MODE", "") or "hybrid").strip().lower(),
    }
    return _cfg


def on(task: str) -> bool:
    c = _settings()
    listed = task in c["tasks"] or (c.get("mode") == "cloud" and task in ("onepager_draft", "onepager_images"))
    return bool(c["enabled"] and c["url"] and c["key"] and listed and not _off_reason)


_PRICES = {"gpt-6-luna": (0.10, 0.01, 0.50), "gpt-6.1-terra": (1.0, 0.05, 5.0), "gpt-6.1-sol": (2.0, 0.10, 10.0)}


def _budget_level() -> str:
    """The month's level, written by HubDrive (reasoning/cloud_llm.py) to
    logs/cloud_budget.json. Unreadable: treated as downgrade (cheap model)."""
    try:
        state = json.loads((ROOT / "logs" / "cloud_budget.json").read_text())
        if state.get("month") == datetime.utcnow().strftime("%Y-%m"):
            return state.get("level") or "ok"
        return "ok"            # a new month: the budget starts again
    except Exception:
        return "downgrade"


def model() -> str:
    c = _settings()
    fast = c.get("fast") or c.get("model") or "gpt-6-luna"
    smart = c.get("smart") or c.get("model") or "gpt-6.1-sol"
    return fast if _budget_level() in ("downgrade", "pause") else smart


def _price(m: str) -> tuple:
    table = dict(_PRICES)
    try:
        table.update({k: tuple(v) for k, v in json.loads(_settings().get("prices") or "{}").items()})
    except Exception:
        pass
    return table.get(m) or max(table.values(), key=lambda v: v[2])


def cloud_only() -> bool:
    """LLM_MODE=cloud (G1, 15 Dec 2026): no local model to fall back on."""
    return _settings().get("mode") == "cloud"


def model_label() -> str:
    return f"{model()} (company GPT)"


def _strictify(schema: dict) -> dict:
    """Every object closed, every key required — OpenAI's strict mode (same
    rule as reasoning/cloud_llm.strictify; copied, the tool imports nothing)."""
    if not isinstance(schema, dict):
        return schema
    keep = {"type", "properties", "required", "items", "enum", "additionalProperties", "description"}
    out = {k: v for k, v in schema.items() if k in keep}
    if out.get("type") == "object" or "properties" in out:
        props = {k: _strictify(v) for k, v in (out.get("properties") or {}).items()}
        out.update(type="object", properties=props, required=list(props), additionalProperties=False)
    if "items" in out:
        out["items"] = _strictify(out["items"])
    return out


def redact(text: str) -> str:
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text or ""))


def _log(task: str, ref: str, chars: int, ok: bool, ms: int, error: Optional[str],
         tokens_in: int = 0, tokens_out: int = 0, images: int = 0, *, model_used: str = "",
         tokens_cached: int = 0) -> None:
    m = model_used or model()
    p_in, p_cached, p_out = _price(m)
    cached = max(0, min(tokens_cached, tokens_in))
    usd = ((tokens_in - cached) * p_in + cached * p_cached + tokens_out * p_out) / 1e6
    row = {"at": datetime.utcnow().isoformat() + "Z", "task": task, "ref": (ref or "")[:80], "chars": chars,
           "images": images, "ok": ok, "ms": ms, "error": error, "tokens_in": tokens_in,
           "tokens_cached": tokens_cached, "tokens_out": tokens_out, "model": m, "usd": round(usd, 6)}
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(LOG, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass


def _post(body: dict) -> dict:
    import httpx
    c = _settings()
    url = c["url"] if c["url"].endswith("/chat/completions") or "?" in c["url"] else c["url"] + "/chat/completions"
    headers = ({"api-key": c["key"]} if c["auth"] == "api-key" else {"Authorization": f"Bearer {c['key']}"})
    r = httpx.post(url, headers=headers, json=body, timeout=c["timeout"])
    r.raise_for_status()
    return r.json()


def _call(task: str, messages: list, schema: Optional[dict], max_tokens: int, ref: str,
          chars: int, images: int = 0) -> Optional[dict]:
    m = model()
    body = {"model": m, "messages": messages,
            # gpt-6-luna thinks before answering; thinking counts against this
            # limit and only used tokens are billed (see reasoning/cloud_llm.py).
            # A whole German one-pager plus the thinking did not fit in 2,000
            # (Swiftron, 9 Dec 2026: cut off) — 8,000 for every one-pager call.
            "max_completion_tokens": max(max_tokens, 8000)}
    body["response_format"] = ({"type": "json_schema", "json_schema": {"name": task, "schema": _strictify(schema),
                                                                       "strict": True}}
                               if schema else {"type": "json_object"})
    t0 = time.monotonic()
    try:
        data = _post(body)
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ValueError("answer_cut_off")
        out = json.loads(choice["message"]["content"])
    except Exception as exc:
        code = getattr(getattr(exc, "response", None), "status_code", None)
        what = ("answer_cut_off" if str(exc) == "answer_cut_off"
                else type(exc).__name__ + (f" {code}" if code else ""))
        _log(task, ref, chars, False, int((time.monotonic() - t0) * 1000), what, images=images, model_used=m)
        logger.warning(f"[cloud] {task} failed ({what}); the local model takes over")
        return None
    u = data.get("usage") or {}
    _log(task, ref, chars, True, int((time.monotonic() - t0) * 1000), None,
         int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), images, model_used=m,
         tokens_cached=int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0))
    return out


def chat_json(system: str, user: str, schema: Optional[dict], max_tokens: int, ref: str = "") -> Optional[dict]:
    """One text call for the one-pager (draft, translation, claim). None when
    switched off or on any failure."""
    if not on("onepager_draft"):
        return None
    if _redactor is not None:
        system = _mask_message(system) + _redactor.system_note()
    user = _mask_message(user)
    system, user = redact(system), redact(user)
    out = _call("onepager_draft", [{"role": "system", "content": system}, {"role": "user", "content": user}],
                schema, max_tokens, ref, len(system) + len(user))
    return _redactor.unmask(out) if (out is not None and _redactor is not None) else out


# ── Pictures ─────────────────────────────────────────────────────────────────

MAX_CANDIDATES = 16

_PICK_SYSTEM = (
    "You choose the two pictures for a startup's one-page profile, which GT Hub sends to "
    "industrial partners. Slot 1, 'visual_solution': the product or solution itself — a product "
    "photo, a device, a screenshot of the software in use. Slot 2, 'visual_how_it_works': how it "
    "works — a diagram, a process or architecture graphic, the product in use, or its variants. "
    "Never choose: logos (the startup's or anyone else's), customer or partner logo walls, photos of "
    "people or the team, awards, stock photos with no product in them, slides that are mostly text, "
    "title slides, contact slides. Two different pictures. If nothing fits a slot, answer 0 for it."
)
_PICK_SCHEMA = {
    "type": "object",
    "properties": {
        "visual_solution": {"type": "object", "properties": {"n": {"type": "integer"}, "reason": {"type": "string"}},
                            "required": ["n", "reason"]},
        "visual_how_it_works": {"type": "object", "properties": {"n": {"type": "integer"}, "reason": {"type": "string"}},
                                "required": ["n", "reason"]},
    },
    "required": ["visual_solution", "visual_how_it_works"],
}


def _data_url(path: Path, max_side: int = 768) -> Optional[str]:
    try:
        from PIL import Image
        im = Image.open(path)
        im.load()
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None


def _order(files: List[str]) -> List[str]:
    """Up to MAX_CANDIDATES, embedded images before whole-slide renders, in
    file order — the renders are many and mostly text."""
    imgs = [f for f in files if "_page." not in f]
    pages = [f for f in files if "_page." in f]
    return (imgs + pages)[:MAX_CANDIDATES]


def pick_images(name: str, about: str, folder: Path, files: List[str]) -> dict:
    """{"visual_solution": {"file", "reason"}, "visual_how_it_works": {...}}
    for the slots the company GPT could fill from the candidates in `folder`;
    {} when switched off, nothing fits or the call fails. A person can change
    the choice (the other candidates stay in the folder)."""
    if not on("onepager_images") or not files:
        return {}
    chosen = []
    intro = _mask_message(f"Startup: {name}\nWhat it does: {content(' '.join((about or '').split())[:600])}\n\n"
                          f"The candidate pictures follow, numbered 1 to N in order. Answer with their numbers.")
    parts = [{"type": "text", "text": redact(intro)}]
    for f in _order(files):
        url = _data_url(folder / f)
        if url:
            chosen.append(f)
            parts.append({"type": "text", "text": f"Picture {len(chosen)}:"})
            parts.append({"type": "image_url", "image_url": {"url": url, "detail": "low"}})
    if not chosen:
        return {}
    out = _call("onepager_images", [{"role": "system", "content": _PICK_SYSTEM}, {"role": "user", "content": parts}],
                _PICK_SCHEMA, 600, name, len(parts[0]["text"]), images=len(chosen))
    picks, used = {}, set()
    for slot in ("visual_solution", "visual_how_it_works"):
        v = (out or {}).get(slot) or {}
        try:
            n = int(v.get("n") or 0)
        except (TypeError, ValueError):
            n = 0
        if 1 <= n <= len(chosen) and chosen[n - 1] not in used:
            used.add(chosen[n - 1])
            reason = " ".join(str(v.get("reason") or "").split())[:200]
            picks[slot] = {"file": chosen[n - 1], "reason": _redactor.unmask(reason) if _redactor else reason}
    return picks
