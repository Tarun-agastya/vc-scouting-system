"""
Centralised write path: PostgreSQL first, then Qdrant.

Data-stewardship model (Phase S-3b): the pipeline NEVER auto-merges records
or auto-overwrites existing startup data. Given an incoming extraction it:
  - inserts it as a new master if nothing resembles it (`new_master`);
  - recognizes an exact same-record fingerprint and, if a field changed,
    STAGES the change for human review without touching the master
    (`staged_update`) — or does nothing if unchanged (`no_op`);
  - for a resembling-but-not-exact record, inserts it as its own master
    (never lost) and STAGES the possible-duplicate/anomaly pair
    (`staged_duplicate` / `staged_anomaly`).
Provenance (source_history) and derived scores are the only things applied to
an existing master automatically — never extracted startup data.

One narrow, owner-approved exception (14 Aug 2026): a possible_duplicate is
auto-merged (`auto_merged_empty_duplicate`) instead of staged when ALL of:
  - the matcher's identity confidence is already "high" (strong name+
    embedding match, a shared founder, or a corroborated domain match; see
    processing/matcher.py::_classify);
  - the INCOMING side carries no substantive data beyond a name (see
    `_is_empty_incoming`) — the RSS-"roundup"-article shape (deutsche-
    startups.de's "5 neue Startups: X, Y, Z…" names real, already-tracked
    companies with zero individual facts);
  - the EXISTING MASTER is NOT also a bare stub (see `_is_bare_master`) —
    this is load-bearing, not a redundant check: Phase J-2 (4 Aug) already
    established that two bare stubs (no description, no website on EITHER
    side — "HBC Campus 1"/"HBC Campus 2") must never be silently resolved,
    because two genuinely different numbered variants of the same base name
    hit the SAME "high" identity score a real duplicate would. Only a
    master with independently verified substance actually confirms "this is
    a real, singular, already-understood entity" — that's what makes an
    empty incoming side provably redundant rather than merely similar-
    looking.
This still never overwrites master data — an all-empty loser can't overwrite
anything — it just skips creating a review with nothing for a human to
decide. The "low" confidence tier and every `anomaly` outcome are NOT
exempted and still always go to a human.
"""
import logging
import re
import os
from datetime import datetime
from typing import Optional

from processing.deduplicator import (
    extract_domain,
    generate_fingerprint,
    name_to_stable_uuid,
    normalize_company_name,
)

logger = logging.getLogger(__name__)


def _resolve_source_name(source_url: str) -> Optional[str]:
    """
    Best-effort human-readable label for a web/RSS source_url, looked up
    from the live registry (config/sources.yaml) by exact URL match.
    Newsletters (gmail://<id> URLs) never match here — their source_name
    comes from the explicit provenance dict instead.
    """
    try:
        from config.source_loader import get_web_sources, get_rss_feeds
        for s in get_web_sources():
            if s.primary_url == source_url:
                return s.source_name
        for f in get_rss_feeds():
            if f["url"] == source_url:
                return f["name"]
    except Exception:
        pass
    return None


def _get_current_run_id() -> Optional[str]:
    """
    Best-effort lookup of the scout_controller run currently in flight.
    None for calls outside a controller-managed run (e.g. manual /add-startup).
    """
    try:
        from processing.scout_controller import scout_controller
        return scout_controller.current_run_id
    except Exception:
        return None


