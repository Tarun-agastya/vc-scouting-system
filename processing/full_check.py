"""
Full check — every stored startup and every likely duplicate, on the company
GPT (owner, 15 Dec 2026: "I need a full bulk check on all the startups
including dedup. There is no way we don't have junk in 4k startups").

The Review Inbox only ever sees what ingestion happened to flag; this looks at
everything once.

  1. startups   every record, 15 to a call: is it really a startup, under its
                own name, with its own website? (task "full_check", Sol)
  2. pairs      candidate duplicates from the same website, the same name, or
                close embeddings with a similar name — each judged with the
                Review Inbox's own duplicate judge (dedup_adjudicator).

Report first (apply=False, the default): nothing in the database changes; every
verdict goes to reports/full_check/<stamp>.jsonl. An apply run reuses those
verdicts (same model, under 30 days old), so it does not pay twice.

What apply does — the owner's existing rules, nothing new:
  * a high-confidence non-startup (event, fund, organisation, media, a
    description) moves to "Kept out" (restorable) —
    never a person's name (the owner renames those), never a record a person
    restored, confirmed, marked interesting or put in a use case;
  * a person's name, a description as the name, or a doubtful non-startup
    becomes an "Is this a startup?" question in the Review Inbox;
  * a pair judged the same company becomes a duplicate question; the
    auto-merge rule then merges only those with the same own website or a
    full founder name (snapshot + Undo), the rest wait for a person;
  * "established company" (older than 20 years or 500+ staff), websites that
    aren't the company's own, and descriptions that don't fit are only listed
    for the owner: the stored year and staff are often wrong, and website is
    an identity field that never changes by itself.
"""
import json
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

REPORT_DIR = Path(__file__).resolve().parent.parent / "reports" / "full_check"
BATCH = 15
REUSE_DAYS = 30

PROBLEMS = ("name_is_a_person", "name_is_a_description", "established_or_large", "website_not_its_own",
            "website_of_another_company", "description_does_not_fit_name")
# Moved out at high confidence. NOT "established_company": that verdict rests
# on the stored founded year and staff count, which are often wrong (Langdock
# "founded 2000") or describe a scale-up the owner wants (Isar Aerospace,
# "500+") — those are listed for the owner instead.
OUT_TYPES = {"investor_or_fund", "event_or_program", "organisation", "media", "description_not_name"}

SYSTEM = ("You audit a startup-scouting database for junk records. You are strict and literal: "
          "you judge only from the fields given and never invent facts.")

PROMPT = """Below are {n} records from a database that should hold ONLY startups and scale-ups
(companies founded in the last 20 years with fewer than 500 staff, under their own
brand name), mostly from Germany, Austria and Switzerland. A scale-up founded 2008 with
300 staff IS a startup here. Extraction from newsletters and web pages put some junk in:
people, events, funds, hubs, universities, media, corporations, descriptions, and
startups stored under a founder's name or with a newspaper's link as their website.

For EACH record answer:
- i: the record number.
- entity_type: what the NAME refers to:
    "startup"              a young company, and this is its own brand name
    "established_company"  founded more than 20 years ago, 500+ staff, or a corporation, group,
                           listed company or traditional Mittelstand firm
    "person"               a human being
    "investor_or_fund"     a VC, fund, angel network, family office
    "event_or_program"     an event, award, programme, accelerator batch, competition
    "organisation"         a hub, association, university, institute, public body, initiative
    "media"                a newsletter, publication, podcast
    "description_not_name" a description or category, not anyone's name
- is_startup: true only if this record is a startup AND the name is its own name.
- confidence: "high" only if the fields leave no doubt; else "medium" or "low".
- problems: every one that applies (empty list if none):
    "name_is_a_person"              the name is a person's name
    "name_is_a_description"         the name is a phrase or category, not a brand
    "established_or_large"          founded more than 20 years ago, 500+ staff, or a corporation
    "website_not_its_own"           the website is a news site, newsletter link, directory,
                                    university, platform or file — not the company's own site
    "website_of_another_company"    the website clearly belongs to a different company
    "description_does_not_fit_name" the description is about something else than this name
- better_name: if this is a startup stored under the wrong name (a founder, a description)
  and the fields give its real name, that name exactly as written; else "". Never invent.
- reason: one short sentence naming the field that decided it.

Records:
{records}"""

