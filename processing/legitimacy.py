"""
Is it a startup? One judgement per new record, from general signals (27 Oct 2026).

WHY. The 27 Oct newsletter backfill stored 116 records and ~30 were not
startups: labels ("Das Berliner Startup", "Robotik-Startup"), people
("Dr. Vivien Karl"), events ("KI Connect", "CyberChampions Award"), funds
("Project A"), old firms (GEA Group) and founders standing in for an unnamed
company ("Suna Tamboga"). The defence until then — _is_implausible_startup_name
— is a list of names and name patterns, and every new source brings shapes it
has never seen. The owner asked for logic instead of lists.

HOW. assess() adds up independent signals, none of them a name:

  what the extractor says the name IS    entity_type, asked in the same call
  whether the text states it as a name   name_is_stated
  whether it is in the source text       folded match against the excerpt
  person SHAPE                           a title (Dr., Prof.), equal to one of
                                         its own founders, "A B and C D"
  label SHAPE                            starts with a German article, ends in
                                         a category word ("-Startup", "Award")
  too old to be a startup                founded > max_age_years ago, 500+ staff
  for: a website on the company's name   the strongest single signal there is
  for: a funding fact, a stated deed     what a startup story looks like

Verdicts: accept (store as always) · hold (uncertain — a second opinion, then a
free web lookup, then the owner) · reject (clear junk — kept out of the
startups table, listed and restorable). A record whose ONLY doubts say "this
is a person" is held, never rejected: that is usually a real startup whose
name the text did not give, i.e. a lead that needs a rename, not junk.

Nothing here touches the database; storage and the batch scripts act on it.
"""
import json
import logging
import re
from datetime import date, datetime
from typing import Optional

logger = logging.getLogger(__name__)

NON_STARTUP_TYPES = {"investor_or_fund", "event_or_program", "organisation", "media", "description_not_name"}
MODEL_REASONS = {"model_says_" + t for t in NON_STARTUP_TYPES} | {"model_says_established", "model_says_person",
                                                                 "name_not_stated"}
# A name SHAPED like a label or a person. The 14B judge answers "is this text
# about a startup?", so it waves these through ("Robotik-Startup", "Peter Götz
# und Daniel Ziegler" — measured 27 Oct); it may not clear them on its own.
PERSON_SHAPES = {"person_title", "is_own_founder", "two_people"}
SHAPE_REASONS = PERSON_SHAPES | {"starts_with_article", "ends_in_description_not_name", "bare_topic_tag"}
PERSON_REASONS = {"model_says_person", "name_not_stated", "person_title", "is_own_founder", "two_people"}
EXCERPT_CUT = 1990          # qwen_client stores text[:2000] as the excerpt
_LEGAL = re.compile(r"\s+(gmbh|ag|se|ug|kg|kgaa|inc|ltd|llc|plc|sa|sas|bv|ab|oy)\.?$", re.I)


def _fold(s) -> str:
    from processing.startup_search import fold
    return fold(s)


def _bare(name: str) -> str:
    return _LEGAL.sub("", (name or "").strip())


def _words(name: str) -> list:
    """Name words, split on spaces AND hyphens ("Robotik-Startup" → robotik, startup)."""
    return [w for w in re.split(r"[\s\-–/]+", _fold(_bare(name))) if w]


def website_matches_name(name: str, website: Optional[str]) -> bool:
    """The record's own domain spells its name: polysense.io for Polysense."""
    from rapidfuzz import fuzz
    from processing.auto_merge import real_domain

    dom = real_domain(website)
    if not dom:
        return False
    label = _fold(dom.split(".")[0]).replace(" ", "")
    flat = "".join(_words(name))
    if len(label) < 3 or len(flat) < 3:
        return False
    return label == flat or (min(len(label), len(flat)) >= 4 and (label in flat or flat in label)) \
        or fuzz.ratio(label, flat) >= 85


def _in_text(name: str, text: str) -> bool:
    n, t = _fold(_bare(name)), _fold(text)
    return bool(n) and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", t) is not None


