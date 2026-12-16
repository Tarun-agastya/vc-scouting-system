"""
One Review Inbox question, settled by the ChatGPT agent
(plans/AGENTIC_INBOX_PLAN.md A3; owner decisions 15 Dec 2026).

    research (tools.py) -> decide (the model) -> CHECK (here) -> act

The model never writes anything. It ends by calling `decide`; this module
checks that decision against the owner's rules and the proof — a quote that
is really on a page the agent opened in this question — and only then acts,
through the same reversible paths a person's click uses:

  duplicate  merge (snapshot + Undo) | different (suppressed) | unsure
  field      set from the startup's own site (History + Undo) | keep stored | unsure
  startup?   confirm | rename to the real company (History + Undo; merges
             into it if it is already stored) | not a startup -> Kept out |
             a person with no company found -> Kept out | unsure

Anything that fails a check becomes "unsure": the question stays for the
owner, with the agent's findings and best guess. Records a person stood up
for (restored, confirmed, interested, in a use case) are never merged away,
renamed or moved out.
"""
import logging
import re
import uuid
from datetime import datetime
from typing import Optional

from processing.inbox_agent.tools import TOOL_DEFS, Toolbox, fold

logger = logging.getLogger(__name__)
BY = "inbox agent"
# a register or company-data site: proof that two names are one company
REGISTERS = {"handelsregister.de", "unternehmensregister.de", "northdata.de", "northdata.com", "zefix.ch",
             "moneyhouse.ch", "firmenbuch.at", "opencorporates.com", "companyhouse.de", "firmenwissen.de",
             "bundesanzeiger.de", "find-and-update.company-information.service.gov.uk"}
# HubDrive's own labels: never written word for word on a website, so the
# proof must support them, not contain them
LABEL_FIELDS = {"tags", "industry", "sub_industry", "tech_cluster", "business_model", "funding_stage"}
NOT_STARTUP_KINDS = ("investor_or_fund", "event_or_program", "organisation", "media", "description_not_name")

SYSTEM = """You are the Review Inbox agent of HubDrive, a startup-scouting database for the
DACH region (Germany, Austria, Switzerland). Each task is ONE open question a person would
otherwise have to settle. Research it with the tools, then call `decide` exactly once.

How to work:
- Start with get_record for the record(s). Then search the web and open pages.
- Prefer the company's own website and its Impressum; for "same company?" questions a
  company register (Handelsregister, North Data, Zefix, Moneyhouse) is also strong proof.
- proof_url must be a page you opened with fetch_page or find_impressum in THIS task, and
  proof_quote must be words copied exactly from that page (short: 3-25 words) that show your
  answer. Without such a page, answer "unsure".
- "high" confidence only when the proof leaves no reasonable doubt. Never guess.
- In findings, list what you found (url + what it says), most useful first — a person reads
  these when you answer "unsure".
- Be economical: a few targeted searches (name + city, name + Impressum, name + GmbH).
- Two records with the SAME name: a page (own site, register, or a news article) that confirms
  the distinctive facts of both (the same product, funding round, investors, founders, city) is
  proof enough to merge.
- Tags and industry are HubDrive's own topic labels. Judge them from what the company does (its
  own site, or the stored description when it has no site). Good tags are short topics
  ("Energy Storage", "Drones"). Leave out hashtags, newsletter or event names ("Weekly Wrap-up",
  "#Munich Startup Festival"), funding words ("Finanzierung"), places, and the company's own
  name. When setting tags, give the full list the record should have."""

_FINDINGS = {"type": "array", "items": {"type": "object", "properties": {
    "url": {"type": "string"}, "says": {"type": "string"}}}}
_COMMON = {"confidence": {"type": "string", "enum": ["high", "medium", "low"]},
           "proof_url": {"type": "string"}, "proof_quote": {"type": "string"},
           "reason": {"type": "string"}, "best_guess": {"type": "string"}, "findings": _FINDINGS}