_ITEM = {
    "type": "object",
    "properties": {
        "i":           {"type": "integer"},
        "entity_type": {"type": "string", "enum": ["startup", "established_company", "person", "investor_or_fund",
                                                   "event_or_program", "organisation", "media",
                                                   "description_not_name"]},
        "is_startup":  {"type": "boolean"},
        "confidence":  {"type": "string", "enum": ["high", "medium", "low"]},
        "problems":    {"type": "array", "items": {"type": "string", "enum": list(PROBLEMS)}},
        "better_name": {"type": "string"},
        "reason":      {"type": "string"},
    },
    "required": ["i", "entity_type", "is_startup", "confidence", "problems", "better_name", "reason"],
}
SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": _ITEM}}, "required": ["items"]}


def ready() -> tuple:
    from reasoning import cloud_llm
    if not (cloud_llm.routed("full_check") and cloud_llm.routed("adjudicate")):
        return False, "the company GPT is off or not set up, or this month's budget is used up"
    return True, ""


# ── Step 1: every startup ────────────────────────────────────────────────────

def _founders(s) -> list:
    from reasoning.pseudonymize import founder_names_in
    raw = getattr(s, "raw_data", None) or {}
    return founder_names_in(raw.get("founders") if isinstance(raw, dict) else None)


def _card(i: int, s) -> str:
    def v(x, n=None):
        x = "" if x in (None, 0, [], {}) else str(x).strip().replace("\n", " ")
        return (x[:n] if n else x) or "—"
    desc = s.short_description or s.description
    return "\n".join([
        f"[{i}] name: {v(s.name)}",
        f"    website: {v(s.website, 120)}",
        f"    where: {v(s.city)}, {v(s.country)} · founded: {v(s.founded_year)} · staff: {v(s.employee_count)}",
        f"    industry: {v(s.industry)} · founders: {v(', '.join(_founders(s)[:4]))}",
        f"    description: {v(desc, 300)}",
        f"    source text: {v(s.source_excerpt, 450)}",
    ])


def judge_batch(rows) -> list:
    """One call for up to BATCH records → one verdict dict per record (None
    where the answer skipped it). Raises if the call fails."""
    from reasoning.qwen_client import qwen_client
    prompt = PROMPT.format(n=len(rows), records="\n".join(_card(i + 1, s) for i, s in enumerate(rows)))
    names = [s.name or "" for s in rows]
    people = [f for s in rows for f in _founders(s)]
    data, model = qwen_client.routed_json("full_check", SYSTEM, prompt, SCHEMA, num_predict=6000,
                                          ref=f"full check {len(rows)}", known_names=people, keep=names)
    by_i = {it.get("i"): it for it in (data or {}).get("items") or [] if isinstance(it, dict)}
    out = []
    for i, s in enumerate(rows):
        it = by_i.get(i + 1)
        out.append(None if it is None else {**it, "model": model})
    return out


def decide(s, verdict: dict, protected: bool) -> str:
    """What apply would do with one verdict: "ok" | "move_out" | "ask" | "flag"."""
    if not verdict:
        return "ok"
    probs = set(verdict.get("problems") or [])
    etype, sure, is_su = verdict.get("entity_type"), verdict.get("confidence") == "high", verdict.get("is_startup")
    better = (verdict.get("better_name") or "").strip()
    person = "name_is_a_person" in probs or etype == "person"
    # a description with no company named anywhere in the text: nothing to rename to
    describes = etype == "description_not_name" or "name_is_a_description" in probs
    if not is_su and sure and etype in OUT_TYPES and not person and not (describes and better):
        return "flag" if protected else "move_out"
    # Nothing in the record but a name that is no name — no description,
    # website or founders (Sifted's scrambled paywall text gave "Gzkvnhp").
    # Never a name-only record the model thinks may be a startup: logo-grid
    # finds look exactly like that until web-verify fills them in.
    empty = not (getattr(s, "short_description", None) or getattr(s, "description", None)
                 or getattr(s, "website", None) or _founders(s))
    if not is_su and empty and etype == "description_not_name" and not person and not better:
        return "flag" if protected else "move_out"
    name_doubt = person or describes
    if name_doubt or (not is_su and etype not in ("startup", "established_company")):
        return "ask"
    if etype == "established_company" or probs & {"established_or_large", "website_not_its_own",
                                                   "website_of_another_company", "description_does_not_fit_name"}:
        return "flag"
    return "ok"