def assess(record: dict, excerpt: Optional[str] = None, cfg: Optional[dict] = None) -> dict:
    """
    {"verdict": "accept"|"hold"|"reject", "score": int, "reasons": [{signal, weight, detail}],
     "kind": the likely entity type}. `record` is the extracted dict (with its
    `_entity`, `_source_excerpt`) or a plain dict of a stored row.
    """
    if cfg is None:
        from config.tuning_loader import get_legitimacy_config
        cfg = get_legitimacy_config()
    name = (record.get("name") or "").strip()
    ent = record.get("_entity") or {}
    etype = ent.get("type")
    text = excerpt if excerpt is not None else record.get("_source_excerpt")
    reasons = []

    def add(signal, weight, detail=""):
        reasons.append({"signal": signal, "weight": weight, "detail": detail})

    # ── What the extractor says it is ────────────────────────────────────
    # -3, not -4: the model alone can hold a name, never keep it out — a
    # second, independent signal must agree (the 14B called the real startup
    # Lightscale AI an "event" with high confidence, 27 Oct 2026).
    if etype in NON_STARTUP_TYPES:
        add("model_says_" + etype, -3, f"the extractor called it {etype.replace('_', ' ')}")
    elif etype == "established_company":
        add("model_says_established", -2, "the extractor called it an established company")
    elif etype == "person":
        add("model_says_person", -2, "the extractor called it a person")
    if ent.get("name_is_stated") is False:
        add("name_not_stated", -2, "the text does not give this as the company's name")

    # ── Is the name in its own source text? ──────────────────────────────
    # Measured on the full chunk at extraction (_entity.name_in_text); for an
    # older record only its stored excerpt, which is cut at 2,000 characters —
    # so a cut excerpt that lacks the name proves nothing.
    in_text = ent.get("name_in_text")
    if in_text is None and text and len(text) < EXCERPT_CUT and len(_bare(name)) >= 3:
        in_text = _in_text(name, text)
    if in_text is False:
        add("name_not_in_text", -2, "the name does not appear in the source text")

    # ── Shape: a person ──────────────────────────────────────────────────
    words = _words(name)
    raw_tokens = re.split(r"\s+", name.strip())
    titles = {t.lower().strip(".") for t in cfg.get("person_titles") or []}
    if raw_tokens and raw_tokens[0].lower().rstrip(".") in titles and len(raw_tokens) >= 2:
        add("person_title", -2, f"starts with the title '{raw_tokens[0]}'")
    founders = [f for f in (record.get("founders") or []) if isinstance(f, str)]
    if any(_fold(f) == _fold(name) for f in founders):
        add("is_own_founder", -2, "the name is one of its own founders")
    if re.fullmatch(r"[A-ZÄÖÜ][\w.'-]+(?: [A-ZÄÖÜ][\w.'-]+)+ (?:and|und|&) [A-ZÄÖÜ][\w.'-]+(?: [A-ZÄÖÜ][\w.'-]+)+", name):
        add("two_people", -2, "two full names joined by and/und")

    # ── Shape: a label or an institution ─────────────────────────────────
    articles = {a.lower() for a in cfg.get("articles") or []}
    if raw_tokens and raw_tokens[0].lower() in articles and len(raw_tokens) >= 2:
        add("starts_with_article", -2, f"starts with '{raw_tokens[0]}' — a description, not a brand")
    cats = cfg.get("category_words") or {}
    last = words[-1] if words else ""
    last_two = " ".join(words[-2:]) if len(words) >= 2 else ""
    for kind, vocab in cats.items():
        vocab = {_fold(v) for v in vocab or []}
        if last in vocab or last_two in vocab:
            strong = kind == "description_not_name"
            add("ends_in_" + kind, -3 if strong else -1, f"ends in '{last_two if last_two in vocab else last}'")
            break

    # ── Nothing said about it ────────────────────────────────────────────
    # A company in a story comes with something it does. A topic tag on a
    # news site whose text says nothing about the name is a keyword — a city
    # ("Dortmund"), a sector ("HealthTech"), a person ("Thomas Müller"), a
    # column ("Startup der Woche"): 24 Nov 2026, all from
    # deutsche-startups.de/tag/… links. Real companies arrive the same way
    # (cylib, Tekkr, Omnilex), but always with a description from the text.
    said = any((record.get(k) or "").strip() for k in ("one_liner", "short_description", "description"))
    # No description alone is NOT a signal: logo grids and founder-named
    # leads have none either, and it would tip a lone model doubt into a
    # rejection (measured on tests/test_legitimacy.py, 24 Nov 2026).
    if record.get("_link_is_topic_page") and not said:
        add("bare_topic_tag", -4, "only linked as a topic tag on a news site, and nothing is said about it")

    # ── Too old to be a startup ──────────────────────────────────────────
    year = record.get("founded_year")
    if isinstance(year, int) and year and year < date.today().year - int(cfg.get("max_age_years", 7)):
        add("too_old", -2, f"founded {year}")
    if (record.get("employee_count") or "") == "500+":
        add("large_headcount", -1, "500+ employees")

    # ── For ──────────────────────────────────────────────────────────────
    if website_matches_name(name, record.get("website")):
        add("own_website", +2, f"website {record.get('website')} spells the name")
    if record.get("funding_stage") or record.get("funding_amount"):
        add("funding_fact", +1, "a funding round is stated")

    score = sum(r["weight"] for r in reasons)
    negatives = {r["signal"] for r in reasons if r["weight"] < 0}
    if score <= int(cfg.get("reject_at", -4)):
        verdict = "reject"
    elif score <= int(cfg.get("hold_at", -2)):
        verdict = "hold"
    else:
        verdict = "accept"
    if verdict == "reject" and negatives and negatives <= PERSON_REASONS:
        verdict = "hold"            # a founder standing in for an unnamed startup: a lead
    if verdict == "accept" and (etype in NON_STARTUP_TYPES or negatives & SHAPE_REASONS):
        verdict = "hold"            # events have websites, labels come with funding: a second look, always
    if verdict == "accept" and "too_old" in negatives:
        verdict = "hold"            # the year decides (owner, 22 Dec 2026) — once check_one has proven it
    if verdict == "reject" and negatives & PERSON_SHAPES:
        verdict = "hold"            # a person in the name field is usually an unnamed startup: a lead
    if verdict == "reject" and not (negatives - MODEL_REASONS):
        verdict = "hold"            # only the model doubts it: one signal is not enough
    if verdict == "reject" and etype != "established_company" and "large_headcount" not in negatives \
            and score - sum(r["weight"] for r in reasons if r["signal"] == "too_old") \
            > int(cfg.get("reject_at", -4)):
        verdict = "hold"            # only the year tipped it, and here it is extracted, not proven
    kind = etype or ("person" if negatives & PERSON_REASONS else None)
    for r in reasons:
        if r["signal"].startswith("ends_in_") and not etype:
            kind = r["signal"][len("ends_in_"):]
    return {"verdict": verdict, "score": score, "reasons": reasons, "kind": kind or "startup"}