def upsert_startup(
    startup: dict,
    source: str,
    source_url: str,
    published_date: Optional[str] = None,
    provenance: Optional[dict] = None,
    origin_url: Optional[str] = None,
) -> tuple:
    """
    Write path with staged review (Phase S-3b). See module docstring.

    provenance : optional dict with any of "source_name", "sender", "subject"
      (newsletter attribution). Web/RSS callers don't need it — source_name is
      resolved from the source registry by source_url.

    origin_url : Phase R-4 fix. The crawl's start_url, when it differs from
      source_url (the specific page this record was found on) — a multi-page
      BFS crawl's registry match must be against the crawl's entry URL, not
      whatever subpage happened to yield this record. source_entry["url"]
      still records the real page (accurate provenance); only the registry
      NAME lookup uses origin_url when given. None (every caller except the
      web worker_queue) preserves today's exact behaviour — matching against
      source_url itself, same as before this parameter existed.

    Returns (record_id, status):
      record_id — stable UUID string of the master this touched, or None on skip/error
      status    — one of: "new_master" | "no_op" | "staged_update"
                  | "staged_duplicate" | "staged_anomaly"
                  | "auto_merged_empty_duplicate"
                  | "rejected" (record_id None — not a startup, kept in
                    rejected_candidates; processing/legitimacy.py)
    """
    from database.connection import SessionLocal
    from database.models import Startup
    from embeddings.embedder import embedder
    from vector_db.qdrant_store import qdrant_store
    from sqlalchemy.orm.attributes import flag_modified
    from processing.matcher import build_match_report

    name = (startup.get("name") or "").strip()
    if not name or len(name) < 2:
        return None, None

    # Scope (owner decision, 7 Oct 2026; processing/scope.py): DACH first, then
    # the EU — nothing else is tracked; hubs, accelerators and associations are
    # not startups. Skipped here so they never become records (the same
    # (None, None) a nameless extraction returns). Investors pass.
    from processing import scope
    if not scope.in_scope(startup.get("country"), startup.get("city")):
        logger.info(f"[Storage] skipped '{name}': outside DACH/EU ({startup.get('country')})")
        return None, None
    if scope.hub_or_association(name):
        logger.info(f"[Storage] skipped '{name}': hub/association, not a startup")
        return None, None
    # Something a person deleted as "not a startup" (processing/exclusions.py).
    from database.connection import SessionLocal as _S
    from processing import exclusions
    _db = _S()
    try:
        if exclusions.is_excluded(_db, name, startup.get("website")):
            logger.info(f"[Storage] skipped '{name}': on the not-a-startup block list")
            return None, None
    finally:
        _db.close()

    raw_website = startup.get("website") or ""
    website = clean_company_website(raw_website, name)
    # Everything below — matcher, field diff, insert — must see the CLEANED
    # website. On 26 Oct the cdtm.de crawl gave "Forto" the website
    # cdtm.de/startups/forto: the matcher took cdtm.de as Forto's domain, so
    # the "same name, no website" rule never ran, while the insert stored no
    # website — 16-23 copies each of Forto, Trade Republic, Personio, RobCo
    # and Razor Group. A matched sighting would also have filled the listing
    # URL into the empty website field via the field diff.
    startup = {**startup, "website": website}
    if raw_website and not website and _TOPIC_PAGE.search(raw_website):
        # The extractor's only link for this name was the news site's own
        # topic-tag page (deutsche-startups.de/tag/venture-capital/): a tag,
        # which may or may not be a company (processing/legitimacy.py).
        startup["_link_is_topic_page"] = True
    domain = extract_domain(website)
    # A fingerprint is only reliable identity with a real domain. No-website
    # records store NULL (repeated NULLs are allowed under UNIQUE) and rely on
    # the multi-signal matcher — so two same-named no-website companies coexist.
    fingerprint = generate_fingerprint(name, website) if domain else None
    stable_id = name_to_stable_uuid(name, website)
    if not stable_id:
        return None, None

    now = datetime.utcnow()
    source_name = (provenance or {}).get("source_name") or _resolve_source_name(origin_url or source_url)
    source_entry = {
        "source": source,
        "source_name": source_name,
        "url": source_url,
        "date": published_date or now.isoformat(),
        "extracted_at": now.isoformat(),
        "run_id": _get_current_run_id(),
    }
    if provenance:
        if provenance.get("sender"):
            source_entry["sender"] = provenance["sender"]
        if provenance.get("subject"):
            source_entry["subject"] = provenance["subject"]

    db = SessionLocal()
    try:
        # Embed once — reused for matcher blocking and (for new masters) Qdrant sync.
        incoming_vector = embedder.embed(embedder.build_startup_text(startup))

        report = build_match_report(startup, db, incoming_vector, source_url=source_url)
        logger.info(f"[Storage] Match '{name}': {report.outcome} "
                    f"(conf={report.confidence}, {report.reason})")

        # ── Is it a startup? (processing/legitimacy.py, 27 Oct 2026) ─────────
        # Only a NEW name is judged: a sighting of a known company is evidence
        # the earlier judgement (or a person) already let in. In report mode
        # the verdict is only recorded (raw_data["_legitimacy"]) for measuring.
        held = None
        # Every outcome that inserts a NEW row is judged. Until 24 Nov 2026 only
        # no_match was: a tag like "Venture Capital" that merely resembled a
        # stored "BayTech Venture Capital" (possible_duplicate) was inserted
        # unjudged — Thomas Müller, Wenvest Capital and StartupTicker went in so.
        if report.outcome in ("no_match", "possible_duplicate", "anomaly"):
            from processing import legitimacy
            verdict = legitimacy.judge_new(startup)
            if verdict is not None:
                startup["_legitimacy"] = {k: verdict[k] for k in ("verdict", "score", "kind", "reasons")}
                if verdict["verdict"] != "accept":
                    logger.info(f"[Storage] '{name}': {legitimacy.summary(verdict)}"
                                f"{'' if legitimacy.enforcing() else ' (report mode — stored anyway)'}")
                if legitimacy.enforcing():
                    if verdict["verdict"] == "reject":
                        legitimacy.record_rejection(db, startup, verdict, source=source,
                                                    source_url=source_url, source_name=source_name)
                        return None, "rejected"
                    if verdict["verdict"] == "hold" or legitimacy.needs_spot_check(verdict, source):
                        held = verdict

        # ── Exact same record → no_op or staged field-update (never overwrite) ─
        if report.outcome == "exact_same_record":
            master = db.query(Startup).filter(Startup.id == report.master_id).first()
            if master is not None:
                proposed, auto_apply, risk = _diff_fields(master, startup, source, now.isoformat(), db)

                # Phase Z-3 (12 Aug): an empty-old field has nothing to
                # adjudicate — apply it directly instead of staging it,
                # UNLESS another pending review already proposes a
                # DIFFERENT value for the same (master, field), which makes
                # it a real ambiguity for a human, not an uncontested fill.
                # See _has_conflicting_pending_fill's docstring for exactly
                # the incident (130 fields silently clobbered across 92
                # startups) this guard exists to prevent from recurring.
                from processing.field_policy import split_proposal
                fills, conflicts = split_proposal(proposed)
                for attr, p in fills.items():
                    if _has_conflicting_pending_fill(db, master.id, attr, p["new"]):
                        conflicts[attr] = p
                    else:
                        auto_apply[attr] = p["new"]
                proposed = conflicts

                from processing.change_log import changes_from

                with changes_from(source or "crawl", detail=source_url or None):
                    for attr, val in auto_apply.items():
                        if attr == "founders":
                            # Not a plain column — see _diff_fields' comment
                            # on why founders is carried through auto_apply
                            # but can't go through the generic setattr below.
                            raw = dict(master.raw_data or {})
                            raw["founders"] = val
                            master.raw_data = raw
                            flag_modified(master, "raw_data")
                            continue
                        ok, cleaned = _sanitize_for_column(attr, val)
                        if ok:
                            setattr(master, attr, cleaned)
                        else:
                            logger.warning(
                                f"[Storage] Skipping auto-apply of '{attr}' for "
                                f"'{master.name}': value doesn't fit the column ({val!r})"
                            )
                    db.flush()      # inside the block, so the change is attributed

                # A website may have just been filled in above; without this
                # the record stays invisible to exact-match dedup forever.
                if "website" in auto_apply:
                    refresh_identity_fingerprint(master, flag_modified)

                _append_source_history(master, source_entry, flag_modified)
                _rescore(master, source_url, db, flag_modified)
                _backfill_source_excerpt(master, startup, flag_modified)
                if proposed:
                    _create_review(
                        db, review_type="field_update", master=master, incoming_row=None,
                        incoming_data=startup, proposed_changes=proposed, evidence=report.evidence,
                        risk_level=risk, confidence=report.confidence, source=source,
                        run_id=source_entry["run_id"],
                    )
                    db.commit()
                    return str(master.id), "staged_update"
                db.commit()
                return str(master.id), "no_op"
            # master vanished — fall through to insert as new

        # _insert_master pops H-1's internal "_source_excerpt"/"_grounding" keys
        # out of `startup` IN PLACE (they become row.source_excerpt, not part
        # of raw_data). Save it before that happens so a possible_duplicate's
        # incoming_data snapshot below still carries it — otherwise a later
        # merge-then-undo can restore every structured field but never the
        # source text needed to re-verify the restored row (found live 29 Jul
        # recovering an accidental merge by hand).
        saved_excerpt = startup.get("_source_excerpt")

        # ── Insert the incoming as its own master (new / duplicate / anomaly) ──
        new_row = _insert_master(
            db, startup, name, website, fingerprint, stable_id,
            source, source_url, source_entry, published_date, now,
        )
        _score_and_index(new_row, startup, incoming_vector, fingerprint, source,
                         source_url, published_date, db, qdrant_store, flag_modified)

        if report.outcome in ("possible_duplicate", "anomaly"):
            if _is_known_different(db, report.master_id, str(new_row.id)):
                db.commit()
                return str(new_row.id), "new_master"  # human already said "different"
            master = db.query(Startup).filter(Startup.id == report.master_id).first()
            rtype = "anomaly" if report.outcome == "anomaly" else "possible_duplicate"

            # Auto-merge exception (14 Aug 2026) — see module docstring for
            # the full policy. Never for anomaly: an anomaly IS the signal
            # something looks wrong, not merely redundant. Both emptiness
            # checks are required — see _is_bare_master's docstring for why
            # an empty INCOMING side alone isn't enough (Phase J-2's "HBC
            # Campus 1"/"Campus 2" trap: two bare stubs can share a "high"
            # identity score by name pattern alone while being genuinely
            # different entities).
            if (rtype == "possible_duplicate" and report.risk_level == "high"
                    and master is not None and _is_empty_incoming(startup)
                    and not _is_bare_master(master)):
                _fill_empty_fields(master, startup)  # no-op by definition here; kept for consistency
                _append_source_history(master, source_entry, flag_modified)
                try:
                    qdrant_store.delete_startup(str(new_row.id))
                except Exception as exc:
                    logger.warning(
                        f"[Storage] Qdrant delete failed auto-merging empty "
                        f"duplicate {new_row.id} into '{master.name}': {exc}"
                    )
                db.delete(new_row)
                db.commit()
                logger.info(
                    f"[Storage] Auto-merged empty-incoming duplicate '{name}' "
                    f"into existing '{master.name}' ({master.id}) — high-confidence "
                    f"match, nothing for a human to decide"
                )
                return str(master.id), "auto_merged_empty_duplicate"

            _create_review(
                db, review_type=rtype, master=master, incoming_row=new_row,
                incoming_data={**startup, "_source_excerpt": saved_excerpt},
                proposed_changes=None, evidence=report.evidence,
                risk_level=report.risk_level, confidence=report.confidence, source=source,
                run_id=source_entry["run_id"],
            )
            db.commit()
            return str(new_row.id), ("staged_anomaly" if rtype == "anomaly" else "staged_duplicate")

        if held is not None:
            legitimacy.open_check(db, new_row, held, spot_check=held["verdict"] == "accept")
        db.commit()
        return str(new_row.id), "new_master"

    except Exception as exc:
        logger.error(f"[Storage] Failed to store '{name}': {exc}")
        db.rollback()
        return None, None
    finally:
        db.close()