DECIDE = {
    "possible_duplicate": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["merge", "different", "unsure"]},
        "keeper_id": {"type": "string"}, **_COMMON}},
    "field_update": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["set", "keep_stored", "unsure"]},
        "field": {"type": "string"}, "value": {"type": "string"},
        "website_found": {"type": "string"}, **_COMMON}},
    "legitimacy_check": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["confirm", "rename", "not_a_startup", "person_no_company", "unsure"]},
        "new_name": {"type": "string"}, "website_found": {"type": "string"},
        "kind": {"type": "string", "enum": ["startup", "established_company", "person", *NOT_STARTUP_KINDS]},
        **_COMMON}},
}


# ── Goals ────────────────────────────────────────────────────────────────────

def goal(review, siblings=None) -> str:
    t = review.review_type
    if t == "possible_duplicate":
        return (f"Are these two stored records the SAME company?\n"
                f"Record A: id {review.master_id} ({review.master_name})\n"
                f"Record B: id {review.incoming_id} ({review.incoming_name})\n\n"
                "decide: merge (same company — keeper_id = the record with the better name and data), "
                "different (two different companies), or unsure. A merge needs proof: a page of the "
                "company's own site or a register that shows both names belong to one company (for "
                "identical names: the company's own site matching both records' facts).")
    if t == "field_update":
        # every open proposal for this startup, together: two questions on one
        # field settled one by one overwrite each other (the 12 Aug 2026 clobber)
        changes = "\n".join(f"- {f}: stored {c.get('old')!r}, proposed {c.get('new')!r}"
                            for r in (siblings or [review])
                            for f, c in (r.proposed_changes or {}).items() if isinstance(c, dict))
        return (f"Record id {review.master_id} ({review.master_name}) has an open field question:\n{changes}\n\n"
                "Find the true value on the startup's OWN website or its Impressum. decide: set (field + "
                "the true value — it may be neither of the two), keep_stored (the stored value is right), or "
                "unsure. If the record has no website, first find its official website and give it in "
                "website_found; a value only counts when proven on that company's own site.")
    ev = review.evidence or {}
    j = ev.get("judge") or {}
    hint = f"\nAn earlier check said: {j.get('entity_type')} ({j.get('confidence')}) — {j.get('reason', '')}" if j else ""
    return (f"Is record id {review.master_id} ({review.master_name}) a real startup stored under its own "
            f"name?{hint}\n\ndecide one of:\n"
            "- confirm: it is a startup under this name (proof: its own website naming it; give website_found "
            "if the record has none)\n"
            "- rename: the record is really about a startup with another name (e.g. the stored name is a "
            "founder or a description) — new_name exactly as the company writes it, proof a page that ties "
            "the record (its person or description) to that company\n"
            "- not_a_startup: a fund, event/programme, organisation/hub/university, media, or a description "
            "with no company behind it (kind says which)\n"
            "- person_no_company: the name is a person and, after at least two searches, no company of "
            "theirs can be found. The owner decided this case: such a record goes to Kept out, where it can "
            "be restored — so do NOT answer unsure for a person you could not tie to a company. Here "
            "confidence means how sure you are that the NAME is a person.\n"
            "- unsure: only when you cannot tell what the name is at all")


# ── The run for one question ─────────────────────────────────────────────────