def summary(result: dict) -> str:
    """'reject (-7): the extractor called it description not name; ends in "startup"'"""
    why = "; ".join(r["detail"] for r in result["reasons"] if r["weight"] < 0) or "no doubts"
    return f"{result.get('verdict', 'reject')} ({result.get('score')}): {why}"


# ── Acting on a verdict (called from processing/storage.py and the routes) ───

def _cfg() -> dict:
    from config.tuning_loader import get_legitimacy_config
    return get_legitimacy_config()


def enforcing() -> bool:
    c = _cfg()
    return bool(c.get("enabled", True)) and c.get("mode") == "enforce"


def judge_new(startup: dict) -> Optional[dict]:
    """assess() for a name about to become a NEW record, or None when the check
    is off or a person already said "keep it" (Restore). Never raises."""
    c = _cfg()
    if not c.get("enabled", True) or startup.get("_legitimacy_override"):
        return None
    try:
        return assess(startup, startup.get("_source_excerpt"), c)
    except Exception as exc:
        logger.warning(f"[Legitimacy] could not judge {startup.get('name')!r}: {exc}")
        return None


def record_rejection(db, startup: dict, result: dict, *, source=None, source_url=None,
                     source_name=None) -> str:
    """Keep a rejected name in rejected_candidates (one row per name; a repeat
    sighting bumps seen_count). Returns its id. Commits."""
    from database.models import RejectedCandidate
    from processing.deduplicator import normalize_company_name

    name = (startup.get("name") or "").strip()
    norm = normalize_company_name(name) or name.lower()
    now = datetime.utcnow()
    row = (db.query(RejectedCandidate)
           .filter(RejectedCandidate.normalized_name == norm, RejectedCandidate.status == "rejected").first())
    data = {k: v for k, v in startup.items() if k not in ("_source_excerpt",)}
    if row is None:
        row = RejectedCandidate(normalized_name=norm, name=name, first_seen=now, seen_count=0)
        db.add(row)
    row.kind, row.score, row.reasons = result.get("kind"), result.get("score"), result.get("reasons")
    row.data = json.loads(json.dumps(data, default=str))
    row.source_excerpt = startup.get("_source_excerpt") or row.source_excerpt
    row.source, row.source_url, row.source_name = source, source_url, source_name
    row.seen_count = (row.seen_count or 0) + 1
    row.last_seen = now
    db.commit()
    logger.info(f"[Legitimacy] kept out {name!r} — {summary(result)}")
    return str(row.id)


