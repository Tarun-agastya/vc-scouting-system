from sqlalchemy import (
    Column, String, DateTime, Float, Integer,
    Text, JSON, ForeignKey, Boolean, UniqueConstraint
)
from sqlalchemy.dialects.postgresql import UUID, ARRAY
from sqlalchemy.orm import relationship, declarative_base
import uuid
from datetime import datetime

Base = declarative_base()


class Startup(Base):
    __tablename__ = "startups"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False, index=True)
    website = Column(String(500))
    description = Column(Text)
    short_description = Column(String(500))

    # Categorization
    industry = Column(String(100), index=True)
    sub_industry = Column(String(100))
    tech_cluster = Column(String(200))
    tags = Column(ARRAY(String))
    business_model = Column(String(100))

    # Location
    country = Column(String(100), index=True)
    city = Column(String(100))
    region = Column(String(100))
    address = Column(String(500))

    # Funding
    funding_stage = Column(String(50), index=True)
    total_funding_usd = Column(Float)
    last_funding_date = Column(DateTime)

    # Publication tracking
    published_at = Column(DateTime, nullable=True)   # the source article/newsletter's own date
    extracted_at = Column(DateTime, nullable=True)   # when THIS pipeline captured the record (date + time)

    # Company details
    founded_year = Column(Integer)
    # The year's proof (processing/founding_year.py, 22 Dec 2026): proven |
    # likely | conflict | not_found | manual; NULL = not checked yet. Changing
    # the year anywhere else clears the status (_founding_year_changed below).
    founded_year_status     = Column(String(12), nullable=True, index=True)
    founded_year_source_url = Column(String(1000), nullable=True)
    founded_year_evidence   = Column(JSON, nullable=True)      # {"quote", "seen": {year: [sites]}}
    founded_year_checked_at = Column(DateTime, nullable=True)
    employee_count = Column(String(50))

    # Source tracking
    source = Column(String(200))
    source_url = Column(String(500))
    source_type = Column(String(100))

    # Source attribution history — never overwritten, only appended
    # Format: [{"source": "...", "url": "...", "date": "..."}, ...]
    source_history = Column(JSON, default=list)

    # Deduplication identity
    normalized_name = Column(String(255), index=True)
    fingerprint = Column(String(64), unique=True, nullable=True, index=True)

    # Contact
    contact_info = Column(String(500))
    linkedin = Column(String(500))

    # Enrichment tracking
    enrichment_score  = Column(Float, default=0.0)
    source_confidence = Column(Float, default=0.0)    # Phase 3: extraction trust score
    score_tier        = Column(String(50), nullable=True, index=True)  # Phase 3: tier label
    score_breakdown   = Column(JSON, nullable=True)   # Phase 3: explainable breakdown
    last_enriched_at  = Column(DateTime, nullable=True)

    # Verification / recheck state (Phase H-2/H-3) — a record's TRUST state,
    # distinct from enrichment_score (which measures completeness, not
    # truthfulness). Every record starts "unverified"; a Phase H-3 recheck
    # pass (deterministic re-ground + LLM deep-recheck against source_excerpt)
    # sets it to "verified" (no unsupported claims found) or "flagged" (a
    # field contradicted its own source text). Never auto-corrected —
    # flagged records wait for a human, consistent with the S-3b model.
    verification_status   = Column(String(20), default="unverified", index=True)  # unverified | verified | flagged
    verification_notes    = Column(Text, nullable=True)   # human/LLM-readable recheck summary
    verification_evidence = Column(JSON, nullable=True)   # per-field grounded/nulled/flagged detail
    verified_at            = Column(DateTime, nullable=True)
    source_excerpt          = Column(Text, nullable=True)  # the extraction chunk this record came from (Phase H-1)

    # Controlled-taxonomy classification (Phase V-2) — industry/tech_cluster
    # ABOVE are the live, displayed values, constrained to config/taxonomy.yaml
    # once classified_at is set. NULL means this record still has whatever
    # free-form value extraction produced (pre-V-2 legacy, or ingest-time
    # classification failed) and is eligible for processing/reclassifier.py's
    # backlog pass. The original free-form values are preserved in raw_data
    # ("original_industry"/"original_tech_cluster") for audit, never lost.
    classified_at          = Column(DateTime, nullable=True, index=True)

    # Priority scouting signals (Phase Q1, 29 Jul) — B2B and GmbH startups are
    # the owner's stated priority; B2C/non-GmbH are never hidden or excluded,
    # just ranked lower (same soft-deprioritize philosophy as Phase P-1's
    # priority theses, applied here as a blanket criterion). business_model
    # is classified by the same taxonomy LLM call as industry/tech_cluster
    # (reuses classified_at as its own resumability marker — no separate
    # backlog tracking needed); is_gmbh is a cheap deterministic
    # name/description/address check, no LLM involved.
    is_gmbh = Column(Boolean, nullable=True, index=True)

    # Manual interest marking (Phase Q3, 29 Jul) — a human decision, never
    # auto-set. NULL = unset (the default). Startups marked "not_interested"
    # are NEVER hidden from Browse by default — only badged/filterable, same
    # never-hide-data philosophy as everything else in this pipeline.
    interest_status = Column(String(20), nullable=True, index=True)  # interested | not_interested | NULL
    # Contact email (U4, processing/contact_finder.py): a role address
    # (info@, kontakt@ …) the startup publishes on its own site, with the page
    # it was read from. Never guessed. contact_status: found | none (nothing
    # published) | manual (typed by a person) | removed (a person removed it —
    # the finder never fills it again).
    contact_email = Column(String(254), nullable=True)
    contact_source_url = Column(String(1000), nullable=True)
    contact_status = Column(String(12), nullable=True)
    contact_checked_at = Column(DateTime, nullable=True)
    # Website watch (U5, processing/site_watch.py): ok | redirect | dead.
    # "dead" only after two failed weekly checks in a row.
    website_status = Column(String(12), nullable=True)
    website_checked_at = Column(DateTime, nullable=True)
    website_fail_streak = Column(Integer, default=0)

    # AI-generated insights
    ai_summary = Column(Text)
    investment_thesis = Column(Text)
    strengths = Column(JSON)
    weaknesses = Column(JSON)

    # Vector DB reference
    embedding_id = Column(String(100))

    # Metadata
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    raw_data = Column(JSON)

    # Relationships
    founders = relationship("Founder", back_populates="startup", cascade="all, delete-orphan")
    funding_rounds = relationship("FundingRound", back_populates="startup", cascade="all, delete-orphan")