def _protected_ids(db) -> set:
    """Records a person stood up for: restored from Kept out, confirmed as a
    startup, marked interesting, or put into a use case."""
    from database.models import DuplicateReview, Startup
    ids = set()
    for sid, raw, interest, tags in db.query(Startup.id, Startup.raw_data, Startup.interest_status, Startup.tags):
        raw = raw or {}
        if raw.get("_legitimacy_override") or interest == "interested" or any(str(t).startswith("UC:") for t in (tags or [])):
            ids.add(str(sid))
    for mid, ev in db.query(DuplicateReview.master_id, DuplicateReview.evidence).filter(
            DuplicateReview.review_type == "legitimacy_check", DuplicateReview.status == "approved"):
        if not (ev or {}).get("outcome"):           # machine closures carry an outcome; a person's don't
            ids.add(str(mid))
    try:
        from database.models import UseCaseCandidate
        ids |= {str(x) for (x,) in db.query(UseCaseCandidate.startup_id).filter(
            UseCaseCandidate.startup_id.isnot(None))}
    except Exception:
        pass
    return ids


# ── Step 2: likely duplicates ────────────────────────────────────────────────

def candidate_pairs(db, rows) -> list:
    """[(id_a, id_b, why)] — same own website, same name, or close embeddings
    with a similar name — minus pairs already open in the Review Inbox or that
    a person (or the resolver) already settled as different companies."""
    from rapidfuzz import fuzz
    from database.models import DuplicateReview, SuppressedMatch
    from processing.auto_merge import real_domain, site_key
    from processing.deduplicator import normalize_company_name

    by_key = defaultdict(list)
    for s in rows:
        k = site_key(real_domain(s.website))
        if k and "." in k:
            by_key[("site", k)].append(str(s.id))
        n = normalize_company_name(s.name or "")
        if n:
            by_key[("name", n)].append(str(s.id))
    pairs = {}
    for (kind, _), ids in by_key.items():
        if len(ids) > 6:                       # a shared host, not one company
            continue
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                pairs.setdefault(tuple(sorted((ids[a], ids[b]))), f"same {kind}")

    name = {str(s.id): (s.name or "").lower() for s in rows}
    try:
        from vector_db.qdrant_store import qdrant_store
        ids = list(name)
        vecs = {}
        for i in range(0, len(ids), 256):
            vecs.update(qdrant_store.get_vectors(ids[i:i + 256]))
        for sid, vec in vecs.items():
            for hit in qdrant_store.search_startups(vec, limit=6):
                oid = str(hit.id)
                if oid == sid or oid not in name:
                    continue
                similar = fuzz.token_set_ratio(name[sid], name[oid]) >= 60
                if (hit.score >= 0.88 and similar) or hit.score >= 0.97:
                    pairs.setdefault(tuple(sorted((sid, oid))), "close description")
    except Exception as exc:
        logger.warning(f"[FullCheck] embedding candidates skipped: {type(exc).__name__}: {exc}")

    open_or_settled = set()
    for m, i in db.query(DuplicateReview.master_id, DuplicateReview.incoming_id).filter(
            DuplicateReview.review_type == "possible_duplicate", DuplicateReview.status == "pending"):
        open_or_settled.add(tuple(sorted((str(m), str(i)))))
    for m, o in db.query(SuppressedMatch.master_id, SuppressedMatch.other_id).filter(
            SuppressedMatch.kind == "known_different"):
        open_or_settled.add(tuple(sorted((str(m), str(o)))))
    return [(a, b, why) for (a, b), why in pairs.items() if (a, b) not in open_or_settled]


# ── Reports ──────────────────────────────────────────────────────────────────