SPOT_CHECK_SOURCES = ("newsletter", "rss")


def needs_spot_check(result: dict, source: Optional[str]) -> bool:
    """An accepted name from article text with nothing behind it — no website
    of its own, no funding round. The 7B labeller calls events and funds
    "startup" too often (KI Connect, Project A), so these get the overnight
    second opinion. Logo grids are left alone: a bare name list gives the
    model nothing to judge, and their names are curated by the page."""
    if result.get("verdict") != "accept" or (source or "") not in SPOT_CHECK_SOURCES:
        return False
    signals = {r["signal"] for r in result.get("reasons") or []}
    return not signals & {"own_website", "funding_fact"}


def open_check(db, row, result: dict, *, spot_check: bool = False) -> None:
    """A held (or spot-checked) record: a legitimacy_check review in status
    "checking" — the overnight check (check_held) settles it or hands it to
    the owner. Does not commit."""
    from database.models import DuplicateReview

    db.add(DuplicateReview(
        review_type="legitimacy_check", master_id=row.id, master_name=row.name,
        incoming_data=None, proposed_changes=None,
        evidence={"legitimacy": result, "spot_check": spot_check,
                  "held_because": "spot check: no website or funding behind the name"
                                  if spot_check else summary(result)},
        risk_level="high", confidence=float(result.get("score") or 0),
        source=row.source, status="checking"))


def restore(db, candidate_id: str) -> dict:
    """Restore a rejected name: stored through upsert_startup like any new
    sighting, with the check skipped. Returns {"id", "status"} or raises
    LookupError."""
    from database.models import RejectedCandidate
    from processing.storage import upsert_startup

    cand = db.query(RejectedCandidate).filter(RejectedCandidate.id == candidate_id).first()
    if cand is None or cand.status != "rejected":
        raise LookupError("not a rejected candidate")
    data = dict(cand.data or {})
    data["_legitimacy_override"] = "restored"
    if cand.source_excerpt:
        data["_source_excerpt"] = cand.source_excerpt
    rid, status = upsert_startup(data, source=cand.source or "restored", source_url=cand.source_url,
                                 provenance={"source_name": cand.source_name} if cand.source_name else None)
    if not rid:
        raise LookupError(f"could not store {cand.name!r} (outside scope or on the block list)")
    cand.status, cand.resolved_at = "restored", datetime.utcnow()
    db.commit()
    return {"id": rid, "status": status, "name": cand.name}