class Founder(Base):
    __tablename__ = "founders"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    startup_id = Column(UUID(as_uuid=True), ForeignKey("startups.id", ondelete="CASCADE"))

    name = Column(String(255), nullable=False)
    role = Column(String(100))
    linkedin_url = Column(String(500))
    bio = Column(Text)
    background = Column(String(200))

    created_at = Column(DateTime, default=datetime.utcnow)

    startup = relationship("Startup", back_populates="founders")


class FundingRound(Base):
    __tablename__ = "funding_rounds"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    startup_id = Column(UUID(as_uuid=True), ForeignKey("startups.id", ondelete="CASCADE"))

    round_type = Column(String(50))  # Pre-seed, Seed, Series A, etc.
    amount_usd = Column(Float)
    date = Column(DateTime)
    investors = Column(JSON)  # List of investor names
    lead_investor = Column(String(255))

    created_at = Column(DateTime, default=datetime.utcnow)

    startup = relationship("Startup", back_populates="funding_rounds")


class Investor(Base):
    __tablename__ = "investors"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False, index=True)
    type = Column(String(100))  # VC, Angel, Family Office, Corporate

    focus_industries = Column(ARRAY(String))
    focus_stages = Column(ARRAY(String))
    focus_regions = Column(ARRAY(String))

    description = Column(Text)
    website = Column(String(500))
    thesis = Column(Text)

    # Vector DB reference
    embedding_id = Column(String(100))

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ScoutingSession(Base):
    __tablename__ = "scouting_sessions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    query = Column(Text, nullable=False)
    filters = Column(JSON)
    results = Column(JSON)
    result_count = Column(Integer)
    source = Column(String(100))  # discord, api, manual

    created_at = Column(DateTime, default=datetime.utcnow)


class NewsletterEntry(Base):
    __tablename__ = "newsletter_entries"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    subject = Column(String(500))
    sender = Column(String(255))
    received_at = Column(DateTime)
    raw_text = Column(Text)
    extracted_startups = Column(JSON)
    startup_count = Column(Integer, default=0)
    processed = Column(Boolean, default=False)

    created_at = Column(DateTime, default=datetime.utcnow)


class DuplicateReview(Base):
    """
    A data-stewardship review item (Phase S-3b). The pipeline NEVER auto-merges
    or auto-overwrites; instead every change to an existing master and every
    possible-duplicate is staged here for a human to approve/reject in the
    dashboard "Review Inbox". The incoming data is never lost.

    review_type:
      field_update       — the same master, but a field changed. `master_id` is
                           the record; `proposed_changes` is the diff. The master
                           is NOT modified until a human approves. `incoming_id`
                           is NULL (no separate row — it's the same startup).
      possible_duplicate — an incoming record resembles an existing master but
                           identity is not exact. Incoming was inserted as its
                           own master (`incoming_id`), the pair is flagged.
      anomaly            — layers contradict (e.g. shared/multi-tenant domain +
                           mismatched name/founders). Handled like possible_duplicate.

    status transitions:
      pending  → approved  (field_update → apply diff to master; duplicate → merge rows)
      pending  → rejected  (discard; record suppression so it isn't re-flagged)
      pending  → deleted   (neither merge nor keep — permanently remove the
                            master and/or incoming record itself; 23 Jul)
    """
    __tablename__ = "duplicate_reviews"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    review_type = Column(String(30), default="possible_duplicate", index=True)

    # The existing master this review concerns
    master_id   = Column(UUID(as_uuid=True), index=True)
    master_name = Column(String(255))

    # The incoming record. incoming_id is set only for possible_duplicate/anomaly
    # (where incoming was inserted as its own row); NULL for field_update.
    incoming_id   = Column(UUID(as_uuid=True), nullable=True, index=True)
    incoming_name = Column(String(255))
    incoming_data = Column(JSON)        # full incoming extraction (apply on approval, no re-scrape)

    # For field_update: {field: {old, new, incoming_source, incoming_extracted_at}}
    proposed_changes = Column(JSON)
    evidence         = Column(JSON)     # full per-signal scorecard (all signals separately)
    risk_level       = Column(String(20), default="low", index=True)  # low | high | anomaly
    confidence       = Column(Float)    # aggregate score (ordering only, not a gate)
    llm_explanation  = Column(Text, nullable=True)  # nightly prose summary of evidence — NOT a verdict

    # Provenance of the incoming observation
    source  = Column(String(200))
    run_id  = Column(String(64), nullable=True)

    status     = Column(String(30), default="pending", index=True)  # pending | approved | rejected | deleted
    #   | checking (a legitimacy_check not yet judged overnight — not shown in the inbox)

    created_at  = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)