def _earlier_verdicts(model_prefix: str = "gpt-") -> tuple:
    """Verdicts from report files under REUSE_DAYS old: ({startup_id: verdict},
    {(a, b): adjudication})."""
    cutoff = datetime.utcnow() - timedelta(days=REUSE_DAYS)
    startups, pairs = {}, {}
    if not REPORT_DIR.exists():
        return startups, pairs
    for f in sorted(REPORT_DIR.glob("*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            v = row.get("verdict") or {}
            if not str(v.get("model") or "").startswith(model_prefix) or (row.get("at") or "") < cutoff.isoformat():
                continue
            if row.get("kind") == "startup":
                startups[row["id"]] = v
            elif row.get("kind") == "pair":
                pairs[tuple(sorted((row["a"], row["b"])))] = v
    return startups, pairs


# ── The run ──────────────────────────────────────────────────────────────────

def run(progress: Callable[[dict], None] = lambda p: None, *, apply: bool = False,
        limit: Optional[int] = None, pairs: bool = True, ids: Optional[list] = None) -> dict:
    """The full check. Returns counts plus the report file's path. Never
    raises for a failed call — that batch is counted and skipped."""
    from database.connection import SessionLocal
    from database.models import Startup
    from reasoning import cloud_llm

    ok, why = ready()
    if not ok:
        return {"refused": why}
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    report = REPORT_DIR / f"{stamp}{'_apply' if apply else ''}.jsonl"
    old_startups, old_pairs = _earlier_verdicts()
    stats = Counter()
    db = SessionLocal()
    try:
        q = db.query(Startup)
        if ids:
            q = q.filter(Startup.id.in_(list(ids)))
        rows = q.order_by(Startup.created_at).all()
        if limit:
            rows = rows[:limit]
        protected = _protected_ids(db)
        todo = [s for s in rows if str(s.id) not in old_startups]
        verdicts = {sid: v for sid, v in old_startups.items()}
        stats["startups"] = len(rows)
        stats["reused_verdicts"] = len(rows) - len(todo)
        batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
        done = 0

        def one(batch):
            return judge_batch(batch)

        with report.open("a") as out:
            for start in range(0, len(batches), 8):
                chunk = batches[start:start + 8]
                for batch, (ok_, res) in zip(chunk, cloud_llm.map_ordered(["full_check"], one, chunk)):
                    if not ok_:
                        stats["batches_failed"] += 1
                        logger.warning(f"[FullCheck] batch failed: {type(res).__name__}: {res}")
                        continue
                    for s, v in zip(batch, res):
                        if v is None:
                            stats["skipped_by_model"] += 1
                            continue
                        verdicts[str(s.id)] = v
                        out.write(json.dumps({"kind": "startup", "id": str(s.id), "name": s.name,
                                              "website": s.website, "verdict": v,
                                              "at": datetime.utcnow().isoformat(timespec="seconds")},
                                             ensure_ascii=False) + "\n")
                done += sum(len(b) for b in chunk)
                progress({"step": 1, "of": 2, "label": "Checking every startup",
                          "done": done, "total": len(todo)})

        actions = defaultdict(list)
        for s in rows:
            v = verdicts.get(str(s.id))
            act = decide(s, v, str(s.id) in protected)
            stats[act] += 1
            if act != "ok":
                actions[act].append((s, v))
        for s, v in actions["flag"]:
            for p in v.get("problems") or []:
                stats["problem:" + p] += 1
        if apply:
            _apply_startups(db, actions, stats)

        if pairs:
            live = db.query(Startup).all() if apply else rows
            cands = candidate_pairs(db, live)
            stats["pairs"] = len(cands)
            # the record the check doubts never survives a merge as the keeper
            # ("nurnberg" shares Traplinked's website; 15 Dec 2026)
            doubted = {str(s.id) for act in ("ask", "move_out", "flag") for s, _ in actions[act]}
            _check_pairs(db, cands, old_pairs, report, apply, stats, progress, doubted)
    finally:
        db.close()
    if apply and pairs:
        from processing.auto_merge import auto_merge_pending
        merged = auto_merge_pending(500, apply=True)
        stats["merged"] = merged.get("merged", 0)
    out = {"report": str(report), "apply": apply, **dict(stats)}
    logger.info(f"[FullCheck] {out}")
    return out


def _apply_startups(db, actions, stats) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    from database.models import DuplicateReview
    from processing.legitimacy import move_out

    for s, v in actions["move_out"]:
        try:
            move_out(db, str(s.id), kind=v.get("entity_type"), by="the full check", reasons=[{
                "signal": "full_check", "weight": -4,
                "detail": f"full check ({v.get('model')}): {v.get('entity_type', '').replace('_', ' ')} — "
                          f"{v.get('reason', '')}"[:300]}])
            stats["moved_out"] += 1
        except Exception as exc:
            db.rollback()
            stats["move_out_failed"] += 1
            logger.warning(f"[FullCheck] move_out failed for {s.id}: {type(exc).__name__}")

    have = {str(m) for (m,) in db.query(DuplicateReview.master_id).filter(
        DuplicateReview.review_type == "legitimacy_check", DuplicateReview.status.in_(("pending", "checking")))}
    for s, v in actions["ask"]:
        if str(s.id) in have:
            stats["ask_already_open"] += 1
            continue
        ev = {"judge": {"entity_type": v.get("entity_type"), "is_startup": v.get("is_startup"),
                        "company_name": v.get("better_name") or "", "confidence": v.get("confidence"),
                        "reason": v.get("reason"), "model": v.get("model"),
                        "at": datetime.utcnow().isoformat(timespec="seconds")},
              "full_check": {"problems": v.get("problems") or []}}
        if v.get("better_name"):
            ev["suggested_name"] = v["better_name"]
        r = DuplicateReview(review_type="legitimacy_check", master_id=s.id, master_name=s.name,
                            incoming_name=s.name, evidence=ev, risk_level="low", source="full_check",
                            status="pending",
                            llm_explanation=(f"Full check: {(v.get('entity_type') or '').replace('_', ' ')} "
                                             f"({v.get('confidence')}). {v.get('reason') or ''}")[:2000])
        db.add(r)
        flag_modified(r, "evidence")
        stats["asked"] += 1
    db.commit()


def _check_pairs(db, cands, old_pairs, report, apply, stats, progress, doubted=frozenset()) -> None:
    from database.models import DuplicateReview, Startup
    from processing.dedup_adjudicator import adjudicate_pair
    from reasoning import cloud_llm

    rows = {str(s.id): s for s in db.query(Startup).filter(
        Startup.id.in_({x for a, b, _ in cands for x in (a, b)})).all()} if cands else {}
    todo = [(a, b, why) for a, b, why in cands if (a, b) not in old_pairs and a in rows and b in rows]
    stats["pairs_reused"] = len(cands) - len(todo)
    verdicts = {(a, b): old_pairs[(a, b)] for a, b, _ in cands if (a, b) in old_pairs}

    def one(item):
        a, b, _ = item
        return adjudicate_pair(rows[a], rows[b])

    with report.open("a") as out:
        for start in range(0, len(todo), 16):
            chunk = todo[start:start + 16]
            for (a, b, why), (ok_, res) in zip(chunk, cloud_llm.map_ordered(["adjudicate"], one, chunk)):
                if not ok_ or not res:
                    stats["pairs_failed"] += 1
                    continue
                verdicts[(a, b)] = res
                out.write(json.dumps({"kind": "pair", "a": a, "b": b, "why": why,
                                      "names": [rows[a].name, rows[b].name], "verdict": res,
                                      "at": datetime.utcnow().isoformat(timespec="seconds")},
                                     ensure_ascii=False) + "\n")
            progress({"step": 2, "of": 2, "label": "Checking likely duplicates",
                      "done": min(start + 16, len(todo)), "total": len(todo)})

    for (a, b), v in verdicts.items():
        stats[f"pair:{v.get('verdict')}:{v.get('confidence')}"] += 1
    if not apply:
        return
    for (a, b), v in verdicts.items():
        if v.get("verdict") != "same_company" or a not in rows or b not in rows:
            continue
        keeper, other = sorted((rows[a], rows[b]),
                               key=lambda s: (str(s.id) in doubted, s.created_at or datetime.min))
        db.add(DuplicateReview(
            review_type="possible_duplicate", master_id=keeper.id, master_name=keeper.name,
            incoming_id=other.id, incoming_name=other.name, source="full_check", status="pending",
            risk_level="high" if v.get("confidence") != "high" else "low",
            evidence={"adjudication": {**v, "at": datetime.utcnow().isoformat(timespec="seconds")},
                      "held_because": "found by the full check"},
            llm_explanation=f"Full check: same company ({v.get('confidence')}). {v.get('reasoning') or ''}"[:2000]))
        stats["duplicate_questions"] += 1
    db.commit()
