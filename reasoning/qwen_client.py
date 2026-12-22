import json
import re
import threading
import time
import logging
from typing import Optional, List, Dict
import httpx
from config import settings

# What an extracted name can be. Only "startup" is a lead; the rest are what
# newsletters and listing pages also name (processing/legitimacy.py).
ENTITY_TYPES = (
    "startup", "established_company", "person", "investor_or_fund",
    "event_or_program", "organisation", "media", "description_not_name",
)

# JSON Schema for structured startup extraction.
# Wrapped in an object (not top-level array) for maximum grammar compatibility.
# Optional string fields use anyOf-null so the model can express "not found".
# All string fields use plain "string" (no anyOf/null) — nullable types confuse
# llama.cpp constrained decoding on 7B models and produce empty extractions.
# All fields are required so the model fills every key; _normalize_startup()
# converts empty-string sentinels back to None before returning.
_STARTUP_EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "startups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name":           {"type": "string"},
                    "one_liner":      {"type": "string"},
                    "description":    {"type": "string"},
                    "website":        {"type": "string"},
                    "industry":       {"type": "string"},
                    "sub_industry":   {"type": "string"},
                    "tech_cluster":   {"type": "string"},
                    "country":        {"type": "string"},
                    "city":           {"type": "string"},
                    "address":        {"type": "string"},
                    "funding_stage":  {"type": "string"},
                    "funding_amount": {"type": "string"},
                    "founded_year":   {"type": "integer"},
                    "employee_count": {"type": "string"},
                    "contact_info":   {"type": "string"},
                    "published_date": {"type": "string"},
                    "founders":       {"type": "array", "items": {"type": "string"}},
                    "tags":           {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "name", "one_liner", "description", "website", "industry",
                    "sub_industry", "tech_cluster", "country", "city", "address",
                    "funding_stage", "funding_amount", "founded_year",
                    "employee_count", "contact_info", "published_date",
                    "founders", "tags",
                ],
            },
        }
    },
    "required": ["startups"],
}

# JSON Schema for Phase H-3's verification recheck (Layer 2). Deliberately a
# verdict-classification schema, not an extraction schema: never asks the
# model to propose a value, only whether the source text supports the one
# already stored.
_VERIFICATION_SCHEMA = {
    "type": "object",
    "properties": {
        "identity_match":       {"type": "boolean"},
        "summary":              {"type": "string"},
        "unsupported_fields":   {"type": "array", "items": {"type": "string"}},
        "contradicted_fields":  {"type": "array", "items": {"type": "string"}},
    },
    "required": ["identity_match", "summary", "unsupported_fields", "contradicted_fields"],
}

# JSON Schema for Phase W's web-search verification. Unlike _VERIFICATION_SCHEMA
# above (classify-only, never proposes a value), this one CAN propose a
# correct value per finding — it has independent ground truth (search
# results) to draw it from, and always carries the source_url it came from.
_WEB_VERIFICATION_SCHEMA = {
    "type": "object",
    "properties": {
        "identity_match": {"type": "boolean"},
        "summary":        {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field":         {"type": "string"},
                    "verdict":       {"type": "string"},
                    "correct_value": {"type": "string"},
                    "source_url":    {"type": "string"},
                },
                "required": ["field", "verdict", "correct_value", "source_url"],
            },
        },
    },
    "required": ["identity_match", "summary", "findings"],
}

# What each extracted name IS (processing/legitimacy.py) — a separate short
# call, NOT fields on the extraction schema. Measured 27 Oct 2026: adding them
# to extraction (first or last in the item, with a short prompt block) lost
# real startups — 3-4 of 6 found vs 6 of 6, one chunk coming back empty and a
# long list running past the timeout. Extraction stays exactly as it was.
_ENTITY_LABEL_SCHEMA = {
    "type": "object",
    "properties": {
        "labels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name":           {"type": "string"},
                    "entity_type":    {"type": "string", "enum": list(ENTITY_TYPES)},
                    "name_is_stated": {"type": "boolean"},
                },
                "required": ["name", "entity_type", "name_is_stated"],
            },
        }
    },
    "required": ["labels"],
}

# processing/legitimacy.py's second opinion on an uncertain name.
_ENTITY_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "entity_type":  {"type": "string", "enum": list(ENTITY_TYPES)},
        "is_startup":   {"type": "boolean"},
        "company_name": {"type": "string"},
        "confidence":   {"type": "string", "enum": ["high", "medium", "low"]},
        "reason":       {"type": "string"},
    },
    "required": ["entity_type", "is_startup", "company_name", "confidence", "reason"],
}

# Ask HubDrive (processing/use_case.py). Every key required, enums only, no
# nullable types — the same rules as every schema above.
def _use_case_breakdown_schema() -> dict:
    from config.thesis_loader import get_taxonomy
    tax = get_taxonomy()
    return {
        "type": "object",
        "properties": {
            "areas": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "title":            {"type": "string"},
                    "summary":          {"type": "string"},
                    "keywords":         {"type": "array", "items": {"type": "string"}},
                    "exclude_keywords": {"type": "array", "items": {"type": "string"}},
                    "industries":       {"type": "array", "items": {"type": "string", "enum": list(tax["industries"])}},
                    "tech_clusters":    {"type": "array", "items": {"type": "string", "enum": list(tax["all_clusters"])}},
                },
                "required": ["title", "summary", "keywords", "exclude_keywords", "industries", "tech_clusters"],
            }},
            "criteria": {
                "type": "object",
                "properties": {
                    "region":         {"type": "string", "enum": ["DACH", "EU", "any"]},
                    "countries":      {"type": "array", "items": {"type": "string"}},
                    "founded_after":  {"type": "integer"},
                    "funding_stages": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["region", "countries", "founded_after", "funding_stages"],
            },
            "private_terms": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["areas", "criteria", "private_terms"],
    }


_USE_CASE_FIT_SCHEMA = {
    "type": "object",
    "properties": {
        "judgements": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "n":        {"type": "integer"},
                "fit":      {"type": "string", "enum": ["strong", "partial", "weak", "no"]},
                "quote":    {"type": "string"},
                "reason":   {"type": "string"},
                "usp_line": {"type": "string"},
                "usp_line_de": {"type": "string"},
            },
            "required": ["n", "fit", "quote", "reason", "usp_line", "usp_line_de"],
        }},
    },
    "required": ["judgements"],
}

_USE_CASE_QUERIES_SCHEMA = {
    "type": "object",
    "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
    "required": ["queries"],
}

# String fields that should be None (not "") when the model returns empty/zero.
_NULLABLE_STR_FIELDS = (
    "one_liner", "description", "website", "industry", "sub_industry",
    "tech_cluster", "country", "city", "address", "funding_stage",
    "funding_amount", "employee_count", "contact_info", "published_date",
)


# G2 (15 Dec 2026): what the company GPT returns per company — the same fields
# plus what the name refers to, so no second labelling call is needed.
import copy as _copy
_STARTUP_EXTRACTION_SCHEMA_GPT = _copy.deepcopy(_STARTUP_EXTRACTION_SCHEMA)
_STARTUP_EXTRACTION_SCHEMA_GPT["properties"]["startups"]["items"]["properties"].update({
    "entity_type": {"type": "string", "enum": list(ENTITY_TYPES)},
    "name_is_stated": {"type": "boolean"},
})
_STARTUP_EXTRACTION_SCHEMA_GPT["properties"]["startups"]["items"]["required"] += ["entity_type", "name_is_stated"]