def settle(db, review, *, apply: bool, protected: frozenset = frozenset(), shared: Optional[dict] = None,
           chat=None) -> dict:
    """Research, decide, check, act. Returns {"result": "done"|"left"|"failed",
    "action", "why", "usd"}. `chat` replaces cloud_llm.chat_tools in tests."""
    from config import settings
    from reasoning import cloud_llm
    from database.models import Startup
    from processing.inbox_agent import ledger

    rid = str(review.id)
    ids = [i for i in (review.master_id, review.incoming_id) if i]
    box = Toolbox(db, ids, shared)
    records = {str(i): db.query(Startup).filter(Startup.id == i).first() for i in ids}
    if any(r is None for r in records.values()):
        return {"result": "failed", "action": None, "why": "a record of this question no longer exists", "usd": 0,
                "entry": None}
    names = [r.name for r in records.values() if r and r.name]
    people = [f for r in records.values() for f in _founders(r)]
    sibs = _siblings(db, review)
    decide_def = {"name": "decide", "description": "Your final answer for this question.",
                  "parameters": DECIDE[review.review_type]}
    try:
        out = (chat or cloud_llm.chat_tools)(
            "inbox_agent", SYSTEM, goal(review, sibs), TOOL_DEFS + [decide_def], box.run,
            max_turns=int(settings.agent_max_turns), max_tokens=3000, ref=f"review {rid}", known_names=people, keep=names)
    except cloud_llm.CloudUnavailable as exc:
        return {"result": "failed", "action": None, "why": f"company GPT: {exc}", "usd": 0, "entry": None}
    d = out.get("decision") or {}
    action, why = check(db, review, d, box, records, protected, sibs)
    kind = ledger.KIND_OF.get(action)
    if apply and kind in ledger.STOPPABLE:
        stopped = shared.setdefault("_stopped", ledger.stopped_kinds(db)) if shared is not None \
            else ledger.stopped_kinds(db)
        if kind in stopped:
            action, why = "unsure", (f"paused: people undid too many of ChatGPT's "
                                     f"'{ledger.LABELS[kind]}' actions — the owner can turn it back on")
    entry = {"at": datetime.utcnow().isoformat(timespec="seconds"), "model": out.get("model"),
             "decision": {k: d.get(k) for k in ("action", "confidence", "keeper_id", "field", "value", "new_name",
                                                "website_found", "kind", "proof_url", "proof_quote", "reason",
                                                "best_guess") if d.get(k) not in (None, "")},
             "findings": (d.get("findings") or [])[:6], "steps": out.get("steps") or [],
             "checked": action, "why": why, "usd": round(out.get("usd") or 0, 4), "applied": False}
    result = "left"
    trail = ledger.new_trail()
    master = records.get(str(review.master_id))
    who = (master.id if master else None, master.name if master else review.master_name)
    if action != "unsure" and apply:
        try:
            act(db, review, action, d, records, box, sibs, trail)
            entry["applied"] = True
            result = "done"
            ledger.record(db, uuid.UUID(rid), who[0], who[1], action, d, trail, entry["usd"])
        except SameAsStored as exc:
            db.rollback()
            asked = _ask_as_pair(db, review.master_id, exc.other.id, exc, d.get("proof_url"))
            entry["why"] = f"{exc}: the two look like one company" + (" — asked as a duplicate" if asked else "")
            action, result = "unsure", "left"
        except Exception as exc:
            db.rollback()
            logger.warning(f"[InboxAgent] {action} failed on review {rid}: {type(exc).__name__}: {exc}")
            entry["why"] = f"could not {action}: {type(exc).__name__}"
            if any(trail.get(k) for k in ("fields", "snapshot_id", "candidate_id")):
                # part of it was already written: listed, so it can be undone
                trail["summary"] = f"partly done before an error: {trail.get('summary') or action}"
                try:
                    ledger.record(db, uuid.UUID(rid), who[0], who[1], action, d, trail, entry["usd"])
                except Exception:
                    db.rollback()
            action, result = "unsure", "left"
    elif action != "unsure":
        result = "done"                       # report mode: it WOULD settle this one
    if apply:
        _remember(db, review, entry, leave=(action == "unsure"))
    return {"result": result, "action": action, "why": entry["why"], "usd": entry["usd"], "entry": entry}


# ── The check: the owner's rules and the proof ───────────────────────────────

def _host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url or "").netloc or "").lower().split(":")[0]


def _same_site(url: str, website: Optional[str]) -> bool:
    from processing.auto_merge import real_domain, site_key
    a, b = site_key(real_domain(url)), site_key(real_domain(website or ""))
    return bool(a and b and a == b)


def _official(url: str) -> bool:
    from processing.web_verifier import _is_official_website
    try:
        return bool(_is_official_website(url))
    except Exception:
        return False