class SuppressedMatch(Base):
    """
    Records human 'reject' decisions so the same thing is not re-flagged on
    every twice-weekly sweep (Phase S-3b volume guardrail).

    kind:
      known_different — a (master_id, other_id) pair a human confirmed are
                        different companies; the matcher must not flag them again.
      rejected_value  — a (master_id, field, value) a human rejected; an
                        identical future proposal is auto-suppressed.
    """
    __tablename__ = "suppressed_matches"

    id   = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind = Column(String(30), index=True)

    master_id = Column(UUID(as_uuid=True), index=True)
    other_id  = Column(UUID(as_uuid=True), nullable=True, index=True)  # known_different
    field     = Column(String(100), nullable=True)                     # rejected_value
    value     = Column(Text, nullable=True)                            # rejected_value

    created_at = Column(DateTime, default=datetime.utcnow)
    # Set only on suppressions a MACHINE created (resolver, adjudicator).
    # A person's rejection is permanent — they looked and decided. A model's
    # "keep the stored value" is a judgement from the data as it was that
    # night, and if the stored value was stale it would otherwise block the
    # correct one for ever. After this date the suppression stops applying
    # and the change is proposed again. NULL = permanent.
    expires_at = Column(DateTime, nullable=True, index=True)


class FieldChange(Base):
    """
    One row per field that actually changed on a startup.

    `source_history` records WHERE a record was seen; this records WHAT
    changed about it. Nothing kept that before — the detail panel could show
    a value but never how it got there, which is the first question anyone
    asks when a value looks wrong.

    Captured by a single SQLAlchemy flush hook rather than by instrumenting
    each writer (see processing/change_log.py). Adding a logging call to every
    place that writes a field guarantees that one day someone adds a writer
    and forgets, and the gap is invisible — the history just quietly stops
    being complete.

    Values are stored as text, JSON-encoded when the field holds a list or a
    dict, and truncated. This is a human-readable audit trail, not a backup:
    restoring a record is MergeSnapshot's job.
    """
    __tablename__ = "field_changes"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    startup_id = Column(UUID(as_uuid=True), index=True)

    field     = Column(String(80), index=True)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)

    # What caused it: crawl | newsletter | review | merge | undo | manual |
    # web_verify | system. Free text rather than an enum so a new caller can
    # attribute itself without a migration.
    source = Column(String(40), index=True)
    detail = Column(Text, nullable=True)        # source url, review id, run id

    # The person who made it (their sign-in email; "owner" on rows from before
    # Dec 2026, when the Mac needed no sign-in); empty for HubDrive's own
    # changes (processing/actor.py, 24 Nov 2026).
    changed_by = Column(String(254), nullable=True, index=True)
    changed_at = Column(DateTime, default=datetime.utcnow, index=True)