# ── Insert / score / index a new master ───────────────────────────────────────

_SOURCE_DOMAIN_CACHE: Optional[set] = None


def _registered_source_domains() -> set:
    """
    Registrable domains of every site we crawl, cached per process.

    Used to reject a "website" that is really the listing site we found the
    company ON. Accelerator, university and news domains are never a portfolio
    company's own homepage, so this cannot suppress a legitimate value.
    """
    global _SOURCE_DOMAIN_CACHE
    if _SOURCE_DOMAIN_CACHE is not None:
        return _SOURCE_DOMAIN_CACHE
    from processing.deduplicator import extract_domain
    domains = set()
    try:
        import yaml
        with open("config/sources.yaml", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        for entry in (data.get("web_sources") or []):
            d = extract_domain(entry.get("primary_url") or "")
            if d:
                domains.add(d)
    except Exception as exc:  # never let config trouble break an ingest
        logger.warning(f"[Storage] Could not load source domains: {exc}")
    # Aggregators that appear as source_url via RSS rather than as a
    # registered crawl source.
    domains |= {"munich-startup.de", "deutsche-startups.de", "businessinsider.de",
                "tech.eu", "sifted.eu", "gruenderszene.de", "startupsucht.com"}
    _SOURCE_DOMAIN_CACHE = domains
    return domains


# A news or community site's page that lists articles under a keyword.
_TOPIC_PAGE = re.compile(r"/(?:tag|tags|thema|themen|topic|topics|category|categories|kategorie|"
                         r"schlagwort|schlagworte|stichwort|author|autor)/", re.I)


def clean_company_website(website: str, name: str = "") -> str:
    """
    Drop a "website" that is actually the site we found the company on.

    Measured 22 Sep 2026: 183 records carried a listing site as their website —
    Isar Aerospace pointing at a munich-startup.de article, Avanera at tha.de,
    "Centre for Advanced Analytics" at uni-augsburg.de. That is wrong as data,
    and it actively breaks identity: the fingerprint is name+domain, so the
    same company picked up from two different articles gets two different
    fingerprints and never dedups. It is a visible share of the 362
    same-name-different-domain duplicates left after the September merge.

    Returns "" for a rejected value rather than guessing, so the record is
    honestly website-less and the nightly web-verify can fill it properly.
    """
    import re
    from processing.deduplicator import extract_domain

    # 15 Dec 2026: Sifted scrambles paywalled text, and two records got
    # "ujdsk://dfhnyd.mt/..." as a website. A web address is http(s) or bare.
    scheme = re.match(r"\s*([A-Za-z][A-Za-z0-9+.-]*)://", website or "")
    if scheme and scheme.group(1).lower() not in ("http", "https"):
        logger.info(f"[Storage] Rejecting non-web address as website for '{name or '?'}': {website}")
        return ""
    domain = extract_domain(website or "")
    if not domain:
        return website or ""
    if domain in _registered_source_domains():
        logger.info(
            f"[Storage] Rejecting source-site URL as website for "
            f"'{name or '?'}': {website}"
        )
        return ""
    return website or ""


def refresh_identity_fingerprint(master, flag_modified=None) -> bool:
    """
    Recompute a master's `fingerprint` from its CURRENT name + website.

    Call this after anything writes to `website`. Returns True if it changed.

    Why this exists (22 Sep 2026). A record created from a bare-name listing
    has no website, so it stores fingerprint NULL by design and relies on the
    multi-signal matcher. When a website is later filled in — by the
    auto-apply path below, or by approving a review — the record now HAS a
    real identity domain, but nothing recomputed the fingerprint, so it stayed
    NULL forever.

    The consequence is severe and was silently compounding.
    build_match_report's exact-same-record test is
    `WHERE fingerprint = <computed>`; a NULL fingerprint can never match it, so
    the record became permanently invisible to exact-match dedup and every
    single re-crawl inserted a fresh copy. Measured before the fix: 683 records
    had a website but no fingerprint (about half of all websited records),
    3,591 rows contained 718 redundant copies — "gameforge" stored 12 times,
    nine of them with a byte-identical website — and the
    "stable_id collision ... investigate if this fires often" warning that
    _insert_master emits had fired 668 times, accelerating every sweep
    (17 -> 20 -> 40 -> 51 -> 60 -> 86).

    That flood is also what fills the Review Inbox: each redundant copy raises
    a possible_duplicate review, and each one is independently web-verified and
    re-embedded.

    Deliberately does NOT touch `id`. The stable_id is name+website derived
    too, but it is a primary key with rows referencing it; re-keying live
    records is a migration, not a field update. The fingerprint alone is what
    the exact-match path reads.
    """
    from processing.deduplicator import extract_domain, generate_fingerprint

    website = (getattr(master, "website", "") or "").strip()
    domain = extract_domain(website)
    # Mirrors upsert_startup's rule exactly: identity only counts with a real
    # domain, so a cleared or unusable website goes back to NULL rather than
    # leaving a stale fingerprint pointing at the old domain.
    new_fp = generate_fingerprint(master.name, website) if domain else None
    if new_fp == master.fingerprint:
        return False
    master.fingerprint = new_fp
    if flag_modified is not None:
        try:
            flag_modified(master, "fingerprint")
        except Exception:
            pass
    return True


def _insert_master(db, startup, name, website, fingerprint, stable_id,
                   source, source_url, source_entry, published_date, now):
    """Create + commit a new Startup master (with id-collision handling)."""
    from database.models import Startup
    from processing.field_policy import safe_string_list
    contact_raw = startup.get("contact_info") or ""
    linkedin_val = contact_raw if "linkedin.com" in contact_raw else None

    # Phase H-1 internal keys (set by qwen_client.extract_startups): pull
    # them out for the verification columns, then strip so they don't
    # pollute raw_data or (via the **startup spread in _score_and_index)
    # the Qdrant payload. Absent entirely for non-pipeline inserts (manual
    # /add-startup) — .pop(..., None) handles that fine.
    source_excerpt = startup.pop("_source_excerpt", None)
    grounding_note = startup.pop("_grounding", None)
    startup.pop("_legitimacy_override", None)
    verification_evidence = {"h1_grounding": grounding_note} if grounding_note else None

    # Phase V-2: classify into config/taxonomy.yaml's controlled vocabulary —
    # never store extraction's free-form industry/tech_cluster directly (that's
    # the "Proptech - Fashion Tech" noise this phase exists to fix). Local
    # vars only — startup["industry"]/["tech_cluster"] are left untouched, so
    # the original free-form values extraction produced stay visible in
    # raw_data=startup below for audit, same as always. A classification
    # failure (Ollama down, taxonomy misconfigured) leaves classified_at NULL
    # rather than blocking the insert — processing/reclassifier.py's backlog
    # pass picks it up later, exactly like any other unclassified legacy row.
    classified_industry, classified_cluster, classified_at = None, None, None
    classified_business_model, detected_is_gmbh = None, None
    # Skipped under pytest (PYTEST_CURRENT_TEST is set automatically by
    # pytest for every test) — classify_startup is a heavy structured-output
    # call (a 114-value enum grammar) that both slows the suite dramatically
    # (was ~5s, real classification calls made it exceed 2 minutes) and
    # queues behind whatever the live pipeline is doing on the same shared
    # Ollama/GPU. Every other call here (embeddings, matcher) stays real,
    # per this test suite's integration-testing philosophy — classification
    # is excluded purely for cost, not because it needs mocking. Test rows
    # simply keep classified_at=NULL, same as any other unclassified record,
    # and are purged before/after each test regardless.
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            from reasoning.qwen_client import qwen_client
            result = qwen_client.classify_startup(
                name, startup.get("one_liner") or "", startup.get("description") or ""
            )
            classified_industry = result.get("industry")
            classified_cluster = result.get("tech_cluster")
            classified_business_model = result.get("business_model")
            if classified_industry:
                classified_at = datetime.utcnow()
        except Exception as exc:
            logger.warning(f"[Storage] Classification failed for '{name}': {exc} — "
                           f"left for the reclassify backlog")

    # Phase Q1: GmbH detection is deterministic (no LLM, no Ollama call) —
    # unlike business_model above, it doesn't need the pytest skip and runs
    # unconditionally so test-created rows get it too.
    try:
        from processing.reclassifier import _detect_gmbh
        detected_is_gmbh = _detect_gmbh(
            name, startup.get("description"), startup.get("one_liner"), startup.get("address")
        )
    except Exception as exc:
        logger.warning(f"[Storage] GmbH detection failed for '{name}': {exc}")

    # stable_id is name-derived; two different same-named no-website companies
    # would collide on it — mint a fresh id if it's already taken. As of
    # Phase D-1, a same-name no-website RE-SIGHTING is caught upstream in
    # matcher.py (exact_same_record) before ever reaching this insert path —
    # so this branch firing now means a genuinely different company shares
    # this exact normalized name (or the matcher was bypassed some other
    # way). Logged so that case stays visible instead of silently minting a
    # new id, per the plan's disclosed-risk decision.
    insert_id = stable_id
    if db.query(Startup).filter(Startup.id == stable_id).first() is not None:
        import uuid as _uuid
        insert_id = str(_uuid.uuid4())
        logger.warning(
            f"[Storage] stable_id collision for '{name}' (id={stable_id}) — "
            f"minting a new id ({insert_id}) instead. Should be rare after "
            f"Phase D-1; investigate if this fires often."
        )

    row = Startup(
        id=insert_id,
        name=name,
        normalized_name=normalize_company_name(name),
        fingerprint=fingerprint,
        short_description=startup.get("one_liner"),
        description=startup.get("description"),
        website=website or None,
        contact_info=contact_raw or None,
        linkedin=linkedin_val,
        industry=classified_industry,
        sub_industry=startup.get("sub_industry"),
        tech_cluster=classified_cluster,
        classified_at=classified_at,
        business_model=classified_business_model,
        is_gmbh=detected_is_gmbh,
        country=startup.get("country"),
        city=startup.get("city"),
        address=startup.get("address"),
        funding_stage=startup.get("funding_stage"),
        founded_year=_safe_int(startup.get("founded_year")),
        employee_count=startup.get("employee_count"),
        tags=safe_string_list(startup.get("tags")),
        source=source,
        source_url=source_url,
        source_history=[source_entry],
        published_at=_parse_date(published_date),
        extracted_at=now,
        raw_data=startup,
        verification_status="unverified",
        verification_evidence=verification_evidence,
        source_excerpt=source_excerpt,
    )
    db.add(row)
    db.commit()
    logger.debug(f"[Storage] Inserted new master: {name}")
    return row


def _score_and_index(row, startup, vector, fingerprint, source, source_url,
                     published_date, db, qdrant_store, flag_modified):
    """Compute the deterministic score and upsert the master's vector to Qdrant."""
    from processing.scorer import compute_enrichment_score
    score_result = compute_enrichment_score(row)
    row.enrichment_score  = score_result.enrichment_score
    row.source_confidence = score_result.source_confidence
    row.score_tier        = score_result.score_tier
    row.score_breakdown   = score_result.score_breakdown
    row.last_enriched_at  = datetime.utcnow()
    flag_modified(row, "score_breakdown")
    db.commit()

    qdrant_store.upsert_startup(str(row.id), vector, {
        **startup,
        "id": str(row.id),
        "fingerprint": fingerprint,
        "source": source,
        "source_url": source_url,
        "published_date": published_date,
        "extracted_at": row.extracted_at.isoformat() if row.extracted_at else None,
        "enrichment_score": row.enrichment_score or 0.0,
        "source_confidence": row.source_confidence or 0.0,
        "score_tier": row.score_tier or "WEAK_SIGNAL",
        "verification_status": row.verification_status or "unverified",
        # Phase V-2: the row's CONTROLLED classification, not startup's
        # free-form extracted values — **startup above would otherwise leak
        # the pre-classification industry/tech_cluster into Qdrant even
        # though the Postgres row already holds the taxonomy-constrained ones.
        "industry": row.industry,
        "tech_cluster": row.tech_cluster,
        # Phase Q1/Q3: same reasoning — the row's current values, not
        # whatever (if anything) the free-form startup dict happened to
        # carry, so semantic search results (which render straight from
        # this Qdrant payload, not a fresh Postgres read) stay accurate.
        "business_model": row.business_model,
        "is_gmbh": row.is_gmbh,
        "interest_status": row.interest_status,
    })


# ── Provenance & scoring on an EXISTING master (auto — not startup data) ───────

def _append_source_history(master, source_entry, flag_modified) -> None:
    """Append this sighting to the master's source_history (audit log, not data)."""
    history = list(master.source_history or [])
    if source_entry.get("url") not in {e.get("url") for e in history}:
        history.append(source_entry)
        master.source_history = history
        flag_modified(master, "source_history")


def _rescore(master, source_url, db, flag_modified) -> None:
    """Refresh the master's derived score if a new source warrants it."""
    try:
        from processing.scorer import compute_enrichment_score, should_rescore
        if not should_rescore(master, source_url):
            return
        r = compute_enrichment_score(master)
        master.enrichment_score  = r.enrichment_score
        master.source_confidence = r.source_confidence
        master.score_tier        = r.score_tier
        master.score_breakdown   = r.score_breakdown
        master.last_enriched_at  = datetime.utcnow()
        flag_modified(master, "score_breakdown")
    except Exception as exc:
        logger.warning(f"[Storage] rescore skipped: {exc}")


def _backfill_source_excerpt(master, startup: dict, flag_modified) -> None:
    """
    Backfill Phase H-1's source_excerpt onto an existing master that doesn't
    have one yet (23 Jul follow-up to Phase D-1).

    Without this, a record flagged verification_status="flagged" with reason
    "no_source_excerpt" (everything ingested before H-1 shipped) could never
    actually be fixed by re-ingestion as the review-inbox notes promised: the
    exact_same_record path only ever called _append_source_history/_rescore,
    so a freshly-captured excerpt sitting right there in `startup` was read
    and then silently discarded on every no_op/staged_update outcome — the
    record stayed permanently unverifiable no matter how many times its
    source was re-crawled. This doesn't verify anything itself (that's still
    H-3's job) — it just stops throwing away the one thing H-3 needs to ever
    be able to.

    Never overwrites an existing excerpt (first-writer-wins is fine — the
    goal is only to escape the "nothing on file" trap, not to keep the
    excerpt fresh on every re-sighting).

    Also re-queues the record for a real check: processing/verifier.py's
    recheck only ever pulls verification_status="unverified" rows, so a
    record already sitting "flagged" (specifically for reason
    no_source_excerpt — see verifier.py's Phase A) would otherwise never be
    picked up again even with an excerpt now on file. Only resets status for
    THAT specific reason — a record flagged for an actual Layer-2 finding
    (a real contradiction) is left alone; that still needs a human, not an
    auto-reset.
    """
    if master.source_excerpt:
        return
    excerpt = startup.get("_source_excerpt")
    if not excerpt:
        return
    master.source_excerpt = excerpt
    grounding_note = startup.get("_grounding")

    was_no_source_flag = (
        master.verification_status == "flagged"
        and (master.verification_evidence or {}).get("reason") == "no_source_excerpt"
    )
    if was_no_source_flag:
        # The ONLY reason it was flagged no longer applies — re-queue it for
        # a real check instead of leaving it stuck "flagged" forever. Clear
        # the stale "no_source_excerpt" marker (replaced by the fresh
        # grounding note if H-1 found anything, else just cleared).
        master.verification_status = "unverified"
        master.verification_notes = None
        master.verified_at = None
        master.verification_evidence = {"h1_grounding": grounding_note} if grounding_note else None
        flag_modified(master, "verification_evidence")
    elif grounding_note and not master.verification_evidence:
        master.verification_evidence = {"h1_grounding": grounding_note}
        flag_modified(master, "verification_evidence")

    logger.info(
        f"[Storage] Backfilled source_excerpt onto existing master "
        f"'{master.name}' ({master.id}) from a re-sighting"
        + (" — re-queued for recheck (was flagged only for missing excerpt)" if was_no_source_flag else "")
    )


# ── Diff (meaningful change detection) ────────────────────────────────────────

# model attribute → incoming dict key
#
# industry/tech_cluster are DELIBERATELY excluded (29 Jul fix, was the
# dominant source of review-queue flood — 715 of 849 pending field_update
# reviews, 84%). Since Phase V-2, those two columns hold a controlled
# taxonomy value written by a dedicated classify_startup() pass — NOT the
# raw free-form string a re-extraction produces. Diffing the master's
# controlled value against the incoming's raw value meant almost every
# re-sighting of an existing record staged a spurious "conflict" (e.g.
# master.industry="AI & Machine Learning" vs incoming["industry"]="Fintech
# - ERP Automation" for the same company) — the reclassify backlog already
# keeps these fields correct on its own; there's nothing for a human to
# adjudicate here. sub_industry stays: it's still raw/uncontrolled, so
# raw-vs-raw comparison is valid for it.
_DIFF_FIELDS = {
    "short_description": "one_liner",
    "description": "description",
    "website": "website",
    "sub_industry": "sub_industry",
    "country": "country",
    "city": "city",
    "address": "address",
    "funding_stage": "funding_stage",
    "employee_count": "employee_count",
    "contact_info": "contact_info",
    # 29 Sep fix: added so the _LIST_FIELDS branch below actually runs.
    # `tags` was previously absent here, which made that branch unreachable
    # dead code — the legacy block further down staged every tags change as
    # a review regardless, creating 74 reviews in a single day that were all
    # lossless supersets. `tags` is a real ARRAY(String) column, so the
    # generic setattr loop in the caller applies it unmodified.
    "tags": "tags",
}
# Free-text fields where trivial rewording should NOT count as a change.
_TEXT_FIELDS = {"short_description", "description"}
# `tags` — a real column, so it's also in _DIFF_FIELDS above and goes
# through the generic loop's _LIST_FIELDS branch below. `founders` is NOT in
# _DIFF_FIELDS (it isn't a plain column — see the comment further down) and
# is handled in its own block; it's listed here only because it's the same
# union policy, documented in one place via field_policy.merge_list_field.
_LIST_FIELDS = {"tags", "founders"}

# Fields that are never staged for review. sub_industry is a free-form label
# that two extraction runs word differently, so every re-crawl produced a
# "conflict" that was really just paraphrase: 67 of 125 pending field reviews
# on 30 Sep, and a person rejected 58% of the 294 historic ones. Backtesting
# the model against those decisions gave 35% agreement (17 of 49 confident
# picks) — but the decisions themselves looked like queue-clearing, many
# rejecting a plausible label for an EMPTY field — so they prove nothing
# about the model either way. Nobody's judgement was being used. Owner
# decision 30 Sep: resolve it at write time. Empty -> fill it; set -> keep
# what is stored. A wrong label is a low-stakes, recoverable miss (the field
# is still in FieldChange history and in the next re-extraction).
_NEVER_STAGED_FIELDS = {"sub_industry"}


def _norm(v) -> str:
    return (str(v).strip().lower()) if v is not None else ""


def _text_changed(old: str, new: str) -> bool:
    """True only if two texts differ substantially (ignores minor rewording)."""
    if not old or not new:
        return bool(new) and not old  # blank→value counts; value→blank ignored
    try:
        from rapidfuzz import fuzz
        return fuzz.token_sort_ratio(old.lower(), new.lower()) < 90
    except ImportError:
        return _norm(old) != _norm(new)


def _diff_fields(master, incoming: dict, source: str, extracted_at_iso: str, db) -> tuple:
    """
    Compute the meaningful diff between an existing master and an incoming
    extraction. Returns (proposed_changes, auto_apply, risk_level).
      proposed_changes: {field: {old, new, incoming_source, incoming_extracted_at}}
                         — non-text fields with a real, non-trivial difference.
                         Still goes to a human via _create_review.
      auto_apply:        {field: value} — free-text fields resolved
                         deterministically by field_policy.better_freetext
                         (Phase Z, 12 Aug 2026). Never staged; the caller
                         writes these straight to the master.
      risk_level: "high" if any PROPOSED (non-text) field would overwrite a
                  populated value, else "low".
    Suppressed (previously human-rejected) values are dropped.

    WHY TEXT FIELDS LEFT THE STAGING PATH (12 Aug, owner): description/
    short_description were 63% of all new review-queue rows (996 of 1,591
    field proposals in one measured week), because every re-crawl reworded
    the LLM's prose just enough to clear the old similarity gate. Sampling
    those "conflicts" showed they were never competing facts, only
    different levels of DETAIL — and the newer wording was as often a
    downgrade as an upgrade (see field_policy.py's docstring for the two
    measured cases that shaped the rule). A human adjudicating "which
    wording is better" adds nothing a length-based rule can't — so this
    now resolves deterministically and never reaches the Review Inbox.
    """
    from processing.field_policy import (better_freetext, merge_list_field,
                                         norm_value, safe_string_list)

    proposed = {}
    auto_apply = {}
    high_risk = False

    for attr, key in _DIFF_FIELDS.items():
        new_val = incoming.get(key)
        if new_val is None or str(new_val).strip() == "":
            continue  # no new info
        old_val = getattr(master, attr, None)

        if attr in _TEXT_FIELDS:
            winner = better_freetext(old_val, new_val)
            old_s = "" if old_val is None else str(old_val).strip()
            if winner is None or winner == old_s:
                continue  # no meaningful change, or old is already the richer value
            auto_apply[attr] = winner
            continue

        if attr in _LIST_FIELDS:
            # Union instead of staging (23 Sep 2026). Measured on the live
            # queue first: all 517 pending list-field reviews — 462 tags, 55
            # founders — were lossless. 295 filled an empty field, 222 added
            # to an existing list, and not one proposed dropping a value.
            # None of them was a decision; a human was performing a union by
            # hand, 517 times. merge_list_field returns None when nothing new
            # arrived, so an unchanged re-crawl stages nothing at all — which
            # is what was re-flooding the queue after every sweep.
            merged = merge_list_field(old_val, new_val)
            if merged is not None:
                auto_apply[attr] = merged
            continue

        from processing.field_policy import is_noise_change
        if is_noise_change(attr, old_val, new_val):
            continue        # same website domain / one value containing the other

        if attr in _NEVER_STAGED_FIELDS:
            if new_val is not None and (old_val is None or str(old_val).strip() == ""):
                auto_apply[attr] = new_val          # a fill: nothing to disagree with
            continue                                # otherwise keep the stored value

        # norm_value (Phase Z-2) folds diacritics/casing and a small explicit
        # DE/EN synonym map (Germany/Deutschland, Munich/München, ...) so a
        # pure locale variant is never mistaken for new information — it was
        # re-staging on every single re-crawl before this.
        changed = norm_value(old_val, field=attr) != norm_value(new_val, field=attr)
        if not changed:
            continue
        if _is_value_suppressed(db, master.id, attr, str(new_val)):
            continue

        proposed[attr] = {
            "old": old_val, "new": new_val,
            "incoming_source": source, "incoming_extracted_at": extracted_at_iso,
        }
        if old_val not in (None, "", []):
            high_risk = True

    # founders — same union-not-staging rule as _LIST_FIELDS above, but
    # handled separately because `Startup.founders` is a relationship to the
    # Founder table, not a plain column: `getattr(master, "founders")` would
    # return ORM objects, not strings, and a blind `setattr` in the caller
    # would corrupt the relationship. The list actually lives in
    # `raw_data["founders"]`, so the merged result is carried through
    # `auto_apply["founders"]` and the caller special-cases it (mirroring
    # reviews._apply_field_updates and drain_list_field_reviews.py).
    inc_founders = safe_string_list(incoming.get("founders"))
    if inc_founders:
        cur_founders = safe_string_list((master.raw_data or {}).get("founders"))
        merged_founders = merge_list_field(cur_founders, inc_founders)
        if merged_founders is not None:
            auto_apply["founders"] = merged_founders

    return proposed, auto_apply, ("high" if high_risk else "low")


# ── Suppression (human-reject memory) ─────────────────────────────────────────

def _not_expired(model):
    """SQL condition: a suppression that still applies. Machine-created ones
    lapse (SuppressedMatch.expires_at); NULL means permanent."""
    from sqlalchemy import or_
    return or_(model.expires_at.is_(None), model.expires_at > datetime.utcnow())


def _is_known_different(db, master_id, other_id) -> bool:
    from database.models import SuppressedMatch
    if not master_id or not other_id:
        return False
    return db.query(SuppressedMatch).filter(
        SuppressedMatch.kind == "known_different",
        _not_expired(SuppressedMatch),
        SuppressedMatch.master_id.in_([master_id, other_id]),
        SuppressedMatch.other_id.in_([master_id, other_id]),
    ).first() is not None


def _is_value_suppressed(db, master_id, field, value) -> bool:
    from database.models import SuppressedMatch
    return db.query(SuppressedMatch).filter(
        SuppressedMatch.kind == "rejected_value",
        _not_expired(SuppressedMatch),
        SuppressedMatch.master_id == master_id,
        SuppressedMatch.field == field,
        SuppressedMatch.value == value,
    ).first() is not None


# ── Review creation ───────────────────────────────────────────────────────────

def _has_equivalent_pending_review(db, *, review_type, master_id, incoming_name) -> bool:
    """
    True if a pending possible_duplicate/anomaly review already covers this
    exact pair for this master (Phase D-1, 22 Jul) — an existing pending
    review of the same type whose incoming_name normalizes the same.

    field_update coverage is checked per-field by _uncovered_fields instead
    (Phase Y-3, 5 Aug) — see that function's docstring for why a whole-dict
    equality check here let the same startup accumulate dozens of pending
    reviews.
    """
    from database.models import DuplicateReview

    q = db.query(DuplicateReview).filter(
        DuplicateReview.master_id == master_id,
        DuplicateReview.review_type == review_type,
        DuplicateReview.status == "pending",
    )
    norm_name = normalize_company_name(incoming_name or "")
    return any(
        normalize_company_name(existing.incoming_name or "") == norm_name
        for existing in q.all()
    )


def _has_conflicting_pending_fill(db, master_id, field, new_val) -> bool:
    """
    True if a PENDING field_update review already proposes a DIFFERENT value
    for this (master, field) than `new_val`.

    Multi-candidate safety guard (Phase Z, 12 Aug 2026). The 12 Aug review-
    queue cleanup script auto-applied "empty old field" fills by trusting
    each review's own frozen `old` snapshot in isolation — where several
    pending reviews existed for the same (master, field) with DIFFERENT
    proposed values (the same true "field is empty" fact rediscovered by
    repeated ingestion runs, each with its own answer), it silently
    overwrote the field on every pass, last one processed winning by
    accident of query order. 130 fields across 92 startups were affected
    (see scripts/revert_multi_candidate_clobbers.py for the full post-
    mortem and remedy).

    When this returns True, the caller must NOT auto-apply — leave the
    field in `proposed_changes` so GET /reviews/grouped (which already
    dedupes multiple pending proposals for one (master, field) into a
    candidate list) surfaces every option for a human to pick between.
    """
    from processing.field_policy import norm_value
    from database.models import DuplicateReview

    pending = (
        db.query(DuplicateReview)
        .filter(DuplicateReview.master_id == master_id,
               DuplicateReview.review_type == "field_update",
               DuplicateReview.status == "pending")
        .all()
    )
    target = norm_value(new_val)
    for r in pending:
        existing = ((r.proposed_changes or {}).get(field) or {}).get("new")
        if existing is not None and norm_value(existing) != target:
            return True
    return False


def _uncovered_fields(db, master_id, proposed_changes: dict) -> dict:
    """
    Phase Y-3 (5 Aug, review-inbox-flooding audit). Per-field coverage check
    for field_update proposals, replacing a whole-dict equality guard that
    let the same startup accumulate dozens of pending reviews.

    Measured live: 1,090 pending field_update reviews covered only 355
    distinct startups — 223 startups had more than one pending review (Bliro
    had 11, Omegga and Alqem 18 each). The old check compared the ENTIRE
    {field: new_value} dict with strict ==, which two things routinely
    defeated on every re-crawl of the same source page:
      1. Wording drift — "Blickfeld builds..." vs "Blickfeld develops..." are
         unequal strings for the same fact.
      2. Different field sets — run A proposes {description, city}, run B
         proposes {description} alone; whole-dict equality fails on ANY set
         difference, so a 90%-identical proposal still got its own row.

    This checks EACH field independently: a field is "covered" when an
    existing pending review already proposes that field with a near-
    identical value — reusing _text_changed (the same rapidfuzz
    token_sort_ratio < 90 bar _diff_fields already uses against the
    master's OWN value) for the free-text fields, and _norm equality for
    everything else. founders/tags are additive UNION lists (see
    _diff_fields), so exact-list equality is the correct test there — a
    genuinely different founder name changes the union and must survive.

    Returns proposed_changes with covered fields dropped (owner's "keep
    genuinely new values" — a materially different value always survives
    and gets staged, same as before).
    """
    from database.models import DuplicateReview
    from processing.field_policy import norm_value

    if not proposed_changes:
        return {}

    pending = (
        db.query(DuplicateReview)
        .filter(
            DuplicateReview.master_id == master_id,
            DuplicateReview.review_type == "field_update",
            DuplicateReview.status == "pending",
        )
        .all()
    )
    if not pending:
        return proposed_changes

    surviving = {}
    for field, change in proposed_changes.items():
        new_val = change.get("new")
        covered = False
        for r in pending:
            existing_new = ((r.proposed_changes or {}).get(field) or {}).get("new")
            if existing_new is None:
                continue
            if field in _TEXT_FIELDS:
                same = not _text_changed(_norm(existing_new), str(new_val))
            elif field in ("founders", "tags"):
                same = existing_new == new_val
            else:
                # Phase Z-2 (12 Aug): diacritic/locale-fold so "München" vs
                # "Munich" (already staged by different runs) is recognised
                # as the same fact, not two competing pending proposals.
                same = norm_value(existing_new) == norm_value(new_val)
            if same:
                covered = True
                break
        if not covered:
            surviving[field] = change
    return surviving


def _create_review(db, *, review_type, master, incoming_row, incoming_data,
                   proposed_changes, evidence, risk_level, confidence, source, run_id) -> None:
    """
    Create a staged review row. Never raises (a review failure must not fail
    the upsert). Idempotent (Phase D-1): skips if an equivalent pending
    review already exists for this master, so re-ingestion never stacks
    duplicate review items.
    """
    try:
        from database.models import DuplicateReview

        # Minimum-evidence tagging (4 Aug, review-inbox-flooding audit):
        # possible_duplicate/anomaly reviews between two records that are
        # BOTH bare (no description, no website on either side) get tagged
        # evidence_level="minimal" in the evidence blob — never suppressed
        # (a human can still genuinely want to merge two bare stubs), just
        # marked so the dashboard can filter/bulk-triage them separately
        # from reviews with real content to weigh. Audited the live backlog
        # 4 Aug: 107 of 261 pending possible_duplicate reviews were exactly
        # this shape. field_update reviews aren't tagged — "two entities'
        # evidence" doesn't apply to a single record's own field change.
        if review_type in ("possible_duplicate", "anomaly"):
            master_bare = master is not None and not master.description and not master.website
            incoming_bare = not ((incoming_data or {}).get("description") or (incoming_data or {}).get("website"))
            evidence = {**(evidence or {}), "evidence_level": "minimal" if (master_bare and incoming_bare) else "normal"}

        if master is not None:
            if review_type == "field_update":
                # Every path that stages a field change comes through here —
                # ingest and web verification both — so this is where a field
                # that is never staged (see _NEVER_STAGED_FIELDS) is dropped.
                proposed_changes = {f: c for f, c in (proposed_changes or {}).items()
                                    if f not in _NEVER_STAGED_FIELDS}
                if not proposed_changes:
                    return
                # Phase Y-3: drop fields already covered by a pending review
                # for this master, keep only genuinely new/changed ones.
                surviving = _uncovered_fields(db, master.id, proposed_changes)
                if not surviving:
                    logger.debug(
                        f"[Storage] All proposed field(s) for '{master.name}' "
                        f"already covered by a pending review — skipping"
                    )
                    return
                if surviving != proposed_changes:
                    dropped = set(proposed_changes) - set(surviving)
                    logger.debug(
                        f"[Storage] '{master.name}': dropped already-covered "
                        f"field(s) {dropped}, staging only {set(surviving)}"
                    )
                proposed_changes = surviving
                # Risk is per-field ("would this overwrite a populated value?")
                # so it must be recomputed from whichever fields survived —
                # a review that started high-risk but lost its only high-risk
                # field to the coverage filter must not stay marked high.
                risk_level = "high" if any(
                    field not in ("founders", "tags") and change.get("old") not in (None, "", [])
                    for field, change in proposed_changes.items()
                ) else "low"
            elif _has_equivalent_pending_review(
                db, review_type=review_type, master_id=master.id,
                incoming_name=(incoming_data.get("name") or "").strip(),
            ):
                logger.debug(
                    f"[Storage] Skipping duplicate {review_type} review for "
                    f"'{master.name}' — an equivalent pending review already exists"
                )
                return

        review = DuplicateReview(
            review_type=review_type,
            master_id=master.id if master is not None else None,
            master_name=master.name if master is not None else None,
            incoming_id=incoming_row.id if incoming_row is not None else None,
            incoming_name=(incoming_data.get("name") or "").strip(),
            incoming_data=incoming_data,
            proposed_changes=proposed_changes,
            evidence=evidence,
            risk_level=risk_level,
            confidence=confidence,
            source=source,
            run_id=run_id,
            status="pending",
        )
        db.add(review)
        db.flush()
        logger.info(f"[Storage] Staged {review_type} review "
                    f"('{review.incoming_name}' ~ '{review.master_name}', risk={risk_level})")
    except Exception as exc:
        logger.error(f"[Storage] Failed to record review: {exc}")


# ── Misc helpers ──────────────────────────────────────────────────────────────

def _sanitize_for_column(field: str, value):
    """
    Make a proposed value safe to write to `Startup.<field>`, or reject it.

    Returns (ok, cleaned_value). ok=False means the caller must SKIP this
    field (never write garbage, never crash the whole approve/merge).

    Shared by every path that writes an LLM-sourced value onto an existing
    master outside the initial insert: reviews.py's field_update approve
    (_apply_field_updates) and the possible_duplicate/anomaly merge path
    below (_fill_empty_fields) — both can receive a raw extraction value
    that violates the target column's constraints (prose stuffed into a
    varchar(50), a sentence where an int is expected). Two seen live:
      - founded_year (Integer): "2023 (implied by 'start-up journey began'
        ...)"  -> InvalidTextRepresentation (28 Jul)
      - funding_stage (varchar 50): "$13.7 billion in venture capital
        (valuation over $40 billion)"  -> StringDataRightTruncation (29 Jul,
        via the field_update path; _fill_empty_fields carried the same
        unguarded exposure via the merge path until this was shared here)
    """
    import re
    from sqlalchemy import Integer as SAInteger
    from database.models import Startup

    col = Startup.__table__.columns.get(field)
    if col is None:
        return True, value  # not a plain scalar column (founders/tags handled by caller)
    if value is None:
        return True, None

    # Integer columns → must be a real int; extract one or reject.
    if isinstance(col.type, SAInteger):
        if isinstance(value, int):
            return True, value
        # founded_year wants a plausible year specifically; other ints, any integer.
        pattern = r"\b(1[89]\d{2}|20\d{2})\b" if field == "founded_year" else r"-?\d+"
        m = re.search(pattern, str(value))
        return (True, int(m.group())) if m else (False, None)

    # String columns with a declared length → reject anything that wouldn't
    # fit. A value that long is the LLM stuffing prose into a typed field;
    # truncating it to the limit would store a garbage fragment, so skip it.
    length = getattr(col.type, "length", None)
    if length is not None and len(str(value)) > length:
        return False, None

    return True, value


_SUBSTANTIVE_INCOMING_FIELDS = (
    "one_liner", "description", "website", "industry", "city",
    "funding_stage", "employee_count",
)


def _is_empty_incoming(startup: dict) -> bool:
    """
    True if an incoming extraction carries nothing beyond a name — the shape
    an RSS "roundup" article produces (e.g. deutsche-startups.de's "5 neue
    Startups: X, Y, Z…", which correctly names real, already-tracked
    companies but supplies zero individual facts about any of them). Used by
    upsert_startup's possible_duplicate auto-merge gate — see the module
    docstring for the full policy and why it's gated to risk_level=="high"
    on top of this.
    """
    from processing.field_policy import is_empty
    return all(is_empty(startup.get(f)) for f in _SUBSTANTIVE_INCOMING_FIELDS)


def _is_bare_master(master) -> bool:
    """
    True if the EXISTING master has no substantive data of its own either.

    This is the other half of the auto-merge gate, and it's load-bearing:
    Phase J-2 (4 Aug, review-inbox-flooding audit) established that a
    possible_duplicate between two bare stubs — no description, no website
    on EITHER side, e.g. "HBC Campus 1" / "HBC Campus 2" — must never be
    silently resolved, because a bare master's rich-looking name similarity
    proves nothing: two genuinely different numbered variants of the same
    base name (Campus 1 vs Campus 2, Building A vs Building B) hit the exact
    same "high" identity-confidence tier as two mentions of the SAME real
    company would. Only when the MASTER already carries independent,
    verified substance is a "nothing new here" incoming stub actually safe
    to fold in without a human ever looking — the master's own data is what
    confirms it's a real, singular, already-understood entity, not just a
    name pattern.
    """
    from processing.field_policy import is_empty
    return all(
        is_empty(getattr(master, col, None))
        for col in ("short_description", "description", "website",
                    "industry", "city", "funding_stage", "employee_count")
    )


def _fill_empty_fields(existing, new_data: dict) -> None:
    """
    Copy fields from new_data into an existing Startup row only when the
    current value is None or empty. Never overwrites populated data.
    Used by the reviews approve-path and scripts/dedup_sweep.py.
    """
    field_map = {
        "short_description": "one_liner",
        "description": "description",
        "website": "website",
        "industry": "industry",
        "sub_industry": "sub_industry",
        "tech_cluster": "tech_cluster",
        "country": "country",
        "city": "city",
        "address": "address",
        "funding_stage": "funding_stage",
        "employee_count": "employee_count",
        "contact_info": "contact_info",
        "linkedin": "linkedin",
    }
    for model_field, dict_key in field_map.items():
        current = getattr(existing, model_field, None)
        incoming = new_data.get(dict_key)
        if current or not incoming:
            continue
        ok, cleaned = _sanitize_for_column(model_field, incoming)
        if not ok:
            logger.warning(
                f"[Storage] Skipping field '{model_field}' on merge fill for "
                f"'{existing.name}': value doesn't fit the column ({incoming!r})"
            )
            continue
        setattr(existing, model_field, cleaned)

    if not existing.founded_year and new_data.get("founded_year"):
        ok, cleaned = _sanitize_for_column("founded_year", new_data["founded_year"])
        if ok:
            existing.founded_year = cleaned

    if new_data.get("tags"):
        from processing.field_policy import safe_string_list
        current_tags = set(safe_string_list(existing.tags))
        new_tags = set(safe_string_list(new_data["tags"]))
        if new_tags - current_tags:
            existing.tags = list(current_tags | new_tags)


def _safe_int(value) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _parse_date(date_str: Optional[str]) -> Optional[datetime]:
    if not date_str:
        return None
    try:
        return datetime.fromisoformat(date_str)
    except Exception:
        return None