def _register(url: str) -> bool:
    h = _host(url)
    return any(h == r or h.endswith("." + r) for r in REGISTERS)


_LEGAL = re.compile(r"[\s,]+(gmbh|ag|se|ug|kg|kgaa|gbr|inc|ltd|llc|plc|sa|sas|bv|ab|oy|og)\.?(\s*&\s*co\.?\s*kg)?$", re.I)


def _on_page(box: Toolbox, url: str, text: str) -> bool:
    """`text` (a name or value) is on that opened page; a company name also
    counts without its legal form ("autarkize GmbH" on a page saying "autarkize")."""
    page = fold(box.fetched.get(url) or "")
    if not (text and page):
        return False
    return any(t and t in page for t in {fold(text), fold(_LEGAL.sub("", text.strip()))})


def _same_name(a: str, b: str) -> bool:
    from processing.deduplicator import normalize_company_name
    na, nb = normalize_company_name(a or ""), normalize_company_name(b or "")
    return bool(na and na == nb)


# "<name> is a Munich-based medtech startup" / "<name>, a spin-off of ...":
# the company word must belong to that phrase ("is a founder OF a startup"
# describes a person and must not match).
_COMPANY_SENTENCE = re.compile(
    r"^(?:(?:is|ist|was|war)\s+)?(?:a|an|ein|eine|einer|the|das|die)\s"
    r"(?:(?!\b(?:of|von|bei|at|der|des|for|fur|with|mit|and|und)\b)[^.]){0,60}?"
    r"\b(?:startup|start up|spin off|spinoff|ausgrundung|company|unternehmen|firma|gmbh|ag|ug|"
    r"platform|plattform|provider|anbieter|manufacturer|hersteller)\b")


def _described_as_company(rec) -> bool:
    """The record's own description makes the stored name the subject of a
    company phrase ("Bugsense Diagnostics, a Munich-based Medtech startup"):
    whatever else says "a person" (16 Dec: the name was also in its own
    founder list), the stored text says company."""
    from processing.inbox_agent.tools import fold
    name = fold(rec.name or "")
    if not name:
        return False
    for text in (rec.description, rec.short_description):
        t = f" {fold(text or '')} "
        i = t.find(f" {name} ")
        if i >= 0 and _COMPANY_SENTENCE.match(t[i + len(name) + 2:].lstrip()):
            return True
    return False


def _judged_person(review) -> bool:
    """An earlier, independent check (the full check or the second opinion)
    already called this record's name a person."""
    ev = review.evidence or {}
    return (ev.get("judge") or {}).get("entity_type") == "person" or \
        "name_is_a_person" in ((ev.get("full_check") or {}).get("problems") or [])


def _siblings(db, review) -> list:
    """For a field question: every open field question on the same startup
    (this one first). Otherwise just this one."""
    from database.models import DuplicateReview
    if review.review_type != "field_update" or not review.master_id:
        return [review]
    others = (db.query(DuplicateReview)
              .filter(DuplicateReview.review_type == "field_update", DuplicateReview.status == "pending",
                      DuplicateReview.master_id == review.master_id, DuplicateReview.id != review.id)
              .order_by(DuplicateReview.created_at).all())
    return [review] + others