class MergeSnapshot(Base):
    """
    Everything needed to put a merge back the way it was.

    Written BEFORE a merge touches anything, because the alternative is not
    recoverable: merging deletes the losing record and its Qdrant point, and
    overwrites fields on the keeper. Nothing in the old fill-blanks merge could
    be undone at all.

    This exists so field-level merge can be offered safely. Letting a human
    choose per field which value wins is precisely what removes the old
    merge's accidental safety — it could only ever fill EMPTY fields, so it
    could not destroy anything. Replacing a populated value is the whole point
    of the feature, and it needs a way back.

    loser_row      the deleted record, whole, as a JSON dict — enough to
                   recreate the row exactly, including its id. Ids here are
                   derived from name+website rather than random, so a restored
                   record comes back with the SAME id and every reference to
                   it still resolves.
    keeper_before  only the keeper fields the merge actually changed, with
                   their prior values. Storing just the diff keeps undo honest:
                   restoring cannot clobber an edit made to some unrelated
                   field after the merge.
    choices        {field: "keeper" | "incoming"} as decided, kept for the
                   audit trail and so the UI can show what was picked.

    Pruned after settings.merge_undo_days; undone_at marks one already
    reversed, which is never offered again.
    """
    __tablename__ = "merge_snapshots"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    keeper_id = Column(UUID(as_uuid=True), index=True)
    loser_id  = Column(UUID(as_uuid=True), index=True)
    keeper_name = Column(String(300))
    loser_name  = Column(String(300))

    loser_row     = Column(JSON, default=dict)
    keeper_before = Column(JSON, default=dict)
    choices       = Column(JSON, default=dict)

    review_id  = Column(UUID(as_uuid=True), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    undone_at  = Column(DateTime, nullable=True)


class ResolverRun(Base):
    """
    One row per nightly resolver/researcher run (Phase 4, plans/
    REVIEW_INBOX_AUTONOMY_PLAN.md).

    Why this exists: ScoutController keeps its run history in an in-memory
    OrderedDict (processing/scout_controller.py), and the API runs under
    launchd with KeepAlive=true — so a crash-restart silently erases the
    record of what an unattended decider actually did. That is tolerable for
    ingestion, which is idempotent and re-runs on its own schedule; it is not
    tolerable for something closing review rows, where "what happened last
    night" needs to survive the process that ran it. Every individual
    auto-close is already independently traceable through SuppressedMatch
    and FieldChange — this table makes the RUN itself reconstructable too,
    which is what the dashboard card and the press-digest heartbeat read.

    kind: "resolve" (Phase 2, field/duplicate adjudication) or "research"
    (Phase 3, the web-search loop) — the two jobs run on different triggers
    and it matters which one a row describes.

    stats holds the full breakdown dict resolve_pending()/research_pending()
    already return (keep_current, prefers_proposal, none_fit, unavailable,
    budget_exhausted, ...) — named columns below cover only the handful of
    numbers the dashboard/heartbeat actually surface; stats is the complete
    record for anyone digging further.
    """
    __tablename__ = "resolver_runs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind = Column(String(20), index=True)          # "resolve" | "research"

    started_at  = Column(DateTime, default=datetime.utcnow, index=True)
    finished_at = Column(DateTime, nullable=True)

    judged        = Column(Integer, default=0)     # groups/reviews the model actually judged
    auto_closed   = Column(Integer, default=0)
    left_pending  = Column(Integer, default=0)      # judged but not closed (winner/same_company/none_fit/low-conf)
    unavailable   = Column(Integer, default=0)      # model call failed or gave an unusable response
    searches_used = Column(Integer, nullable=True)  # research runs only

    model = Column(String(80), nullable=True)
    error = Column(Text, nullable=True)             # set only if the run stopped early
    stats = Column(JSON, default=dict)


class DecisionAudit(Base):
    """
    One row each time a human settles a review the model had an opinion on —
    the evidence for how far the model can be trusted, per field (A4 of the
    autonomy plan).

    Without this there is no way to ever hand the resolver more autonomy
    responsibly: "it seems right" is not a number. With it, a field earns
    auto-apply only when humans have agreed with the model's high-confidence
    picks on that field often enough over enough decisions
    (processing/trust.py), and loses it again the moment they stop.

    Written by one before_flush hook on DuplicateReview, not by each resolve
    path — there are five human ones and a sixth added later would silently
    fall out of the ledger. Only reviews closed by a PERSON are recorded;
    anything the resolver or auto-merge closed carries an `auto_*` marker in
    evidence and is skipped, so the model never grades its own homework.

    verdict: "prefer" (model wanted a proposed value) | "keep" (model wanted
    the stored value). none_fit is never recorded — it makes no claim.
    """
    __tablename__ = "decision_audits"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    review_id = Column(UUID(as_uuid=True), index=True)
    master_id = Column(UUID(as_uuid=True), index=True)
    field = Column(String(80), index=True)
    verdict = Column(String(12))
    confidence = Column(String(10))
    agreed = Column(Boolean, default=False)
    decided_at = Column(DateTime, default=datetime.utcnow, index=True)
    # "live" = a person settled a review the model had judged. "backtest" =
    # the model was run, after the fact, over a review a person had already
    # settled (scripts/backtest_trust.py). Kept distinct so the ledger can
    # always be audited and recomputed without the backtest.
    source = Column(String(12), default="live")


class SiteProfile(Base):
    """
    Learned per-source extraction strategy (Phase R-2, 31 Jul — self-adapting
    web extraction). What Phase R-1's structural inspector (and, from R-3, the
    cached LLM strategist) concluded about a page's shape, kept in the
    database rather than written back into config/sources.yaml — sources.yaml
    stays strictly human-authored; probing must never silently overwrite a
    hand edit, and a site redesign must be noticeable without a code change.

    Keying: startups store `source_url` strings with no FK to a registry
    source_id, so a profile must be findable from a bare URL alone.
    domain + url_pattern together are that key ("" url_pattern = the domain's
    default page shape; a real pattern like "/startups/*" covers a listing
    shape distinct from the rest of the domain). See
    processing/site_profile_store.py for the normalization + lookup logic
    (most-specific-pattern -> domain-default -> None).

    status:
      active  — normal, subject to the re-probe policy (TTL, version bump,
                repeated shortfalls).
      stale   — due for a re-probe on next use (set by the Phase R-5 recall
                audit, or a manual "Re-inspect" click).
      flagged — repeated recall shortfalls even after a retry; surfaced in
                the dashboard for a human to look at. Also marked stale, so
                the next run gets a fresh probe rather than repeating the
                same bad strategy.
      pinned  — a human override (mirrors the old sources.yaml
                render_mode: "always" escape hatch). NEVER auto-re-probed or
                auto-overwritten; the pipeline's answer to "I know better
                than the inspector for this one site."
    """
    __tablename__ = "site_profiles"
    __table_args__ = (UniqueConstraint("domain", "url_pattern", name="uq_site_profile_domain_pattern"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    domain      = Column(String(255), nullable=False, index=True)
    url_pattern = Column(String(500), nullable=False, default="")  # "" = domain default
    source_id   = Column(String(100), nullable=True, index=True)   # matched registry source, if any

    # Strategy
    page_shape              = Column(String(30), default="unknown")
    text_extraction         = Column(String(30), default="full_text")
    chunking_mode            = Column(String(30), default="sliding_window")
    needs_render             = Column(Boolean, default=False)
    paginate                 = Column(Boolean, default=False)
    follow_detail_links      = Column(Boolean, default=False)
    detail_link_pattern      = Column(String(500), nullable=True)
    bypass_candidate_filter  = Column(Boolean, default=False)
    load_more_selector       = Column(String(300), nullable=True)

    # Budget overrides — NULL means "use the global config default"
    names_per_chunk = Column(Integer, nullable=True)
    max_pages       = Column(Integer, nullable=True)
    max_depth       = Column(Integer, nullable=True)
    max_load_more   = Column(Integer, nullable=True)

    # Evidence
    signals               = Column(JSON, nullable=True)  # full StructuralSignals.to_dict()
    expected_entity_count = Column(Integer, default=0)
    strategy_source        = Column(String(20), default="deterministic")  # deterministic|llm|llm_overridden|learned|pinned|default
    confidence             = Column(String(10), default="low")            # high|medium|low
    reason                 = Column(Text, nullable=True)

    # Lifecycle
    probe_version = Column(Integer, default=1)
    probed_at     = Column(DateTime, nullable=True)
    last_used_at  = Column(DateTime, nullable=True)
    status        = Column(String(20), default="active", index=True)  # active|stale|flagged|pinned
    flag_reason   = Column(Text, nullable=True)

    # Feedback loop (Phase R-5 recall audit writes these)
    last_expected          = Column(Integer, nullable=True)
    last_extracted          = Column(Integer, nullable=True)
    recall_ratio             = Column(Float, nullable=True)
    consecutive_shortfalls   = Column(Integer, default=0)
    retry_ladder_position    = Column(Integer, default=0)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class RegionalCompany(Base):
    """
    Regional company register (Phase RC, 6 Aug 2026) — established SMEs within
    a radius of Memmingen, tracked as GreenTech Hub membership prospects.

    DELIBERATELY NOT the `startups` table, and this separation is the point,
    not an implementation detail. These are different entities with a
    different lifecycle and a different purpose: `startups` is an investment-
    scouting funnel of young companies discovered from VC/accelerator sources,
    while this is a finite, geographically-bounded list of established
    employers (100-4000 staff) that a human works through for partnership
    outreach. Mixing them would bury ~500 regional firms among 1,200+ startups
    and would pollute thesis-relevance ranking on both sides. Nothing here
    shares an id with, or is searchable alongside, a Startup.

    Two halves, with a hard rule about who writes which:
      * The five DATA columns (name, city, employees, branche,
        kurzbeschreibung) are machine-gathered and machine-refreshable, each
        carrying a citation in `field_sources` so any number can be checked
        against its source.
      * The five CRM columns (prio, kontakt, status, phase, wer_hat_kontakt)
        mirror the team's existing Excel sheet and are HUMAN-ONLY. No
        automated step may ever write them — losing a hand-recorded "Absage,
        spoke to the GF on 27.2." to a scraper would be worse than having no
        automation at all.

    Out-of-radius rows are KEPT (in_radius=False), not deleted: several carry
    real contact history from the manual outreach effort.
    """
    __tablename__ = "regional_companies"
    __table_args__ = (
        UniqueConstraint("normalized_name", "city", name="uq_regional_name_city"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # ── the five data columns, mirroring the team's sheet ──────────────────
    name             = Column(String(255), nullable=False, index=True)
    normalized_name  = Column(String(255), index=True)   # deduplicator.normalize_company_name
    city             = Column(String(255), index=True)   # "Standort"
    employees        = Column(Integer, index=True)       # "Mitarbeiter"
    branche          = Column(String(255))               # "Branche"
    kurzbeschreibung = Column(Text)                      # "Kurzbeschreibung"

    # Annual revenue (Umsatz), in millions of EUR, added 11 Aug 2026 — a
    # second, independent qualifying signal alongside `employees`. Many
    # established Mittelstand firms simply don't publish a headcount, but a
    # recent, sourced revenue figure is equally strong evidence of scale.
    # revenue_year is the fiscal year the figure applies to — REQUIRED for
    # the value to be trusted for automated qualification (see
    # regional.filters.meets_revenue_threshold): a number with no year, or an
    # old one, is stored for a human to see but is never used to promote or
    # disqualify a company on its own. Never guessed — always paired with a
    # citation in field_sources, same as every other machine-gathered field.
    revenue_eur_millions = Column(Float, index=True)
    revenue_year         = Column(Integer)

    # ── geography (computed once at import, refreshed only if city changes) ─
    lat         = Column(Float)
    lon         = Column(Float)
    distance_km = Column(Float, index=True)   # great-circle from Memmingen
    in_radius   = Column(Boolean, default=True, index=True)
    postcode    = Column(String(20))
    address     = Column(String(500))
    country     = Column(String(100), default="Germany")

    # ── the five CRM columns — HUMAN-ONLY, never machine-written ───────────
    prio            = Column(Integer, index=True)
    kontakt         = Column(Text)          # free text as in the sheet
    status          = Column(String(50), index=True)   # e.g. Absage | aktiv | ""
    phase           = Column(Text)
    wer_hat_kontakt = Column(String(255))

    # Ground footprint of the company's site in m², from OpenStreetMap
    # geometry. A free, deterministic SIZE PROXY — no LLM call, no API cost.
    # Measured 7 Aug on 342 real buildings and it separates the population
    # cleanly: the largest are Grob-Werke (405,000 m²), Kögel Trailer
    # (349,000), Peri (347,000), Daimler Buses (289,000), Max Weishaupt
    # (148,000) — all major regional employers, several of which no other
    # source had sized. The smallest are easy-page werbedesign (95 m²),
    # design schmid (64) and a building literally named "Büro" (81).
    # NULL means unknown (an OSM node rather than a mapped building), which is
    # never read as "small".
    footprint_m2 = Column(Float, index=True)

    # Triage tier — which of these is worth a human's (or the enrichment
    # pipeline's) attention, and in what order. Added 7 Aug after the first
    # full discovery sweep wrote 1,317 companies of which only 60 were in the
    # 100-4000 band: OSM maps every named site including one-person web-design
    # shops and appliance-repair services, so "has no headcount yet" spans
    # both a 900-employee Liebherr plant and a sole trader. Without this the
    # enrichment queue is ~1,200 records, most of which cost a search and an
    # LLM call to discover they are far too small.
    #   1 = headcount known and inside the band          -> ready for outreach
    #   2 = from a notability-filtered source (sheet /    -> worth enriching:
    #       wikidata / wikipedia), headcount unknown         being notable at
    #                                                        all correlates
    #                                                        with being large
    #   3 = OSM-only, headcount unknown                   -> low prior, enrich
    #                                                        on demand only
    #   9 = headcount known but outside the band          -> excluded, kept
    #                                                        for auditability
    triage_tier = Column(Integer, index=True)

    # ── provenance ────────────────────────────────────────────────────────
    source        = Column(String(50), index=True)  # sheet|wikidata|wikipedia|osm|search|manual
    source_url    = Column(String(500))
    website       = Column(String(500))
    # {field_name: source_url} — per-field citation written by enrichment so
    # the dashboard can show where each machine-gathered value came from.
    field_sources = Column(JSON)
    raw           = Column(JSON)            # untouched payload from the source
    notes         = Column(Text)            # import warnings, e.g. a corrected location

    last_verified_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)



class RejectedCandidate(Base):
    """
    An extracted name the "is it a startup?" check kept OUT of the startups
    table (27 Oct 2026, processing/legitimacy.py): a label ("Das Berliner
    Startup"), an event, a fund, an old firm. Kept here, not deleted, so the
    owner can see what was turned away and why, and restore a mistake in one
    click — Restore stores it through upsert_startup like any new sighting.

    Unlike ExcludedEntity this blocks nothing: every new sighting is judged
    afresh (cheaply — no model call), so a name that later turns up with real
    evidence (its own website) gets in. A repeat sighting only bumps
    seen_count. One row per normalised name while status = "rejected".
    """
    __tablename__ = "rejected_candidates"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    normalized_name = Column(String(300), index=True, nullable=False)
    name = Column(String(500))
    kind = Column(String(40))                 # the likely entity type
    score = Column(Integer)
    reasons = Column(JSON)                    # [{signal, weight, detail}]
    data = Column(JSON)                       # the extracted record, to restore from
    source_excerpt = Column(Text, nullable=True)
    source = Column(String(200))
    source_url = Column(Text, nullable=True)
    source_name = Column(String(300), nullable=True)
    seen_count = Column(Integer, default=1)
    status = Column(String(20), default="rejected", index=True)   # rejected | restored | deleted
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)


class ExcludedEntity(Base):
    """
    Something that is NOT a startup and must never be ingested again (14 Oct
    2026). DZ.S — the broadband company DZS, listed on an incubator's network
    page — was deleted and re-created again and again: deleting a record only
    removes it, and the next crawl of the same page finds the same name.

    Matched by normalised name (always) and by the company's own domain (when
    it has one). upsert_startup skips a match before anything is stored. A
    person can list these and "allow again" if a block was a mistake.
    """
    __tablename__ = "excluded_entities"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    normalized_name = Column(String(300), index=True, nullable=False)
    domain = Column(String(300), index=True, nullable=True)
    name = Column(String(500))                       # as it was written, for display
    reason = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Job(Base):
    """
    One piece of background work, handed from the API to the worker process
    (Phase 3 of the HubDrive rollout, Nov 2026).

    Before this, a dashboard button started work with asyncio.create_task
    inside the API process, and the nightly jobs ran in a scheduler inside the
    same process. Restarting the API (every deploy) therefore killed whatever
    sweep was running, and the work could never move to a second API copy.
    Now the API only writes a row here; worker/main.py claims it, runs it, and
    writes the outcome back. Restarting the API loses nothing, and a job that
    was still queued when the worker restarted is simply picked up again.

    kind: a key of processing/jobs.KINDS. params: that kind's arguments.
    status: queued | running | done | failed | cancelled.
    attempts: a job the worker was running when it died is queued again once;
    the second time it is marked failed, so a job that kills the worker can't
    loop. progress: what a running job wants a dashboard poll to see (the
    one-pager batch writes its per-startup states here).
    """
    __tablename__ = "jobs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind = Column(String(40), index=True, nullable=False)
    params = Column(JSON, default=dict)
    status = Column(String(12), index=True, default="queued")
    requested_by = Column(String(40), default="dashboard")   # dashboard | scheduler | api | <test tag>
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    attempts = Column(Integer, default=0)
    cancel_requested = Column(Boolean, default=False)
    progress = Column(JSON, nullable=True)
    result = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)


class PipelineRun(Base):
    """
    A ScoutController run record (processing/scout_controller.RunRecord),
    written by the worker so the API — a different process — can show it.

    The controller used to keep these only in memory, which was fine while the
    dashboard was served by the same process that ran the work. payload is
    exactly RunRecord.to_dict(), so GET /ingestion/status returns the shape the
    dashboard has always read; the other columns exist only to query by.
    Rows older than the last few hundred are pruned (processing/run_status.py).
    """
    __tablename__ = "pipeline_runs"

    run_id = Column(String(36), primary_key=True)
    job_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    kind = Column(String(40))
    status = Column(String(12), index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    payload = Column(JSON, default=dict)


class WorkerHeartbeat(Base):
    """
    The worker's sign of life, updated every few seconds. The API reads it to
    say plainly when nothing is processing the queue — otherwise a dead worker
    looks exactly like a quiet night.
    """
    __tablename__ = "worker_heartbeat"

    worker_id = Column(String(40), primary_key=True)
    pid = Column(Integer)
    started_at = Column(DateTime)
    beat_at = Column(DateTime, index=True)
    running_jobs = Column(Integer, default=0)


class AuditEvent(Base):
    """
    Who changed something, and when — one row per write request to the API
    (POST/PUT/PATCH/DELETE), written by the middleware in api/main.py.

    Added 24 Nov 2026 before colleagues were given access: until then every
    change was the owner's, and nothing recorded a name. user_name is the
    signed-in email (since Dec 2026 everyone signs in; older rows say
    "owner" for the Mac). Sign-ins are recorded here too, failed ones as
    "(not on the list)" when the email is unknown. path is the URL path only — never
    the query string or the body, which can hold search words or a partner's
    text. Rows older than two years are pruned by the nightly housekeeping.
    """
    __tablename__ = "audit_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    at = Column(DateTime, default=datetime.utcnow, index=True)
    user_name = Column(String(254), index=True)
    role = Column(String(12))
    via = Column(String(8))           # "password" | "door" (Microsoft); "mac" before Dec 2026
    method = Column(String(8))
    path = Column(String(500))
    status = Column(Integer)


class TrashItem(Base):
    """
    Everything deleted in HubDrive, for 30 days (24 Nov 2026, owner).

    Deleting used to be permanent (with a JSON copy in backups/deletions/
    that only a developer could restore). Now a delete — by anyone signed in —
    moves the thing here with who deleted it and the reason they had to give;
    anyone can restore it, only the owner can remove it for good, and the
    nightly job empties items older than 30 days (processing/trash.py).

    kind: startup | regional_company | one_pager | web_source | rss_feed | theme.
    data: the deleted row or config entry, as JSON, enough to put it back;
    cleared when the item is purged (the row stays as the record of who
    deleted what). extra: what else the delete did, so a restore can undo it
    (a block-list entry; where a one-pager's files were moved).
    """
    __tablename__ = "trash_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind = Column(String(30), index=True)
    item_id = Column(String(255), index=True)
    name = Column(String(500))
    data = Column(JSON, nullable=True)
    extra = Column(JSON, nullable=True)
    status = Column(String(12), default="trashed", index=True)   # trashed | restored | purged
    deleted_by = Column(String(254))
    reason = Column(Text)
    deleted_at = Column(DateTime, default=datetime.utcnow, index=True)
    expires_at = Column(DateTime, index=True)
    restored_by = Column(String(254), nullable=True)
    restored_at = Column(DateTime, nullable=True)
    purged_by = Column(String(254), nullable=True)
    purged_at = Column(DateTime, nullable=True)


class ActivitySeen(Base):
    """When each person last opened the Activity page — what its "new" flag
    and the sidebar badge count from (api/routes/activity.py)."""
    __tablename__ = "activity_seen"

    user_name = Column(String(254), primary_key=True)
    seen_at = Column(DateTime, default=datetime.utcnow)


class UseCase(Base):
    """
    A partner's request worked in Ask HubDrive (Nov 2026, owner): the pasted
    email or prompt, what HubDrive understood from it (the needs and the
    rules), and the startups it found (UseCaseCandidate).

    raw_text is the pasted text itself. It can name the partner and people, so
    it is only kept for settings.usecase_raw_text_days (the nightly job blanks
    it); the breakdown and the results stay. `partner` is for us only — it is
    never sent anywhere (processing/use_case.py).

    breakdown: {"areas": [{title, summary, keywords, exclude_keywords,
    industries, tech_clusters}], "criteria": {region, countries,
    founded_after, funding_stages}, "private_terms": [...]}.
    status: new | understood | searching | done | failed | closed.
    web: per need (by index, as a string key) the web queries HubDrive wrote,
    each with the guard's verdict, and when they were sent (U2).
    outreach: the email template for this use case (U4) — language, wording,
    and whether the partner may be named (off by default).
    """
    __tablename__ = "use_cases"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(String(300))
    partner = Column(String(200), nullable=True)
    # G3: someone confirmed the request names no partner — needed (or the
    # partner's name) before the company GPT may read the stripped request.
    no_partner = Column(Boolean, default=False)
    raw_text = Column(Text, nullable=True)
    raw_text_deleted_at = Column(DateTime, nullable=True)
    breakdown = Column(JSON, nullable=True)
    status = Column(String(20), default="new", index=True)
    error = Column(Text, nullable=True)
    job_id = Column(String(64), nullable=True)
    created_by = Column(String(254))
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    searched_at = Column(DateTime, nullable=True)
    web = Column(JSON, nullable=True)
    outreach = Column(JSON, nullable=True)
    # What the partner does, for the outreach email when the partner is not
    # named ("a partner from the logistics sector").
    partner_sector = Column(String(200), nullable=True)


class UseCaseCandidate(Base):
    """
    One startup found for one need of a use case. startup_id is the HubDrive
    record (no foreign key: a deleted startup goes to the Trash and may come
    back; the candidate keeps its name). fit: strong | partial | weak | no |
    unjudged (no stored description to judge from). reason quotes the stored
    text; grounded says whether the quote was really found there.
    stage is the CRM column (U3); today every candidate starts as "found".
    """
    __tablename__ = "use_case_candidates"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    use_case_id = Column(UUID(as_uuid=True), index=True, nullable=False)
    area = Column(Integer, default=0)
    area_title = Column(String(300))
    startup_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    name = Column(String(255))
    web_url = Column(String(500), nullable=True)
    fit = Column(String(12), index=True)
    reason = Column(Text, nullable=True)
    quote = Column(Text, nullable=True)
    grounded = Column(Boolean, default=False)
    usp_line = Column(Text, nullable=True)
    usp_line_de = Column(Text, nullable=True)
    score = Column(Float, nullable=True)
    signals = Column(JSON, nullable=True)
    stage = Column(String(30), default="found")
    note = Column(Text, nullable=True)
    changed_by = Column(String(254))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # origin: "search" (U1, our database) | "web" (U2) | "nightly" (U3's
    # standing search). A web find not yet in HubDrive has startup_id NULL and
    # keeps what was read about it in web_data until someone adds it.
    origin = Column(String(12), default="search")
    source_url = Column(String(1000), nullable=True)
    web_data = Column(JSON, nullable=True)
    found_at = Column(DateTime, default=datetime.utcnow)
    # The board (U3): Top 3 pins and the next step with its date.
    pinned = Column(Boolean, default=False)
    next_step = Column(String(300), nullable=True)
    next_step_at = Column(DateTime, nullable=True)


class CandidateEvent(Base):
    """What happened to a use case and its candidates, with who and when — the
    CRM timeline (U3), and the record of every web query that left the Mac (U2)."""
    __tablename__ = "candidate_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    use_case_id = Column(UUID(as_uuid=True), index=True, nullable=False)
    candidate_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    kind = Column(String(30))
    detail = Column(JSON, nullable=True)
    by = Column(String(254))
    at = Column(DateTime, default=datetime.utcnow, index=True)


class StartupNews(Base):
    """A news hit about a watched startup (processing/site_watch.py, U5): a
    free web search for the company's name with funding/insolvency words,
    kept only when the title or snippet names the company. Company names only
    — founders' names are never searched."""
    __tablename__ = "startup_news"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    startup_id = Column(UUID(as_uuid=True), index=True, nullable=False)
    title = Column(String(500))
    url = Column(String(1000))
    snippet = Column(Text, nullable=True)
    kind = Column(String(20), default="news")   # funding | insolvency | news
    found_at = Column(DateTime, default=datetime.utcnow, index=True)
    __table_args__ = (UniqueConstraint("startup_id", "url", name="uq_startup_news_url"),)


class CloudLLMCall(Base):
    """
    One call to the cloud model (reasoning/cloud_llm.py): which task, which
    record, who started it, when, how many characters went out, and whether it
    worked. Never the text sent or received — this is the record of WHAT left
    the Mac and how often, for data protection, without becoming a copy of it.
    """
    __tablename__ = "cloud_llm_calls"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task = Column(String(40), index=True)
    ref = Column(String(120), nullable=True)
    by = Column(String(254))
    model = Column(String(80))
    chars_sent = Column(Integer)
    ok = Column(Boolean)
    ms = Column(Integer)
    error = Column(String(80), nullable=True)
    names_masked = Column(Integer, default=0)     # people's names swapped for [PERSON_n] before sending
    tokens_in = Column(Integer, default=0)        # what the service bills by (its own count)
    tokens_out = Column(Integer, default=0)
    tokens_cached = Column(Integer, default=0)    # input tokens billed at the cached price
    cost_usd = Column(Float, default=0.0)         # what this call cost (cloud_llm.cost_usd)
    at = Column(DateTime, default=datetime.utcnow, index=True)


class Person(Base):
    """
    Someone who may sign in to HubDrive (processing/accounts.py, Dec 2026).

    Until then anyone at the Mac was the owner without signing in, and
    colleagues could only come in through Microsoft sign-in, which needs IT.
    Now everyone signs in — at the Mac too — with a password and a 6-digit
    code from a phone app, and only people on this list get in. Admins add
    people, change roles and remove people for good from the Trash.

    A person starts as "invited": the admin sends them a one-time link, and
    they choose a password and connect their phone there. Only hashes of the
    password and of the invite link are kept. totp_secret is the shared key
    of the phone code; it never leaves HubDrive after setup.
    """
    __tablename__ = "people"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String(254), nullable=False, unique=True, index=True)   # lower-case
    name = Column(String(120))
    role = Column(String(12), nullable=False, default="member")            # "admin" | "member"
    password_hash = Column(String(200), nullable=True)
    totp_secret = Column(String(64), nullable=True)
    totp_last_step = Column(Integer, nullable=True)       # a code works once
    invite_hash = Column(String(64), nullable=True, index=True)
    invite_expires_at = Column(DateTime, nullable=True)
    failed_signins = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime, nullable=True)
    created_by = Column(String(254))
    created_at = Column(DateTime, default=datetime.utcnow)
    last_signin_at = Column(DateTime, nullable=True)


class SignInSession(Base):
    """One signed-in browser. The cookie holds a random token; only its hash
    is stored, so a copy of the database signs no one in. Ends at sign-out,
    after settings.session_days, or when the person is reset or removed."""
    __tablename__ = "signin_sessions"

    token_hash = Column(String(64), primary_key=True)
    person_id = Column(UUID(as_uuid=True), ForeignKey("people.id", ondelete="CASCADE"), index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_seen_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False, index=True)


class AgentAction(Base):
    """
    One thing the Review Inbox agent (processing/inbox_agent) DID — the
    "What ChatGPT did" list (plans/AGENTIC_INBOX_PLAN.md A5, 16 Dec 2026).

    `undo` holds what is needed to reverse it through the existing paths:
    {"snapshot_id"} (merge Undo), {"candidate_id"} (Kept-out restore),
    {"fields": [[startup_id, field, old, new], ...]} (put the old value back
    if nobody changed it since), {"reviews": [[review_id, field, change], ...]}
    (reopen the question). People's undos are what the self-stop counts.
    A row with kind "resume" is the owner turning a paused kind back on.
    """
    __tablename__ = "agent_actions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    at = Column(DateTime, default=datetime.utcnow, index=True)
    kind = Column(String(20), index=True)      # merge | rename | set | move_out | keep | different | confirm | resume
    review_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    startup_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    startup_name = Column(String(300))
    summary = Column(Text)                     # one readable line: "merged X into Y", "city: Munich → Augsburg"
    proof_url = Column(Text, nullable=True)
    proof_quote = Column(Text, nullable=True)
    reason = Column(Text, nullable=True)
    usd = Column(Float, default=0)
    undo = Column(JSON, default=dict)
    undone_at = Column(DateTime, nullable=True, index=True)
    undone_by = Column(String(254), nullable=True)


def _founding_year_changed(target, value, oldvalue, initiator):
    """A new founding year is unproven until checked again: the old proof was
    for another year. Whoever writes a proof sets the status afterwards."""
    if value != oldvalue and target.founded_year_status is not None:
        target.founded_year_status = None
        target.founded_year_source_url = None
        target.founded_year_evidence = None
        target.founded_year_checked_at = None


from sqlalchemy import event as _event  # noqa: E402

_event.listen(Startup.founded_year, "set", _founding_year_changed, active_history=True)