def move_out(db, startup_id: str, *, reasons: Optional[list] = None, kind: Optional[str] = None,
             by: str = "owner") -> Optional[str]:
    """A stored record is not a startup: copy it to rejected_candidates (so it
    can be restored) and remove it from startups (backup kept by
    exclusions.remove_startup). Returns the candidate id, or None if the
    record is gone. Commits."""
    from database.models import Startup
    from processing import exclusions

    row = db.query(Startup).filter(Startup.id == startup_id).first()
    if row is None:
        return None
    # In the shape an extraction has, so Restore can store it like a new sighting.
    data = {"name": row.name, "one_liner": row.short_description, "description": row.description,
            "website": row.website, "sub_industry": row.sub_industry, "country": row.country,
            "city": row.city, "address": row.address, "funding_stage": row.funding_stage,
            "founded_year": row.founded_year, "employee_count": row.employee_count,
            "contact_info": row.contact_info, "tags": list(row.tags or []),
            "founders": (row.raw_data or {}).get("founders") or []}
    first = (row.source_history or [{}])[0] if row.source_history else {}
    result = {"kind": kind or "not_a_startup", "score": None,
              "reasons": reasons or [{"signal": "person_said_not_a_startup", "weight": -9,
                                      "detail": f"marked not a startup by {by}"}]}
    cid = record_rejection(db, {**data, "_source_excerpt": row.source_excerpt}, result,
                           source=row.source, source_url=row.source_url,
                           source_name=first.get("source_name"))
    # Not to the trash: "Kept out" is where it can be restored from.
    exclusions.remove_startup(db, startup_id, block=False, reason=f"Not a startup ({by}) — kept under Rejected",
                              to_trash=False)
    return cid


# ── Overnight: settle the held names (api/main.py, 03:30) ──────────────────

def _web_support(name: str, city: Optional[str]) -> dict:
    """Free search only (SearXNG/DuckDuckGo — never a paid credit). Returns
    {"query", "official": url or None, "results": [...]}: `official` is a
    result on a site that spells the name and is not a directory or news site."""
    from ingestion.web_search import FREE_PROVIDERS, search
    from processing.web_verifier import _is_official_website

    query = f'"{name}" {city or ""} startup'.strip()
    results = search(query, max_results=6, providers=FREE_PROVIDERS)
    official = next((r["url"] for r in results
                     if _is_official_website(r.get("url") or "") and website_matches_name(name, r.get("url"))),
                    None)
    return {"query": query, "official": official,
            "results": [{"title": r.get("title"), "url": r.get("url"), "snippet": (r.get("snippet") or "")[:200]}
                        for r in results[:6]]}