def check(db, review, d: dict, box: Toolbox, records: dict, protected, sibs=None) -> tuple:
    """(action, why) — the decision as it may be carried out, or ("unsure", why not)."""
    action = (d or {}).get("action") or "unsure"
    if not d:
        return "unsure", "the agent gave no answer"
    if action == "unsure" and not (review.review_type == "legitimacy_check" and d.get("kind") == "person"):
        return "unsure", "the agent was not sure"
    sure = d.get("confidence") == "high"
    url, quote = (d.get("proof_url") or "").strip(), (d.get("proof_quote") or "").strip()
    proved = box.page_says(url, quote)
    guarded = {str(k) for k in records} & set(protected)
    t = review.review_type

    if t == "possible_duplicate":
        if action == "different":
            return ("different", "") if sure else ("unsure", "not sure they differ")
        keeper = str(d.get("keeper_id") or "")
        if keeper not in records:
            return "unsure", "the keeper is not one of the two records"
        loser = next(k for k in records if k != keeper)
        if loser in guarded:
            return "unsure", "a person stood up for the record that would be merged away"
        if not (sure and proved):
            return "unsure", "no proof page with that quote" if sure else "not sure enough to merge"
        rs = list(records.values())
        page_names = all(_on_page(box, url, r.name) for r in rs)
        own = any(_same_site(url, r.website) for r in rs) or _official(url)
        if _register(url) or (own and page_names):
            return "merge", ""
        # the same name, and a page (news too) confirming both records' facts (owner, 15 Dec 2026)
        if len(rs) == 2 and _same_name(rs[0].name, rs[1].name) and page_names:
            return "merge", ""
        return "unsure", "the proof page is not the company's own site or a register naming both"

    if t == "field_update":
        master = records.get(str(review.master_id))
        field = d.get("field") or ""
        if not any(field in (r.proposed_changes or {}) for r in (sibs or [review])):
            return "unsure", f"{field!r} is not a field of this question"
        if action == "keep_stored":
            return ("keep_stored", "") if sure else ("unsure", "not sure the stored value is right")
        value = (d.get("value") or "").strip()
        site = master.website or (d.get("website_found") or "")
        if field in LABEL_FIELDS and sure and value and not site:
            return "set", ""                  # our own label, from the stored description (no site to prove it on)
        if not (sure and proved and value):
            return "unsure", "no proof page with that quote" if sure else "not sure enough to change it"
        if not (_same_site(url, site) and (master.website or _official(site))):
            return "unsure", "the proof is not on the startup's own website"
        if not master.website and not _on_page(box, url, master.name):
            return "unsure", "the website found doesn't name the startup"
        if field not in LABEL_FIELDS and fold(value) not in fold(box.fetched.get(url, "")) \
                and fold(value) not in fold(quote):
            return "unsure", "the value is not on the proof page"
        return "set", ""

    # legitimacy_check
    rec = records.get(str(review.master_id))
    kind = d.get("kind") or ""
    if action == "unsure" and kind == "person" and box.searches >= 2 and _judged_person(review):
        # The agent and the earlier check both say "a person", and its searches
        # found no company: the owner's rule for exactly this (15 Dec 2026) is
        # Kept out (restorable) — the agent tends to say "unsure" instead.
        action = "person_no_company"
    if action == "not_a_startup":
        if str(rec.id) in guarded:
            return "unsure", "a person stood up for this record"
        if kind not in NOT_STARTUP_KINDS:
            return "unsure", "an established company or unclear kind: listed for the owner, never moved"
        return ("not_a_startup", "") if sure else ("unsure", "not sure it isn't a startup")
    if action == "person_no_company":
        if str(rec.id) in guarded:
            return "unsure", "a person stood up for this record"
        if kind != "person":
            return "unsure", "the name was not judged to be a person"
        if _described_as_company(rec):
            return "unsure", "its own description presents the name as a company, not a person"
        if box.searches < 2:
            return "unsure", "fewer than two searches for the person's company"
        if d.get("confidence") == "low" and not _judged_person(review):
            return "unsure", "not sure the name is a person"
        return "person_no_company", ""
    if action == "unsure":
        return "unsure", "the agent was not sure"
    if action == "confirm":
        site = rec.website or (d.get("website_found") or "")
        if not (sure and proved and _same_site(url, site) and _official(site) and _on_page(box, url, rec.name)):
            return "unsure", "no own-website page naming it"
        return "confirm", ""
    if action == "rename":
        new = (d.get("new_name") or "").strip()
        if str(rec.id) in guarded:
            return "unsure", "a person stood up for this record"
        if not (sure and proved and new and _on_page(box, url, new)):
            return "unsure", "no proof page naming the company"
        ties = [rec.name] + _founders(rec)
        stored = fold(" ".join(x or "" for x in (rec.source_excerpt, rec.description, rec.short_description)))
        named_in_source = bool(fold(_LEGAL.sub("", new)) and fold(_LEGAL.sub("", new)) in stored)
        if not (named_in_source or any(_on_page(box, u, t) for u in box.fetched for t in ties if t)):
            return "unsure", "nothing ties the record to that company"
        return "rename", ""
    return "unsure", f"unknown action {action!r}"