def excerpt_around(text: str, name: str, size: int = 2000) -> str:
    """The `size` characters of `text` around the first mention of `name` —
    the source excerpt stored with a record. With 12,000-character pieces
    (cloud mode) the first 2,000 characters often don't mention the company."""
    text = text or ""
    if len(text) <= size:
        return text
    i = text.lower().find((name or "").strip().lower()) if name else -1
    if i < 0:
        return text[:size]
    start = max(0, min(i - size // 3, len(text) - size))
    return text[start:start + size]


# A placeholder left in an answer ("[email]", "[PERSON_3]", "[PARTNER]") is not
# a value: it must never be stored or proposed as an update (trial, 15 Dec 2026:
# seven contact emails were nearly replaced by "[email]").
_LEFT_PLACEHOLDER = re.compile(r"\[(?:email|phone|address|web address|(?:PERSON|EMAIL|PHONE|COMPANY|FIGURE|HIDDEN)_\d+|PARTNER)\]",
                               re.IGNORECASE)


def _drop_placeholders(s: dict) -> dict:
    for k, v in list(s.items()):
        if isinstance(v, str) and _LEFT_PLACEHOLDER.search(v):
            s[k] = "" if k in ("name", "website", "contact_info", "address", "city", "country") or \
                _LEFT_PLACEHOLDER.fullmatch(v.strip()) else _LEFT_PLACEHOLDER.sub("", v).strip()
        elif isinstance(v, list):
            s[k] = [x for x in v if not (isinstance(x, str) and _LEFT_PLACEHOLDER.search(x))]
    return s


def _normalize_startup(s: dict) -> dict:
    """Convert empty-string sentinels to None so upsert_startup sees null values."""
    s = _drop_placeholders(s)
    for field in _NULLABLE_STR_FIELDS:
        if s.get(field) == "":
            s[field] = None
    if s.get("founded_year") == 0:
        s["founded_year"] = None
    return s


_STAGE_PATTERNS = [
    ("Pre-Seed", r"\bpre[-\s]?seed"),
    ("Seed", r"(?<!pre-)(?<!pre )(?<!pre)\bseed[-\s]?(?:runde|round|finanzierung|funding|investment|phase)\b|\bin (?:a|einer) seed\b"),
    ("Series A", r"\bseries[-\s]?a\b"),
    ("Series B", r"\bseries[-\s]?b\b"),
    ("Series C", r"\bseries[-\s]?c\b"),
    ("Series D", r"\bseries[-\s]?d\b"),
]


def stage_stated_in(text: str) -> Optional[str]:
    """
    The funding stage a chunk states, if it states exactly one — else None.

    27 Oct 2026: the extraction model often leaves funding_stage empty on a
    German blurb that says it outright ("hat in einer Seed-Runde 10,7
    Millionen eingesammelt" → Polysense, stage null). Only used when the
    chunk produced ONE startup, so the stage can't land on the wrong company,
    and only when one stage is named (a "Seed … now Series A" history is left
    alone for a person).
    """
    t = (text or "").lower()
    found = {name for name, pat in _STAGE_PATTERNS if re.search(pat, t)}
    return found.pop() if len(found) == 1 else None


def _text_contains(value: str, text_lower: str) -> bool:
    """
    Case-insensitive substring check with hyphen/space normalization, so
    "Series A" matches source text like "Series-A-Finanzierung" and "Seed"
    matches "Seed-Runde" (German compounds glue the stage word onto the noun).
    """
    v = (value or "").strip().lower()
    if not v:
        return False
    variants = {v, v.replace(" ", "-"), v.replace("-", " "), v.replace(" ", "")}
    return any(variant and variant in text_lower for variant in variants)


def _signal_present(signals, text_lower: str) -> bool:
    """
    True if any configured signal word/phrase genuinely appears in the text.

    Single alphabetic words are matched on real word boundaries — plain
    substring matching let short signals false-positive inside unrelated
    words: "fte" (meant as "full-time equivalent") matched inside "often",
    and separately "people" matched inside the podcast show name "Pitch &
    People" — both confirmed live (Phase H-4, and the Circular Materials
    case, 23 Jul), both let a fabricated employee_count survive grounding.
    Multi-word phrases and non-alphabetic signals (e.g. "$") keep plain
    substring matching, since \\b doesn't behave usefully around spaces or
    punctuation.
    """
    for sig in signals:
        s = (sig or "").lower().strip()
        if not s:
            continue
        if s.isalpha():
            if re.search(rf"\b{re.escape(s)}\b", text_lower):
                return True
        elif s in text_lower:
            return True
    return False


def _ground_startup(s: dict, source_text: str, cfg: dict) -> dict:
    """
    Phase H-1: null any high-fabrication-risk field that has no literal
    support in the chunk it was extracted from.

    This is what catches the Polysense class of bug — a chunk with no
    founding year or headcount at all was still producing a confident
    "founded_year": 2003 / "employee_count": "51-200" out of nowhere (or
    worse, borrowed from a neighboring company's paragraph in the same
    chunk). Only numeric/enum/name fields are gated; paraphrased fields
    (description, industry, tech_cluster, city, country) are left alone —
    nulling a correct paraphrase would be worse than leaving a wrong one for
    the Phase H-3 LLM deep-recheck to catch later.

    Never drops the record — only clears individual fields — and always
    records what it nulled in `s["_grounding"]` so Phase H-2/H-3 can surface
    it as verification evidence.
    """
    text_lower = source_text.lower()
    nulled: list = []
    dropped_founders: list = []

    if cfg.get("check_founded_year", True) and s.get("founded_year"):
        year = str(s["founded_year"])
        matches = list(re.finditer(rf"\b{re.escape(year)}\b", source_text))
        if not matches:
            s["founded_year"] = None
            nulled.append("founded_year")
        else:
            # The year must appear near an actual founding-context signal —
            # not merely exist somewhere in the chunk (a coincidental date
            # elsewhere, e.g. an article's own publish date, would
            # otherwise trivially "prove" a fabricated founding year; see
            # config/tuning.yaml's founded_year_signals comment).
            signals = cfg.get("founded_year_signals") or []
            window = cfg.get("founded_year_context_chars", 60)
            has_context = any(
                _signal_present(signals, source_text[max(0, m.start() - window):m.end() + window].lower())
                for m in matches
            )
            if not has_context:
                s["founded_year"] = None
                nulled.append("founded_year")

    if cfg.get("check_funding_stage", True) and s.get("funding_stage"):
        if not _text_contains(s["funding_stage"], text_lower):
            s["funding_stage"] = None
            nulled.append("funding_stage")

    if cfg.get("check_funding_amount", True) and s.get("funding_amount"):
        signals = cfg.get("funding_amount_signals") or []
        has_digit = bool(re.search(r"\d", source_text))
        has_signal = _signal_present(signals, text_lower)
        if not (has_digit and has_signal):
            s["funding_amount"] = None
            nulled.append("funding_amount")

    if cfg.get("check_employee_count", True) and s.get("employee_count"):
        signals = cfg.get("employee_count_signals") or []
        if not _signal_present(signals, text_lower):
            s["employee_count"] = None
            nulled.append("employee_count")

    if cfg.get("check_founders", True) and s.get("founders"):
        # ROOT CAUSE of the founders-shredding corruption (proven 16 Aug):
        # this loop used to iterate s["founders"] directly. When that value
        # was a bare STRING rather than a list -- which the LLM's own output,
        # a manual /add-startup payload, or an already-corrupted raw_data row
        # can all produce -- `for name in "Anne Sraders"` iterates CHARACTERS,
        # and every single letter that happens to appear as a standalone token
        # in the source text passes the surname check and gets "kept". That is
        # exactly the ['A','t','e','S','t','t','e'] shape found in the DB.
        # It ran on every ingest AND every nightly recheck, which is why a
        # fresh corrupted row (Moss, 15 Aug 01:16) appeared even after the
        # 14 Aug repair. safe_string_list is the same coercion every other
        # tags/founders read/write site now goes through.
        from processing.field_policy import safe_string_list

        kept = []
        for name in safe_string_list(s["founders"]):
            if not isinstance(name, str) or not name.strip():
                continue
            surname = name.strip().split()[-1]
            if re.search(rf"\b{re.escape(surname)}\b", source_text, re.IGNORECASE):
                kept.append(name)
            else:
                dropped_founders.append(name)
        s["founders"] = kept

    if nulled or dropped_founders:
        s["_grounding"] = {"nulled": nulled, "dropped_founders": dropped_founders}
        logger.info(
            f"[Grounding] '{s.get('name', '?')}': nulled={nulled} "
            f"dropped_founders={dropped_founders}"
        )
    return s


def _is_implausible_startup_name(name: str, cfg: dict) -> bool:
    """
    Phase J (4 Aug, extended same day): True if `name` is not a plausible
    single company name — an institution/established incumbent, a
    fabricated generic noun phrase, an article headline/subheading, or
    multiple companies concatenated into one name field. Backs up (never
    replaces) the prompt-level EXCLUDE rules, which proved unreliable on
    their own — confirmed three times live now: a schwaben.digital press
    archive (31 Jul/3 Aug) and a hochschule-biberach.de partner-logo page
    (4 Aug) both extracted banks/chambers/law firms/large industrial
    incumbents (Liebherr, PERI, Goldbeck, Ed. Züblin) as "startups"; then a
    munich-startup.de crawl (4 Aug) surfaced ~272 evidence-free records
    whose "names" were actually article headlines ("Industrie 4.0: Wie
    Münchner Startups die Industrie digitalisieren"), person names bled
    into the name field from bylines, and comma-concatenated multi-company
    lists ("menstruflow, Nouxx, nghty berlin, Olena Scent" — 4 companies in
    one field). Same "prompt alone isn't enough" lesson as the geo_scope
    hard filter (Phase D).

    Unlike _ground_startup, this drops the WHOLE record rather than nulling
    a field — none of these are a real single startup, there is no partial
    record worth keeping.

    Keyword/incumbent matching goes through _signal_present, which requires
    a real word-boundary match for alphabetic terms (not a loose substring)
    so a real company whose name merely contains a similar-looking
    substring is never false-positive dropped.

    The colon/question-mark/multi-comma checks were verified against every
    name already in the database before shipping (4 Aug): 6/6 colon-bearing
    names and 5/5 names with 2+ commas were confirmed headline/list junk,
    zero false positives — real company names essentially never contain a
    raw ':' or '?', and two or more commas in a name field is a reliable
    "multiple entities got concatenated" tell.
    """
    if not cfg.get("enabled", True):
        return False

    stripped = (name or "").strip()
    if not stripped:
        return False
    name_lower = stripped.lower()

    if _signal_present(cfg.get("institution_keywords") or [], name_lower):
        return True
    if _signal_present(cfg.get("known_incumbents") or [], name_lower):
        return True

    pattern = cfg.get("generic_phrase_regex")
    if pattern and re.match(pattern, stripped, re.IGNORECASE):
        return True

    if cfg.get("reject_colon", True) and ":" in stripped:
        return True
    if cfg.get("reject_question_mark", True) and "?" in stripped:
        return True
    max_commas = cfg.get("max_commas", 1)
    if max_commas is not None and stripped.count(",") > max_commas:
        return True

    headline_pattern = cfg.get("headline_number_pattern")
    if headline_pattern and re.match(headline_pattern, stripped, re.IGNORECASE):
        return True

    regional_pattern = cfg.get("regional_collective_pattern")
    if regional_pattern and re.search(regional_pattern, stripped, re.IGNORECASE):
        return True

    person_title_pattern = cfg.get("person_title_pattern")
    if person_title_pattern and re.search(person_title_pattern, stripped, re.IGNORECASE):
        return True

    academic_office_pattern = cfg.get("academic_office_pattern")
    if academic_office_pattern and re.match(academic_office_pattern, stripped, re.IGNORECASE):
        return True

    return False


logger = logging.getLogger(__name__)


def _site_strategy_context(url: str, signals: dict, deterministic: dict, own_pattern: str) -> dict:
    """
    Turn StructuralSignals.to_dict() / PageStrategy.to_dict() into the exact
    kwargs SITE_STRATEGY_PROMPT expects — a compact, human-readable summary,
    never raw HTML, never the full nested dicts (a 7B model does better with
    a short prose-like card than with dumped JSON, the same lesson every
    other prompt in this module already follows).
    """
    def pct(v) -> str:
        return f"{round((v or 0) * 100)}%"

    group = signals.get("primary_group")
    if group:
        group_summary = (
            f"{group['signature']}  n={group['n']}  score={group['score']}\n"
            f"  linked: {pct(group['frac_with_link'])}  distinct links: {pct(group['frac_unique_href'])}  "
            f"distinct names: {pct(group['frac_unique_name'])}\n"
            f"  with image: {pct(group['frac_with_img'])}  with heading: {pct(group['frac_with_heading'])}  "
            f"headline-shaped names: {pct(group['frac_headline_names'])}\n"
            f"  median item text: {group['median_text_len']} chars  name-only: {group['name_only']}\n"
            f"  sample names: {group['sample_names']}"
        )
    else:
        group_summary = "none — no repeating structural group cleared the detection threshold"

    others = signals.get("other_groups") or []
    other_groups_summary = (
        "; ".join(f"{g['signature']} n={g['n']} score={g['score']}" for g in others[:4])
        if others else "none"
    )

    jsonld_types = signals.get("jsonld_types") or {}
    jsonld_summary = (
        f"{signals.get('jsonld_item_count', 0)} item(s), types: {jsonld_types}"
        if jsonld_types else "none found"
    )

    render_gain = signals.get("render_gain")
    render_gain_str = f"{render_gain}x" if render_gain is not None else "not tested (rendered directly)"

    return {
        "url": url,
        "own_pattern": own_pattern or "(domain default)",
        "text_len": signals.get("text_len", 0),
        "render_gain": render_gain_str,
        "prose_density": signals.get("prose_density", 0),
        "link_density": signals.get("link_density", 0),
        "jsonld_summary": jsonld_summary,
        "pagination_kind": signals.get("pagination_kind") or "none detected",
        "group_summary": group_summary,
        "other_groups_summary": other_groups_summary,
        "detail_link_pattern": signals.get("detail_link_pattern") or "none detected",
        "detail_link_coverage": pct(signals.get("detail_link_coverage")),
        "det_page_shape": deterministic.get("page_shape", "unknown"),
        "det_text_extraction": deterministic.get("text_extraction", "full_text"),
        "det_chunking": deterministic.get("chunking", "sliding_window"),
        "det_needs_render": deterministic.get("needs_render", False),
        "det_reason": deterministic.get("reason", ""),
    }


class CloudOnlyFailure(RuntimeError):
    """Cloud mode: the company GPT could not do this job, and there is no
    local model to fall back on. The caller's usual failure handling runs."""


class QwenClient:
    """
    Thin wrapper around Ollama for Qwen3:14b inference.

    Key design principles:
    - Small, focused prompts (no history replay)
    - Hard token cap on output
    - <think> tag stripping for Qwen3
    - Synchronous — called from FastAPI background tasks or scripts

    think=False on every self.model call (11 Aug 2026): live A/B tested on
    this machine against a real COMPARISON_PROMPT case — think=False took
    the same call from ~65s to ~12.6s (5x) with no loss of quality or
    instruction-following (verified: it still correctly flagged low-
    verification-status startups, still declined to invent facts). Thinking
    mode was never adding value here, only latency and GPU-mutex hold time —
    the latter plausibly a contributor to the historical 14B-wedges-Ollama
    incidents this class's docstring/callers reference elsewhere. Output is
    still passed through _strip_thinking() as a no-op safety net in case a
    future prompt or model revision reintroduces a <think> block anyway.
    """

    def __init__(self):
        self.model = settings.ollama_reason_model
        self.base_url = settings.ollama_base_url
        self._ollama_client = None         # lazy reason client (14B, 120s timeout)
        self._extract_ollama_client = None # lazy extract client (7B, 45s timeout)
        self._verify_ollama_client = None  # lazy verify client (14B, 180s timeout)
        self._classify_ollama_client = None # lazy classify client (7B, 120s timeout)
        self._web_verify_ollama_client = None  # lazy web-verify client (14B, 300s timeout)
        self._site_strategy_ollama_client = None  # lazy site-strategist client (14B, 240s timeout)
        # Derived from max_qwen_workers so config and semaphore stay in sync.
        self._semaphore = threading.Semaphore(settings.max_qwen_workers)

    def _client(self):
        if self._ollama_client is None:
            import ollama
            self._ollama_client = ollama.Client(
                host=self.base_url,
                timeout=120,
            )
        return self._ollama_client

    def _extract_client(self):
        """Separate client for the small extraction model with a tighter timeout."""
        if self._extract_ollama_client is None:
            import ollama
            # 7B model: ~8–15s for typical chunks, up to ~60s for dense portfolio pages
            # with 10+ companies and all fields required. 75s gives adequate headroom.
            self._extract_ollama_client = ollama.Client(
                host=self.base_url,
                timeout=75,
            )
        return self._extract_ollama_client

    def _verify_client(self):
        """
        Separate client for Phase H-3 verification recheck. Reuses the 14B
        reasoning model but with a longer timeout than _client()'s 120s —
        observed in testing: giving the model enough num_predict budget to
        actually finish its <think> reasoning plus a structured-output
        verdict occasionally takes longer than 120s for a dense record.

        Bumped 180s -> 240s (27 Jul): confirmed live that individual calls
        can legitimately run past 180s with nothing else competing for the
        GPU (recheck_record now also retries once — see its docstring —
        but the retry should rarely be needed once the ceiling itself has
        real headroom).
        """
        if self._verify_ollama_client is None:
            import ollama
            self._verify_ollama_client = ollama.Client(
                host=self.base_url,
                timeout=240,
            )
        return self._verify_ollama_client

    def _web_verify_client(self):
        """
        Separate client for Phase W web-verification. Reuses the 14B model
        but with a longer timeout than _verify_client()'s 180s — confirmed
        live 27 Jul: web_verify_record's prompt embeds up to 5 full
        search-result snippets (title+URL+excerpt each) on top of the
        record's own field list, measurably heavier than recheck_record's
        single 2000-char source_excerpt, and two consecutive real calls
        (same record, same 5 results) both exceeded 180s with nothing else
        competing for the GPU — this isn't a fluke, the prompt is just
        bigger than the original 180s budget assumed.
        """
        if self._web_verify_ollama_client is None:
            import ollama
            self._web_verify_ollama_client = ollama.Client(
                host=self.base_url,
                timeout=300,
            )
        return self._web_verify_ollama_client

    def _classify_client(self):
        """
        Separate client for Phase V-2 classification. Still the small 7B
        model, but _extract_client()'s 75s timeout isn't always enough here —
        confirmed live 27 Jul: the classification grammar constrains
        tech_cluster to a 114-value enum (config/taxonomy.yaml's full flat
        cluster list) plus the grouped taxonomy spelled out in the prompt
        text, and constrained decoding over that much larger grammar than a
        normal extraction call occasionally exceeded 75s (one real call timed
        out at 75s; a similar call finished cleanly in 56s) even though the
        model and call shape are otherwise identical to extract_startups.
        """
        if self._classify_ollama_client is None:
            import ollama
            self._classify_ollama_client = ollama.Client(
                host=self.base_url,
                timeout=120,
            )
        return self._classify_ollama_client

    def _site_strategy_client(self):
        """
        Separate client for Phase R-3's site strategist. Runs on the 14B
        REASONING model (self.model), not the 7B extraction model the rest
        of this file's docstring/plan initially specified — deviation
        confirmed necessary live, 3 Aug: the 7B model agreed with every
        deterministic verdict handed to it verbatim, INCLUDING two real,
        already-known-wrong ones (uni-augsburg.de and cdtm.de's homepage
        hero/CTA sections, whose sample names are literally "Newsletter",
        "Social Media", "Meet them" — not companies), even after a
        strengthened prompt with an explicit worked counter-example. The 14B
        model, given the EXACT SAME prompt, correctly caught both
        (page_shape: non_content, "sample names include UI labels, page
        copy, and asset labels"). This is a genuine judgment task — telling
        a marketing block from a real company directory from short text
        samples — not the simple enum-pick classify_startup() does, and it
        matches this project's own established two-tier split (14B for
        judgment, dozens of calls; 7B for volume, thousands of calls): this
        call happens once per (domain, url_pattern), cached for
        settings.site_profile_ttl_days, so 14B's extra latency (~78s
        observed) is negligible at the actual call volume.

        240s timeout, matching _verify_client() — same model, same
        <think>-then-structured-output shape, same empirically-needed
        headroom.
        """
        if self._site_strategy_ollama_client is None:
            import ollama
            self._site_strategy_ollama_client = ollama.Client(
                host=self.base_url,
                timeout=240,
            )
        return self._site_strategy_ollama_client

    # ── The cloud model (reasoning/cloud_llm.py) ──────────────────────────
    # Every public task asks _cloud_first before its local call. It returns
    # the cloud's answer only when that task is approved and switched on
    # (cloud_llm.routed) and the call went through the privacy steps and
    # succeeded; otherwise None, and the caller runs its local code exactly
    # as before. With the master switch off (the default) nothing changes.

    # In cloud mode (settings.llm_mode == "cloud", G1) there is no local model
    # to fall back on: a failed call is tried again after these waits, then the
    # job fails visibly (CloudOnlyFailure) instead of writing a worse answer.
    CLOUD_RETRY_WAITS = (2, 8, 30)

    @staticmethod
    def _cloud_first(task: str, system: str, prompt: str, schema: Optional[dict], max_tokens: int,
                     ref: Optional[str] = None, known_names=(), keep=(), strip: Optional[dict] = None):
        from reasoning import cloud_llm
        if cloud_llm.cloud_only():
            return QwenClient._cloud_only(task, system, prompt, schema, max_tokens, ref, known_names, keep, strip)
        if not task or not cloud_llm.routed(task):
            return None
        try:
            if schema is None:
                return cloud_llm.chat_text(task, system, prompt, max_tokens=max_tokens, ref=ref,
                                           known_names=known_names, keep=keep)
            return cloud_llm.chat_json(task, system, prompt, schema, max_tokens=max_tokens, ref=ref,
                                       known_names=known_names, keep=keep, strip=strip)
        except cloud_llm.CloudUnavailable:
            return None

    @staticmethod
    def _cloud_only(task, system, prompt, schema, max_tokens, ref, known_names, keep, strip=None):
        from reasoning import cloud_llm
        if not task:
            raise CloudOnlyFailure("this call has no task name, and cloud mode runs no local model")
        if not cloud_llm.routed(task):
            # private, switched off, or paused by the budget: never a local model here
            raise CloudOnlyFailure(f"{task} can't run now (company GPT off, private, or budget paused)")
        last = None
        for wait in (0,) + QwenClient.CLOUD_RETRY_WAITS:
            if wait:
                time.sleep(wait)
            try:
                if schema is None:
                    return cloud_llm.chat_text(task, system, prompt, max_tokens=max_tokens, ref=ref,
                                               known_names=known_names, keep=keep)
                return cloud_llm.chat_json(task, system, prompt, schema, max_tokens=max_tokens, ref=ref,
                                           known_names=known_names, keep=keep, strip=strip)
            except cloud_llm.CloudUnavailable as exc:
                last = exc
                # refusals won't change on a retry
                if (str(exc) in ("partner_term", "partner_check_failed", "budget_paused", "partner_unknown")
                        or "private" in str(exc)):
                    break
        raise CloudOnlyFailure(f"{task}: the company GPT failed ({last})")

    def routed_json(self, task: str, system: str, prompt: str, schema: dict, *, num_predict: int,
                    model: Optional[str] = None, extract_model: bool = False, ref: Optional[str] = None,
                    known_names=(), keep=()) -> tuple:
        """(answer, model that gave it) for callers outside this class — the
        Review Inbox adjudicators, the researcher, regional enrichment. Cloud
        first when `task` is switched on, else ONE local call with the same
        options those callers always used (no retry, no semaphore: their own
        policy is unchanged). Raises on local failure, as their direct
        Ollama call did."""
        from contextlib import nullcontext
        from reasoning import cloud_llm

        tried_cloud = cloud_llm.routed(task)
        out = self._cloud_first(task, system, prompt, schema, num_predict, ref, known_names, keep)
        if out is not None:
            # the model that actually answered (tier and budget decide it),
            # not the old single-model setting
            return out, cloud_llm.last_usage().get("model") or cloud_llm.model_for(task)
        # The caller skipped the GPU lock because the cloud was meant to answer
        # (processing/gpu_lock.gpu_for); falling back, queue for the local
        # model at least within this process.
        queue = self._semaphore if tried_cloud else nullcontext()
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        with queue:
            if extract_model:
                # regional/enrich.py: the SMALL model on its own 120 s client (see _verify_sync there)
                model = model or settings.ollama_extract_model
                response = self._classify_client().chat(
                    model=model, messages=messages, format=schema,
                    options={"temperature": 0, "num_predict": num_predict})
            else:
                model = model or self.model
                response = self._client().chat(
                    model=model, messages=messages, format=schema, think=False,
                    options={"temperature": 0, "num_predict": num_predict})
        return json.loads(response["message"]["content"]), model

    def extract_startups(self, text: str, chunk_kind: Optional[str] = None) -> list:
        """
        Extract startup entities from text using the small fast extraction model.

        Uses Ollama structured output (format= JSON schema) so the response is
        guaranteed-valid JSON — no <think> stripping or parse-repair needed.
        Retries once after a 2-second pause on transient failure, then re-raises
        so the caller (worker_queue) can count the failure and move on.

        Phase H-1: after parsing, each startup passes through a deterministic
        source-grounding gate (_ground_startup) that nulls fabrication-prone
        fields unsupported by this chunk's text, and carries a bounded excerpt
        of the source chunk (`_source_excerpt`) for the Phase H-3 recheck.

        chunk_kind (Phase R-4): None (every legacy caller) or "name_batch"
        always gets the full EXTRACTION_PROMPT — that's today's exact,
        unconditional behaviour, since a legacy chunk's own text already
        carries the LOGO_GRID_CHUNK_HEADER self-description when it's a name
        batch. Only an explicit "prose"/"card" (the adaptive pipeline telling
        this call directly that the chunk isn't a bare name list) switches to
        EXTRACTION_PROMPT_PROSE — ~30 lines shorter per call, a real token
        saving, since the model no longer needs instructions for a shape this
        chunk provably isn't.
        """
        from reasoning import cloud_llm
        from reasoning.prompts import (EXTRACTION_PROMPT, EXTRACTION_PROMPT_PROSE, EXTRACTION_USER_GPT,
                                       SYSTEM_EXTRACTOR, SYSTEM_EXTRACTOR_GPT)
        from config.tuning_loader import get_extraction_rules, get_grounding_config, get_institutional_junk_config

        rules = get_extraction_rules()
        exclude_rules = "\n".join(f"- {line}" for line in (rules.get("exclude") or []))
        template = EXTRACTION_PROMPT if chunk_kind in (None, "name_batch") else EXTRACTION_PROMPT_PROSE
        prompt = template.format(
            text=text,
            include_rules=rules.get("include", ""),
            exclude_rules=exclude_rules,
        )
        messages = [
            {"role": "system", "content": SYSTEM_EXTRACTOR},
            {"role": "user",   "content": prompt},
        ]

        # G2: the company GPT gets its own instructions (rules in the cached
        # system message, the text alone in the user message) and returns the
        # entity type in the same answer.
        if cloud_llm.cloud_only() or cloud_llm.routed("extract_startups"):
            system_gpt = SYSTEM_EXTRACTOR_GPT.format(include_rules=rules.get("include", ""),
                                                     exclude_rules=exclude_rules)
            cloud = self._cloud_first("extract_startups", system_gpt, EXTRACTION_USER_GPT.format(text=text),
                                      _STARTUP_EXTRACTION_SCHEMA_GPT, 4000, ref=f"chunk {len(text)} chars")
        else:
            cloud = None
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(2):
            try:
                if cloud is not None:
                    # The cloud's answer goes through exactly the same checks
                    # below (names, labels, grounding against THIS text).
                    data, cloud = cloud, None
                else:
                    with self._semaphore:
                        response = self._extract_client().chat(
                            model=settings.ollama_extract_model,
                            messages=messages,
                            format=_STARTUP_EXTRACTION_SCHEMA,
                            # think=False here too (17 Sep 2026). It was set on
                            # every reasoning-model call in Aug but never on this
                            # one, because the extraction model of the day
                            # (qwen2.5:7b-instruct) has no thinking mode and so
                            # didn't need it. That made the extraction path
                            # quietly unable to run ANY Qwen3-generation model:
                            # measured on this machine, qwen3:8b and qwen3.5:9b
                            # both scored 0.00 precision and 0.00 recall on a
                            # 5-case extraction set, timing out on 9 of 10 calls,
                            # because the reasoning block consumes the whole
                            # num_predict budget before the constrained JSON is
                            # ever emitted.
                            #
                            # Harmless on a non-thinking model — A/B'd on the same
                            # input: 35.1s with, 37.8s without, byte-identical
                            # output. So this is set unconditionally rather than
                            # sniffing the model name, which would need updating
                            # for every future model.
                            think=False,
                            options={"temperature": 0, "num_predict": 3000},
                        )
                    data = json.loads(response["message"]["content"])
                startups = [_normalize_startup(s) for s in data.get("startups", [])]

                junk_cfg = get_institutional_junk_config()
                startups = [s for s in startups if not _is_implausible_startup_name(s.get("name"), junk_cfg)]
                labelled = startups and all("entity_type" in s for s in startups)
                if labelled:
                    # the company GPT's answer already says what each name is (G2)
                    for s in startups:
                        kind = s.pop("entity_type", None)
                        s["_entity"] = {"type": kind if kind in ENTITY_TYPES else None,
                                        "name_is_stated": s.pop("name_is_stated", None)}
                elif startups:
                    labels = self.label_entities(text, [s.get("name") or "" for s in startups])
                    for s in startups:
                        s.pop("entity_type", None)
                        s.pop("name_is_stated", None)
                        s["_entity"] = dict(labels.get((s.get("name") or "").strip().lower()) or {})

                grounding_cfg = get_grounding_config()
                for s in startups:
                    if grounding_cfg.get("enabled", True):
                        s = _ground_startup(s, text, grounding_cfg)
                    s["_source_excerpt"] = excerpt_around(text, s.get("name") or "")
                    # Against the FULL chunk — the stored excerpt is cut at
                    # 2,000 characters and the name can sit further down.
                    if isinstance(s.get("_entity"), dict):
                        from processing.legitimacy import _in_text
                        s["_entity"]["name_in_text"] = _in_text(s.get("name") or "", text)
                if len(startups) == 1 and not startups[0].get("funding_stage"):
                    stage = stage_stated_in(text)
                    if stage:
                        startups[0]["funding_stage"] = stage

                return startups
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(
                        f"[Extract] Attempt 1 failed ({exc}), retrying in 2s…"
                    )
                    time.sleep(2)

        raise last_exc

    def recheck_record(self, prompt: str, known_names=(), keep=()) -> dict:
        """
        Phase H-3 Layer 2: ask the 14B reasoning model whether a stored
        record's fields are actually supported by its own source_excerpt.

        Uses structured output (format=schema) on the reasoning model, the
        same way extract_startups() does on the extraction model, rather
        than parsing free-text prose — reliable JSON beats hoping a
        "thinking" model formats its answer correctly, the same lesson that
        shaped extract_startups() and led to deleting the old
        parse_json_array() repair-hack. _strip_thinking still runs first
        since Qwen3 emits a <think> block before its answer.

        num_predict is deliberately generous (matches extract_startups'
        budget): Qwen3's <think> reasoning alone can run several hundred
        tokens, and a tight cap here was observed in testing to exhaust the
        whole budget on thinking before the model ever reached the actual
        JSON, returning empty content and failing to parse.

        Returns {"identity_match": bool, "summary": str,
        "unsupported_fields": [...], "contradicted_fields": [...]}.
        Raises on repeated failure — the caller (processing/verifier.py)
        decides how to handle an unreachable/failing Ollama.

        One retry with backoff (added 27 Jul after a live find: this call
        previously had none, unlike extract_startups/classify_startup/
        web_verify_record — a single call landing on the slow side of the
        latency range (observed 30-265s live this session) would raise
        immediately, and the caller's "this looks like Ollama is down"
        heuristic then abandoned the ENTIRE rest of a 400+ record batch on
        one outlier, every night, for at least 5 days straight before this
        was caught).
        """
        from reasoning.prompts import SYSTEM_VERIFIER

        cloud = self._cloud_first("recheck_record", SYSTEM_VERIFIER, prompt, _VERIFICATION_SCHEMA, 3000,
                                  known_names=known_names, keep=keep)
        if cloud is not None:
            return cloud
        messages = [
            {"role": "system", "content": SYSTEM_VERIFIER},
            {"role": "user", "content": prompt},
        ]
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(2):
            try:
                with self._semaphore:
                    response = self._verify_client().chat(
                        model=self.model,
                        messages=messages,
                        format=_VERIFICATION_SCHEMA,
                        think=False,
                        options={"temperature": 0, "num_predict": 3000, "num_ctx": 8192},
                    )
                content = self._strip_thinking(response["message"]["content"])
                return json.loads(content)
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(f"[Recheck] Attempt 1 failed ({exc}), retrying in 2s…")
                    time.sleep(2)

        raise last_exc

    def label_entities(self, text: str, names: list) -> dict:
        """
        {name.lower(): {"type", "name_is_stated"}} — what each extracted name
        refers to in `text` (processing/legitimacy.py). The small extraction
        model, one short call per chunk. Never raises: on any failure the
        names go unlabelled and the check judges them by shape alone.
        """
        from reasoning.prompts import ENTITY_LABEL_PROMPT, SYSTEM_EXTRACTOR

        names = [n for n in names if n]
        if not names:
            return {}
        prompt = ENTITY_LABEL_PROMPT.format(names="\n".join(f"- {n}" for n in names), text=text)
        try:
            # The names are what is being labelled, so they are kept as
            # written — a person's name among them is masked only when it
            # is a known person (then "[PERSON_1]" is the honest answer).
            data = self._cloud_first("label_entities", SYSTEM_EXTRACTOR, prompt, _ENTITY_LABEL_SCHEMA,
                                     40 + 30 * len(names), keep=names)
            if data is None:
                with self._semaphore:
                    response = self._extract_client().chat(
                        model=settings.ollama_extract_model,
                        messages=[{"role": "system", "content": SYSTEM_EXTRACTOR},
                                  {"role": "user", "content": prompt}],
                        format=_ENTITY_LABEL_SCHEMA, think=False,
                        options={"temperature": 0, "num_predict": 40 + 30 * len(names)},
                    )
                data = json.loads(response["message"]["content"])
            out = {}
            for lab in data.get("labels") or []:
                key = (lab.get("name") or "").strip().lower()
                if key and lab.get("entity_type") in ENTITY_TYPES:
                    out[key] = {"type": lab["entity_type"], "name_is_stated": lab.get("name_is_stated")}
            return out
        except Exception as exc:
            logger.warning(f"[Label] entity labelling failed ({exc}); names left unlabelled")
            return {}

    def judge_entity(self, name: str, text: str, description: str = "", founders=None) -> dict:
        """
        Second opinion for processing/legitimacy.py: what does `name` refer to
        in `text`? The reasoning model, structured output, same call shape and
        one retry as recheck_record. Returns _ENTITY_JUDGE_SCHEMA's dict.
        Raises on repeated failure — the caller leaves the record for later.
        """
        from reasoning.prompts import ENTITY_JUDGE_PROMPT, SYSTEM_VERIFIER

        prompt = ENTITY_JUDGE_PROMPT.format(
            name=name, text=(text or "")[:2000], description=description or "—",
            founders=", ".join(founders or []) or "—")
        cloud = self._cloud_first("judge_entity", SYSTEM_VERIFIER, prompt, _ENTITY_JUDGE_SCHEMA, 800,
                                  ref=name, known_names=founders or (), keep=[name])
        if cloud is not None:
            return cloud
        messages = [{"role": "system", "content": SYSTEM_VERIFIER}, {"role": "user", "content": prompt}]
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(2):
            try:
                with self._semaphore:
                    response = self._verify_client().chat(
                        model=self.model, messages=messages, format=_ENTITY_JUDGE_SCHEMA, think=False,
                        options={"temperature": 0, "num_predict": 800, "num_ctx": 8192},
                    )
                return json.loads(self._strip_thinking(response["message"]["content"]))
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(f"[JudgeEntity] Attempt 1 failed ({exc}), retrying in 2s…")
                    time.sleep(2)
        raise last_exc

    def _structured(self, prompt: str, schema: dict, num_predict: int, tag: str,
                    task: Optional[str] = None, ref: Optional[str] = None, keep=(),
                    strip: Optional[dict] = None) -> dict:
        """One reasoning-model call with structured output, one retry — the
        shape judge_entity uses. Raises on repeated failure.

        `task` names it for reasoning/cloud_llm.py: when (and only when) that
        task is approved and switched on for the cloud model, it goes there
        first; any cloud failure falls back to the local model here."""
        from reasoning.prompts import SYSTEM_USE_CASE

        cloud = self._cloud_first(task, SYSTEM_USE_CASE, prompt, schema, num_predict, ref=ref, keep=keep,
                                  strip=strip)
        if cloud is not None:
            return cloud
        messages = [{"role": "system", "content": SYSTEM_USE_CASE}, {"role": "user", "content": prompt}]
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(2):
            try:
                with self._semaphore:
                    response = self._verify_client().chat(
                        model=self.model, messages=messages, format=schema, think=False,
                        options={"temperature": 0, "num_predict": num_predict, "num_ctx": 8192},
                    )
                return json.loads(self._strip_thinking(response["message"]["content"]))
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(f"[{tag}] Attempt 1 failed ({type(exc).__name__}), retrying in 2s…")
                    time.sleep(2)
        raise last_exc

    def breakdown_use_case(self, text: str, partner: Optional[str] = None, no_partner: bool = False) -> dict:
        """
        Ask HubDrive: a pasted request → needs, rules and private terms
        (processing/use_case.breakdown validates the result). The only model
        call that ever sees the pasted text.
        """
        from config.thesis_loader import get_taxonomy
        from reasoning.prompts import USE_CASE_BREAKDOWN_PROMPT

        tax = get_taxonomy()
        clusters = "\n".join(f"- {ind}: {', '.join(cl or [])}" for ind, cl in tax["tech_clusters"].items())
        prompt = USE_CASE_BREAKDOWN_PROMPT.format(
            industries=", ".join(tax["industries"]), clusters=clusters, text=(text or "")[:6000])
        # G3 (15 Dec 2026): to the company GPT only STRIPPED — the partner,
        # other companies, people and contact details become placeholders
        # inside the door (reasoning/strip_private.py), and only when the
        # partner is named or someone confirmed there is none.
        # 8000, not 1800 (22 Dec 2026): on the company GPT this limit also covers
        # its thinking. A 5,000-character email used all 2,000 tokens thinking
        # and wrote nothing ("Could not read the request"). Only used tokens cost.
        out = self._structured(prompt, _use_case_breakdown_schema(), 8000, "UseCaseBreakdown",
                               task="breakdown_use_case", strip={"partner": partner, "no_partner": no_partner})
        # Whatever the model answered, everything the stripping found is a
        # private term of this request (for the web-search guard).
        from reasoning import strip_private
        _, _, removed = strip_private.strip(text or "", partner=partner)
        # A placeholder the model copied back ("PARTNER", "[COMPANY_2]") is not
        # a term: as a guard word it blocked every text saying "partner".
        terms = [t for t in (out.get("private_terms") or []) if isinstance(t, str)
                 and not strip_private.PLACEHOLDER.fullmatch(t.strip())]
        out["private_terms"] = list(dict.fromkeys(terms + [r for r in removed if r and not r.startswith("[")]))[:40]
        return out

    def judge_fit_batch(self, title: str, summary: str, startups: list) -> dict:
        """
        Ask HubDrive: how well do these few startups fit one need? `startups`
        are [{"n", "name", "text"}]; the answer refers back by n.
        """
        from reasoning.prompts import USE_CASE_FIT_PROMPT

        listing = "\n\n".join(f"[{s['n']}] {s['name']}\n{s['text']}" for s in startups)
        prompt = USE_CASE_FIT_PROMPT.format(title=title, summary=summary, startups=listing)
        return self._structured(prompt, _USE_CASE_FIT_SCHEMA, 420 * max(1, len(startups)), "UseCaseFit",
                                task="judge_fit", keep=[s["name"] for s in startups if s.get("name")])

    def write_search_queries(self, title: str, summary: str, keywords: list, region: str) -> list:
        """
        Ask HubDrive U2: web search queries for one need, written ONLY from
        the need's title, summary and keywords — never the pasted text.
        processing/query_guard checks every query before it can be sent.
        """
        from reasoning.prompts import USE_CASE_QUERIES_PROMPT

        region_text = {"DACH": "Germany, Austria, Switzerland", "EU": "Europe"}.get(region, "any country")
        prompt = USE_CASE_QUERIES_PROMPT.format(title=title, summary=summary,
                                                keywords=", ".join(keywords or []), region=region_text)
        out = self._structured(prompt, _USE_CASE_QUERIES_SCHEMA, 400, "UseCaseQueries",
                               task="write_search_queries")
        return [q for q in (out.get("queries") or []) if isinstance(q, str)][:5]

    def web_verify_record(self, prompt: str, known_names=(), keep=()) -> dict:
        """
        Phase W: like recheck_record, but fed live web-search snippets
        instead of a stored source_excerpt, and the model IS allowed to
        propose a corrected value per finding (it has independent ground
        truth to draw from — recheck_record's source text does not).

        Runs on the 14B reasoning model via _web_verify_client() (300s
        timeout — its own dedicated client, longer than the plain
        recheck's 180s, since this prompt embeds several full search-result
        snippets and measurably runs longer; see that method's docstring).
        One retry with backoff on failure, mirroring classify_startup — a
        single slow/transient call shouldn't lose the whole batch record.

        Returns {"identity_match": bool, "summary": str, "findings": [...]}.
        Raises on repeated failure — the caller (processing/web_verifier.py)
        decides how to handle an unreachable/failing Ollama.
        """
        from reasoning.prompts import SYSTEM_WEB_VERIFIER

        cloud = self._cloud_first("web_verify_record", SYSTEM_WEB_VERIFIER, prompt, _WEB_VERIFICATION_SCHEMA,
                                  3000, known_names=known_names, keep=keep)
        if cloud is not None:
            return cloud
        messages = [
            {"role": "system", "content": SYSTEM_WEB_VERIFIER},
            {"role": "user", "content": prompt},
        ]
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(2):
            try:
                with self._semaphore:
                    response = self._web_verify_client().chat(
                        model=self.model,
                        messages=messages,
                        format=_WEB_VERIFICATION_SCHEMA,
                        think=False,
                        options={"temperature": 0, "num_predict": 3000, "num_ctx": 8192},
                    )
                content = self._strip_thinking(response["message"]["content"])
                return json.loads(content)
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(f"[WebVerify] Attempt 1 failed ({exc}), retrying in 2s…")
                    time.sleep(2)

        raise last_exc

    def classify_startup(self, name: str, one_liner: str, description: str) -> dict:
        """
        Phase V-2: classify a startup into config/taxonomy.yaml's controlled
        industry + tech_cluster — never free text. The schema's enum lists are
        built fresh from the taxonomy on every call (hot-reloaded config), so
        editing taxonomy.yaml takes effect on the next classification without
        a restart.

        Runs on the small 7B extraction model (settings.ollama_extract_model),
        not the 14B reasoning model — this is a cheap categorical pick, not
        deep reasoning, and it runs once per startup at ingest plus across the
        whole reclassify backlog, so cost matters.

        Returns {"industry": str|None, "tech_cluster": str|None,
        "business_model": str|None}. tech_cluster is nulled (not the model's
        raw pick) if it doesn't actually belong under the chosen industry —
        a deterministic Python cross-check, since JSON-schema enums alone
        can't express "cluster must belong to industry" as a hard grammar
        constraint. industry stays set either way; losing tech_cluster to an
        inconsistent pick is the same correct-and-less-over-wrong-and-more
        tradeoff as H-1 grounding. business_model (Phase Q1, 29 Jul) is the
        owner's stated scouting priority (B2B > B2C) — classified in this
        SAME call, no extra Ollama round-trip.

        Raises on failure — the caller (ingest path / processing/reclassifier.py)
        decides how to handle an unreachable/failing Ollama.
        """
        from config.thesis_loader import get_taxonomy
        from reasoning.prompts import SYSTEM_CLASSIFIER, CLASSIFICATION_PROMPT

        tax = get_taxonomy()
        industries = tax["industries"]
        all_clusters = tax["all_clusters"]
        if not industries or not all_clusters:
            return {"industry": None, "tech_cluster": None, "business_model": None}

        schema = {
            "type": "object",
            "properties": {
                "industry":       {"type": "string", "enum": industries},
                "tech_cluster":   {"type": "string", "enum": all_clusters},
                "business_model": {"type": "string", "enum": ["B2B", "B2C", "B2B2C", "Unclear"]},
            },
            "required": ["industry", "tech_cluster", "business_model"],
        }
        taxonomy_text = "\n".join(
            f"- {industry}: " + ", ".join(clusters)
            for industry, clusters in tax["tech_clusters"].items()
        )
        prompt = CLASSIFICATION_PROMPT.format(
            name=name, one_liner=one_liner or "", description=description or "",
            taxonomy=taxonomy_text,
        )
        messages = [
            {"role": "system", "content": SYSTEM_CLASSIFIER},
            {"role": "user", "content": prompt},
        ]
        cloud = self._cloud_first("classify_startup", SYSTEM_CLASSIFIER, prompt, schema, 250, ref=name, keep=[name])
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(2):
            try:
                if cloud is not None:
                    data, cloud = cloud, None      # same cluster-belongs-to-industry check below
                else:
                    with self._semaphore:
                        response = self._classify_client().chat(
                            model=settings.ollama_extract_model,
                            messages=messages,
                            format=schema,
                            options={"temperature": 0, "num_predict": 250},
                        )
                    data = json.loads(response["message"]["content"])
                industry = data.get("industry")
                cluster = data.get("tech_cluster")
                business_model = data.get("business_model")
                if cluster and tax["cluster_to_industry"].get(cluster) != industry:
                    cluster = None
                return {"industry": industry, "tech_cluster": cluster, "business_model": business_model}
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(f"[Classify] Attempt 1 failed ({exc}), retrying in 2s…")
                    time.sleep(2)

        raise last_exc

    def decide_site_strategy(self, url: str, signals: dict, deterministic: dict, own_pattern: str) -> list:
        """
        Phase R-3: ask the small model to confirm or correct the deterministic
        page-shape verdict (Phase R-1) for one already-probed page, given only
        its STRUCTURAL SIGNALS — never raw HTML, never a second fetch. Cheap
        enough to cache indefinitely per (domain, url_pattern): this call
        happens once per source pattern, not once per crawl.

        `signals` / `deterministic` are StructuralSignals.to_dict() /
        PageStrategy.to_dict() for the SAME probe (see
        ingestion/site_inspector.py, ingestion/strategy.py). `own_pattern` is
        the normalized url_pattern this specific page represents (see
        processing/site_profile_store.py::normalize_path_pattern).

        expected_entity_count is deliberately never asked for — the model
        must never invent a count (the H-1 grounding lesson applied one layer
        up). Counts stay purely structural, recomputed fresh per page per
        crawl by the caller, never from this call's output.

        Returns a list of 1-3 profile dicts (see the schema below); the
        first always describes `own_pattern` itself, and an optional second
        may describe a detail_link_pattern this page links to — how "one
        call per source" survives a domain whose listing and detail pages
        need different handling.

        Raises on repeated failure — the caller
        (processing/site_profile_store.py) always has the deterministic
        strategy as a safe, non-LLM fallback and decides whether to use it;
        this call is an adjudication, never a requirement.

        Runs on the 14B REASONING model (see _site_strategy_client's
        docstring for why: this is a genuine judgment task the 7B extraction
        model demonstrably fails at, confirmed live on real pages).
        """
        from ingestion.strategy import PAGE_SHAPES, TEXT_MODES, CHUNK_MODES
        from reasoning.prompts import SYSTEM_SITE_STRATEGIST, SITE_STRATEGY_PROMPT

        schema = {
            "type": "object",
            "properties": {
                "profiles": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 3,
                    "items": {
                        "type": "object",
                        "properties": {
                            "url_pattern":             {"type": "string"},
                            "page_shape":              {"type": "string", "enum": list(PAGE_SHAPES)},
                            "text_extraction":         {"type": "string", "enum": list(TEXT_MODES)},
                            "chunking":                {"type": "string", "enum": list(CHUNK_MODES)},
                            "needs_render":            {"type": "boolean"},
                            "paginate":                {"type": "boolean"},
                            "follow_detail_links":     {"type": "boolean"},
                            "bypass_candidate_filter": {"type": "boolean"},
                            "confidence":              {"type": "string", "enum": ["high", "medium", "low"]},
                            "reason":                  {"type": "string"},
                        },
                        "required": [
                            "url_pattern", "page_shape", "text_extraction", "chunking",
                            "needs_render", "paginate", "follow_detail_links",
                            "bypass_candidate_filter", "confidence", "reason",
                        ],
                    },
                },
            },
            "required": ["profiles"],
        }

        prompt = SITE_STRATEGY_PROMPT.format(**_site_strategy_context(url, signals, deterministic, own_pattern))
        cloud = self._cloud_first("site_strategy", SYSTEM_SITE_STRATEGIST, prompt, schema, 1500, ref=url)
        if cloud is not None and cloud.get("profiles"):
            return cloud["profiles"]
        messages = [
            {"role": "system", "content": SYSTEM_SITE_STRATEGIST},
            {"role": "user", "content": prompt},
        ]
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(2):
            try:
                with self._semaphore:
                    response = self._site_strategy_client().chat(
                        model=self.model,
                        messages=messages,
                        format=schema,
                        think=False,
                        # num_predict generous like recheck_record's, not classify_startup's
                        # 250: Qwen3's <think> block can run several hundred tokens before
                        # the model reaches the actual JSON, and a tight cap here was the
                        # documented cause of empty/truncated output on other 14B calls.
                        options={"temperature": 0, "num_predict": 1500, "num_ctx": 8192},
                    )
                content = self._strip_thinking(response["message"]["content"])
                data = json.loads(content)
                profiles = data.get("profiles") or []
                if not profiles:
                    raise ValueError("model returned an empty profiles array")
                return profiles
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(f"[SiteStrategy] Attempt 1 failed ({exc}), retrying in 2s…")
                    time.sleep(2)

        raise last_exc

    def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 1500,
        num_ctx: int = 8192,
        task: Optional[str] = None,
        ref: Optional[str] = None,
    ) -> str:
        """
        Single-turn generation. No conversation history.
        Returns clean text with <think> blocks stripped.

        `task` (a public task of reasoning/cloud_llm.py) lets the cloud model
        answer when that task is switched on; untagged calls stay local.
        """
        cloud = self._cloud_first(task, system or "", prompt, None, max_tokens, ref=ref)
        if cloud is not None:
            return cloud
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        with self._semaphore:
            try:
                response = self._client().chat(
                    model=self.model,
                    messages=messages,
                    think=False,
                    options={
                        "temperature": temperature,
                        "num_ctx": num_ctx,
                        "num_predict": max_tokens,
                    },
                )
                content: str = response["message"]["content"]
                return self._strip_thinking(content)

            except httpx.TimeoutException:
                logger.error("[Qwen] Timeout after 120 seconds")
                raise

            except Exception as exc:
                logger.error(f"[Qwen] Generation failed: {exc}")
                raise

    def analyze_startup(self, startup: Dict) -> str:
        """Generate investment analysis for a single startup."""
        from reasoning.prompts import STARTUP_ANALYSIS_PROMPT, SYSTEM_VC_ANALYST

        prompt = STARTUP_ANALYSIS_PROMPT.format(
            name=startup.get("name", ""),
            industry=startup.get("industry", ""),
            description=startup.get("description", "")[:500],
            city=startup.get("city", ""),
            country=startup.get("country", ""),
            funding_stage=startup.get("funding_stage", ""),
            website=startup.get("website", ""),
        )
        return self.generate(prompt, system=SYSTEM_VC_ANALYST, temperature=0.1, task="analyze_startup",
                             ref=str(startup.get("name") or "")[:80])

    def synthesize_scout_results(self, query: str, startups: List[Dict]) -> str:
        """
        Create an investor-grade report from a list of matched startups.
        Sends ONLY the top-15 to stay well within context.
        """
        from reasoning.prompts import SCOUT_SYNTHESIS_PROMPT, SYSTEM_VC_ANALYST

        top = startups[:15]
        startup_list = "\n\n".join(
            f"**{s.get('name', 'Unknown')}** "
            f"({s.get('city', '')}, {s.get('country', '')} | {s.get('funding_stage', 'Stage unknown')})\n"
            f"Industry: {s.get('industry', '')}\n"
            f"Description: {str(s.get('description', ''))[:250]}"
            for s in top
        )

        prompt = SCOUT_SYNTHESIS_PROMPT.format(
            query=query,
            count=len(startups),
            startup_list=startup_list,
        )
        return self.generate(prompt, system=SYSTEM_VC_ANALYST, temperature=0.2, max_tokens=1200,
                             task="scout_summary")

    def compare_startups(self, target: Dict, similar: List[Dict]) -> str:
        """
        Phase P-4: a focused head-to-head verdict over a small group of
        startups doing basically the same thing as `target` — "which is the
        stronger candidate to suggest, and why." Distinct from
        synthesize_scout_results (that's a broad search-result summary, not
        a comparison). Reuses the same generate() primitive + persona.
        """
        from reasoning.prompts import COMPARISON_PROMPT, SYSTEM_VC_ANALYST

        def _fmt(s: Dict) -> str:
            return (
                f"**{s.get('name', 'Unknown')}** ({s.get('city', '')}, {s.get('country', '')})\n"
                f"Industry: {s.get('industry', '')} / {s.get('tech_cluster', '')}\n"
                f"Stage: {s.get('funding_stage', 'unknown')} | Employees: {s.get('employee_count', 'unknown')}\n"
                f"Score: {s.get('enrichment_score', 'n/a')} ({s.get('score_tier', 'unscored')}) | "
                f"Verification: {s.get('verification_status', 'unverified')}\n"
                f"Description: {str(s.get('description') or s.get('short_description') or '')[:250]}"
            )

        prompt = COMPARISON_PROMPT.format(
            count=len(similar),
            target=_fmt(target),
            similar_list="\n\n".join(_fmt(s) for s in similar),
        )
        # max_tokens=800 (first attempt, 29 Jul) silently produced an EMPTY
        # verdict live — no exception, just "". Same bug class already
        # documented on recheck_record/extract_startups: Qwen3's <think>
        # reasoning alone can run several hundred tokens, and a tight cap
        # exhausts the whole budget before the model ever reaches the actual
        # answer. Bumped to 2000 to match that established lesson.
        return self.generate(prompt, system=SYSTEM_VC_ANALYST, temperature=0.2, max_tokens=2000,
                             task="compare_startups")

    def generate_sector_report(self, sector: str, startups: List[Dict]) -> str:
        """Generate a full sector intelligence report."""
        from reasoning.prompts import SECTOR_REPORT_PROMPT, SYSTEM_VC_ANALYST

        startup_list = "\n".join(
            f"- {s.get('name', 'Unknown')} ({s.get('country', '')}): "
            f"{str(s.get('description', ''))[:100]}"
            for s in startups[:25]
        )
        prompt = SECTOR_REPORT_PROMPT.format(
            sector=sector,
            count=len(startups),
            startup_list=startup_list,
        )
        return self.generate(prompt, system=SYSTEM_VC_ANALYST, temperature=0.2, max_tokens=1500,
                             task="sector_report")

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _strip_thinking(text: str) -> str:
        """Remove Qwen3 <think>…</think> blocks from output."""
        if "<think>" in text and "</think>" in text:
            return text.split("</think>", 1)[-1].strip()
        return text.strip()


qwen_client = QwenClient()