def check_one(db, review) -> str:
    """
    Settle one held record. Returns "accepted" | "rejected" | "asks_owner" | "gone".

      1. The 14B model's second opinion on the record's own source text.
         Clear startup under this name → accepted. Clear non-startup → moved
         to Rejected (restorable).
      2. Still unsure → a free web search: the company's own site under this
         name → accepted.
      3. Otherwise it goes to the owner's Review Inbox ("Is this a startup?"),
         with the model's reading, a better name if the text gives one, and
         the search results. A name is NEVER changed automatically.

    Raises if the model is unreachable (the caller stops the batch). Commits.
    """
    from sqlalchemy.orm.attributes import flag_modified
    from database.models import Startup
    from reasoning.qwen_client import qwen_client

    row = db.query(Startup).filter(Startup.id == review.master_id).first()
    if row is None:
        db.delete(review)
        db.commit()
        return "gone"
    # The founding year decides, but only a proven one: extraction has read
    # other companies' years (Langdock was stored as "founded 2000").
    from processing import founding_year
    if founding_year.too_old(row.founded_year):
        if row.founded_year_status not in ("proven", "manual"):
            found = founding_year.find(founding_year.as_record(row))
            if found:
                founding_year.apply(db, row, found)
        if row.founded_year_status == "proven" and founding_year.too_old(row.founded_year):
            move_out(db, str(row.id), kind="established_company", by="the founding-year rule", reasons=[
                {"signal": "too_old", "weight": -9, "detail": f"founded {row.founded_year} "
                 f"({row.founded_year_source_url}) — older than {founding_year.max_age_years()} years"}])
            return "rejected"
    founders = (row.raw_data or {}).get("founders") or []
    judge = qwen_client.judge_entity(row.name, row.source_excerpt or "",
                                     row.short_description or row.description or "", founders)
    ev = dict(review.evidence or {})
    # when and by which model — so a clear-up doesn't ask the same model again
    # (processing/review_cleanup.py)
    from config import settings
    from reasoning import cloud_llm
    model = (cloud_llm.last_usage().get("model") if cloud_llm.routed("judge_entity") else "") \
        or settings.ollama_reason_model
    ev["judge"] = {**judge, "at": datetime.utcnow().isoformat(timespec="seconds"), "model": model}
    etype, sure = judge.get("entity_type"), judge.get("confidence") == "high"
    better = (judge.get("company_name") or "").strip()
    if better and _fold(better) == _fold(row.name):
        better = ""

    def close(status, outcome):
        review.status, review.resolved_at = status, datetime.utcnow()
        ev["outcome"] = outcome
        review.evidence = ev
        flag_modified(review, "evidence")
        raw = dict(row.raw_data or {})
        raw["_legitimacy"] = {**(raw.get("_legitimacy") or {}), "settled": outcome}
        row.raw_data = raw
        flag_modified(row, "raw_data")
        db.commit()

    spot = bool(ev.get("spot_check"))
    signals = {r["signal"] for r in (ev.get("legitimacy") or {}).get("reasons") or []}
    shaped = signals & SHAPE_REASONS
    # The extractor said "a person" and the second opinion says "a startup":
    # one model against another is not proof — Paul Ripke, a photographer,
    # was accepted that way (19 Nov 2026). It needs its own website (below)
    # or the owner.
    person_doubt = "model_says_person" in signals
    # Owner, 15 Dec 2026: the model alone never confirms a startup — its own
    # website must match the name too (the company GPT called five people in a
    # "logo grid" startups with high confidence).
    if (not shaped and not person_doubt and sure and judge.get("is_startup") and etype == "startup"
            and not better and website_matches_name(row.name, row.website)) or \
            (spot and not (sure and not judge.get("is_startup"))):
        close("approved", "accepted by the second opinion" if not spot else "spot check passed")
        return "accepted"
    if spot:
        pass                        # one model's doubt about an accepted name: the owner decides
    elif shaped & PERSON_SHAPES:
        pass                        # a person's name: usually a startup the text didn't name — the owner renames
    elif sure and not judge.get("is_startup") and etype in NON_STARTUP_TYPES | {"established_company"}:
        reasons = list((ev.get("legitimacy") or {}).get("reasons") or [])
        reasons.append({"signal": "second_opinion", "weight": -4,
                        "detail": f"second opinion: {etype.replace('_', ' ')} — {judge.get('reason', '')}"[:300]})
        move_out(db, str(row.id), reasons=reasons, kind=etype, by="the overnight check")
        return "rejected"

    web = _web_support(better or row.name, row.city)
    ev["web"] = web
    if web["official"] and not better and etype not in NON_STARTUP_TYPES and not spot and not shaped:
        close("approved", f"accepted: its own website {web['official']}")
        return "accepted"

    if better:
        ev["suggested_name"] = better
    review.status = "pending"
    review.evidence = ev
    flag_modified(review, "evidence")
    review.llm_explanation = (                                  # also keeps review_explainer off it
        f"Second opinion: {etype.replace('_', ' ') if etype else 'unclear'} ({judge.get('confidence')}). "
        f"{judge.get('reason') or ''}" + (f" The text calls the company {better!r}." if better else ""))[:2000]
    db.commit()
    return "asks_owner"


async def check_held(limit: int = 40) -> dict:
    """Nightly: settle up to `limit` held records, one at a time under the GPU
    mutex (never fights ingestion). Stops the batch if the model is down."""
    import asyncio
    from database.connection import SessionLocal
    from database.models import DuplicateReview
    from processing.scout_controller import scout_controller
    from processing.gpu_lock import gpu_for

    db = SessionLocal()
    counts = {"accepted": 0, "rejected": 0, "asks_owner": 0, "gone": 0, "failed": 0}
    try:
        held = (db.query(DuplicateReview)
                .filter(DuplicateReview.review_type == "legitimacy_check", DuplicateReview.status == "checking")
                .order_by(DuplicateReview.created_at.asc()).limit(limit).all())
        loop = asyncio.get_event_loop()
        for review in held:
            try:
                async with gpu_for("judge_entity"):
                    outcome = await loop.run_in_executor(None, check_one, db, review)
                counts[outcome] += 1
            except Exception as exc:
                db.rollback()
                counts["failed"] += 1
                logger.warning(f"[Legitimacy] check failed for {review.master_name!r}: {exc} — stopping")
                break
        logger.info(f"[Legitimacy] overnight check: {counts}")
        return counts
    finally:
        db.close()