# ── Acting: the same reversible paths a person's click uses ───────────────────

def act(db, review, action: str, d: dict, records: dict, box: Toolbox, sibs=None, trail=None) -> None:
    """Carry out a checked decision. `trail` (ledger.new_trail()) collects
    what Undo needs: values before/after, the merge snapshot, the Kept-out
    entry, the questions closed."""
    from processing.inbox_agent.ledger import new_trail, plain
    from processing.review_actions import record_rejection, settle_field_keep

    trail = trail if trail is not None else new_trail()
    t = review.review_type
    proof = f"{d.get('proof_url')} — “{(d.get('proof_quote') or '')[:160]}”"
    if t == "possible_duplicate":
        if action == "different":
            trail["reviews"].append([str(review.id), None, None])
            trail["summary"] = f"{review.master_name} and {review.incoming_name} are different companies"
            record_rejection(db, review, by=BY)
            return
        keeper = records[str(d["keeper_id"])]
        loser = next(r for k, r in records.items() if k != str(d["keeper_id"]))
        trail["summary"] = f"merged {loser.name} into {keeper.name}"
        _merge(db, review, keeper, loser, f"{BY}: same company — {proof}", trail=trail)
        return
    if t == "field_update":
        master = records[str(review.master_id)]
        field = d["field"]
        group = [r for r in (sibs or [review]) if field in (r.proposed_changes or {})]
        for r in group:
            trail["reviews"].append([str(r.id), field, plain((r.proposed_changes or {}).get(field))])
        if action == "keep_stored":
            trail["kind"] = "keep"
            trail["summary"] = f"{field}: kept {_show(getattr(master, field, None))}"
            for r in group:
                settle_field_keep(db, r, field, by=BY)
            db.commit()
            return
        if not master.website and d.get("website_found"):
            _set(db, master, "website", d["website_found"], f"official website found: {proof}", trail)
        where = "from its own website" if d.get("proof_url") else "from its stored description"
        before = getattr(master, field, None)
        _set(db, master, field, _value(field, d["value"]), f"{where}: {proof}", trail)
        trail["summary"] = f"{field}: {_show(before)} → {_show(getattr(master, field, None))}"
        for r in group:
            _close_field(db, r, field, d["value"], d.get("proof_url"))
        return
    rec = records[str(review.master_id)]
    if action in ("not_a_startup", "person_no_company"):
        from processing.legitimacy import move_out
        kind = d.get("kind") if action == "not_a_startup" else "person"
        trail["summary"] = f"moved to Kept out as {(kind or '').replace('_', ' ')}"
        # close the question first: moving the record out removes its reviews
        _close(db, review, "approved", f"{action.replace('_', ' ')} ({BY})")
        trail["candidate_id"] = move_out(db, str(rec.id), kind=kind, by=f"the {BY}", reasons=[{
            "signal": "inbox_agent", "weight": -4,
            "detail": (f"{BY}: {(kind or '').replace('_', ' ')} — {d.get('reason', '')}" +
                       (f" (searched {box.searches}×, no company found)" if action == "person_no_company" else ""))[:300]}])
        return
    trail["reviews"].append([str(review.id), None, None])
    if action == "confirm":
        trail["summary"] = "confirmed as a startup"
        if not rec.website and d.get("website_found"):
            _set(db, rec, "website", d["website_found"], f"official website found: {proof}", trail)
            trail["summary"] += f", website {rec.website}"
        _close(db, review, "approved", f"confirmed by the {BY}: {proof}")
        return
    if action == "rename":
        new = d["new_name"].strip()
        existing = _stored_under(db, new, rec)
        if existing is not None:
            trail["kind"] = "merge"
            trail["summary"] = f"{rec.name} is {existing.name}: merged into it"
            _merge(db, review, existing, rec, f"{BY}: '{rec.name}' is {new} — {proof}", pair=True, trail=trail)
            _close(db, review, "approved", f"merged into the stored {new} by the {BY}: {proof}")
            return
        trail["summary"] = f"renamed {rec.name} → {new}"
        _set(db, rec, "name", new, f"renamed by the {BY}: {proof}", trail)
        if not rec.website and d.get("website_found") and _official(d["website_found"]):
            _set(db, rec, "website", d["website_found"], f"official website found: {proof}", trail)
        _close(db, review, "approved", f"renamed to {new} by the {BY}: {proof}")


def _show(v) -> str:
    if v in (None, "", []):
        return "empty"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)[:120]
    return str(v)[:120]


def _value(field: str, value: str):
    """A list field (tags) arrives as text: "['A', 'B']" or "A, B"."""
    if field not in ("tags", "founders"):
        return value
    import ast
    try:
        v = ast.literal_eval(value)
        if isinstance(v, (list, tuple)):
            return [str(x).strip() for x in v if str(x).strip()]
    except (ValueError, SyntaxError):
        pass
    return [x.strip() for x in str(value).split(",") if x.strip()]


class SameAsStored(Exception):
    """The website or name found is already another stored record's: the two
    are one company, so this becomes a duplicate question, not an edit."""
    def __init__(self, other, field, value):
        super().__init__(f"{field} {value!r} is already stored on {other.name}")
        self.other, self.field, self.value = other, field, value


def _holder_of(db, row):
    from database.models import Startup
    if not row.fingerprint:
        return None
    with db.no_autoflush:
        return db.query(Startup).filter(Startup.fingerprint == row.fingerprint, Startup.id != row.id).first()


def _ask_as_pair(db, rec_id, other_id, exc, proof_url) -> bool:
    """Open a duplicate question for two records found to share a website or
    name, unless one is already open. True when one was created."""
    from database.models import DuplicateReview, Startup
    rec = db.query(Startup).filter(Startup.id == rec_id).first()
    other = db.query(Startup).filter(Startup.id == other_id).first()
    if rec is None or other is None:
        return False
    ids = [rec.id, other.id]
    if db.query(DuplicateReview).filter(DuplicateReview.status == "pending",
                                        DuplicateReview.review_type == "possible_duplicate",
                                        DuplicateReview.master_id.in_(ids),
                                        DuplicateReview.incoming_id.in_(ids)).first():
        return False
    db.add(DuplicateReview(review_type="possible_duplicate", master_id=other.id, master_name=other.name,
                           incoming_id=rec.id, incoming_name=rec.name, status="pending", source=BY,
                           risk_level="low", evidence={"held_because": f"found by the {BY}: the {exc.field} "
                                                       f"{exc.value} is already stored on {other.name}",
                                                       "proof_url": proof_url}))
    db.commit()
    return True


def _set(db, row, field: str, value, detail: str, trail=None) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    from processing.change_log import changes_from
    from processing.storage import _sanitize_for_column, clean_company_website, refresh_identity_fingerprint
    if field == "website":
        value = clean_company_website(value, row.name)
        if not value:
            return
    ok, cleaned = _sanitize_for_column(field, value)
    if not ok:
        raise ValueError(f"{field} value rejected")
    from processing.inbox_agent.ledger import plain
    old_value = plain(getattr(row, field, None))
    with changes_from(BY, detail=detail[:500]):
        setattr(row, field, cleaned)
        row.updated_at = datetime.utcnow()
        if field in ("name", "website"):
            refresh_identity_fingerprint(row, flag_modified)
            other = _holder_of(db, row)
            if other is not None:
                raise SameAsStored(other, field, cleaned)
        db.flush()
    db.commit()
    if trail is not None:
        trail["fields"].append([str(row.id), field, old_value, plain(getattr(row, field, None))])
    try:
        from api.routes.reviews import _reindex
        _reindex(db, row)
    except Exception as exc:
        logger.warning(f"[InboxAgent] reindex failed: {type(exc).__name__}")


def _merge(db, review, keeper, loser, rule: str, pair: bool = False, trail=None) -> None:
    from database.models import DuplicateReview, MergeSnapshot
    from processing.auto_merge import merge_one
    if pair:                                  # a rename onto a stored company: give the merge its own review
        r = DuplicateReview(review_type="possible_duplicate", master_id=keeper.id, master_name=keeper.name,
                            incoming_id=loser.id, incoming_name=loser.name, status="pending", source=BY,
                            risk_level="low", evidence={"held_because": f"found by the {BY}"})
        db.add(r)
        db.commit()
        review = r
    stats = {"merged": 0, "failed": 0}
    loser_id = loser.id
    if not merge_one(db, review.id, keeper, loser, rule[:500], stats, via=BY) or not stats.get("merged"):
        raise RuntimeError("merge failed")
    if trail is not None:
        snap = (db.query(MergeSnapshot).filter(MergeSnapshot.loser_id == loser_id)
                .order_by(MergeSnapshot.created_at.desc()).first())
        trail["snapshot_id"] = str(snap.id) if snap else None


def _close(db, review, status: str, outcome: str) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    try:
        db.refresh(review)
    except Exception:
        db.rollback()
        return                                # already gone with its record
    if review.status not in ("pending", "checking"):
        return
    ev = dict(review.evidence or {})
    ev["outcome"] = outcome[:500]
    review.status, review.resolved_at, review.evidence = status, datetime.utcnow(), ev
    flag_modified(review, "evidence")
    db.commit()


def _close_field(db, review, field: str, value, url) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    db.refresh(review)
    prop = dict(review.proposed_changes or {})
    prop.pop(field, None)
    ev = dict(review.evidence or {})
    ev["auto_applied"] = {"field": field, "value": value, "source_url": url, "by": BY,
                          "at": datetime.utcnow().isoformat(timespec="seconds")}
    review.evidence = ev
    flag_modified(review, "evidence")
    if prop:
        review.proposed_changes = prop
        flag_modified(review, "proposed_changes")
    else:
        review.status, review.resolved_at = "approved", datetime.utcnow()
        ev["outcome"] = f"set by the {BY}"
    db.commit()


def _stored_under(db, name: str, besides):
    from database.models import Startup
    from processing.deduplicator import normalize_company_name
    n = normalize_company_name(name)
    if not n:
        return None
    for s in db.query(Startup).filter(Startup.id != besides.id, Startup.name.ilike(f"%{name.split()[0]}%")).limit(50):
        if normalize_company_name(s.name or "") == n:
            return s
    return None


def _remember(db, review, entry: dict, leave: bool) -> None:
    """The agent's trail on the question; when it stays open, the best guess
    and findings become what the owner reads first."""
    from sqlalchemy.orm.attributes import flag_modified
    try:
        db.refresh(review)
    except Exception:
        db.rollback()
        return                                # removed with its record (Kept out): the trail is there
    ev = dict(review.evidence or {})
    ev["agent"] = entry
    review.evidence = ev
    flag_modified(review, "evidence")
    if leave and review.status in ("pending", "checking"):
        d = entry["decision"]
        lines = [f"ChatGPT researched this ({len(entry['steps'])} steps): "
                 f"{d.get('best_guess') or d.get('reason') or 'no clear answer'}"]
        if entry["why"]:
            lines.append(f"Not settled automatically: {entry['why']}.")
        lines += [f"• {f.get('says', '')[:200]} — {f.get('url', '')}" for f in entry["findings"][:4]]
        review.llm_explanation = "\n".join(lines)[:2000]
    db.commit()


def _founders(row) -> list:
    from reasoning.pseudonymize import founder_names_in
    raw = getattr(row, "raw_data", None) or {}
    return founder_names_in(raw.get("founders")) if isinstance(raw, dict) else []
