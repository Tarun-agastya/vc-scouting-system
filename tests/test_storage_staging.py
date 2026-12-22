"""Storage staging outcomes — the heart of the data-stewardship model."""
from database.models import Startup, DuplicateReview


def _get(db, sid):
    return db.query(Startup).filter(Startup.id == sid).first()


def test_new_master(make):
    rid, status = make("Stage New", website="pytest-stage-new.com", city="Munich",
                       description="widget maker")
    assert status == "new_master" and rid


def test_identical_reextract_is_no_op(make):
    rid, _ = make("Stage NoOp", website="pytest-stage-noop.com", city="Munich",
                  description="widget maker")
    rid2, status2 = make("Stage NoOp", website="pytest-stage-noop.com", city="Munich",
                         description="widget maker")
    assert status2 == "no_op" and rid2 == rid


def test_blank_fill_auto_applies_directly(make, db):
    """
    Phase Z-3 (12 Aug 2026): an empty-old field has nothing to adjudicate,
    so it's written straight to the master instead of staged — this is the
    fix for the review-queue flood (previously EVERY blank fill, however
    uncontested, became a "low risk" review a human had to click through).
    """
    rid, _ = make("Stage Blank", website="pytest-stage-blank.com", city="Munich",
                  description="widget maker")
    rid2, status2 = make("Stage Blank", website="pytest-stage-blank.com", city="Munich",
                         description="widget maker", funding_stage="Seed")
    assert rid2 == rid
    assert status2 == "no_op"  # nothing staged for a human
    assert _get(db, rid).funding_stage == "Seed"  # but the master WAS updated
    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid,
                                           DuplicateReview.review_type == "field_update").first()
    assert rev is None


def test_tags_union_auto_applies_not_staged(make, db):
    """
    Regression for the 29 Sep bug: `tags` was missing from _DIFF_FIELDS, so
    the _LIST_FIELDS union branch in _diff_fields was unreachable dead code
    and every tags re-crawl was staged as a review by a legacy block instead
    — 74 in a single day, all lossless supersets. A pure-function test on
    merge_list_field alone can't catch an unreachable branch; this is the
    end-to-end test that would have.
    """
    rid, _ = make("Stage Tags", website="pytest-stage-tags.com", city="Munich",
                  description="widget maker", tags=["fintech"])
    rid2, status2 = make("Stage Tags", website="pytest-stage-tags.com", city="Munich",
                         description="widget maker", tags=["fintech", "payments"])
    assert rid2 == rid
    assert status2 == "no_op"  # union applied directly, nothing for a human
    assert set(_get(db, rid).tags) == {"fintech", "payments"}

    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid,
                                           DuplicateReview.review_type == "field_update").first()
    assert rev is None


def test_founders_union_auto_applies_not_staged(make, db):
    """
    Same bug, the founders half. `Startup.founders` is a relationship to the
    Founder table, not a plain column — a naive fix that added "founders" to
    _DIFF_FIELDS would have `setattr`'d a list of strings onto it and
    corrupted the relationship. Founders lives in raw_data["founders"] and
    is unioned there instead.
    """
    rid, _ = make("Stage Founders", website="pytest-stage-founders.com", city="Munich",
                  description="widget maker", founders=["Anna Muster"])
    rid2, status2 = make("Stage Founders", website="pytest-stage-founders.com", city="Munich",
                         description="widget maker", founders=["Anna Muster", "Ben Beispiel"])
    assert rid2 == rid
    assert status2 == "no_op"
    assert set(_get(db, rid).raw_data.get("founders", [])) == {"Anna Muster", "Ben Beispiel"}

    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid,
                                           DuplicateReview.review_type == "field_update").first()
    assert rev is None


def test_funding_stage_hyphen_formatting_not_staged(make, db):
    """
    Phase 1 addendum (29 Sep): most pending funding_stage reviews sampled
    were pure hyphen-vs-space formatting ("Series-C" -> "Series C"), not a
    real disagreement. norm_value(field="funding_stage") folds that; make
    sure it doesn't also collapse genuinely different stages.
    """
    rid, _ = make("Stage Funding", website="pytest-stage-funding.com", city="Munich",
                  description="widget maker", funding_stage="Series-C")
    rid2, status2 = make("Stage Funding", website="pytest-stage-funding.com", city="Munich",
                         description="widget maker", funding_stage="Series C")
    assert rid2 == rid
    assert status2 == "no_op"  # same stage, different punctuation — not a change
    assert _get(db, rid).funding_stage == "Series-C"  # stored spelling untouched


def test_conflicting_pending_fill_blocks_auto_apply(make, db):
    """
    Multi-candidate safety guard (Phase Z, 12 Aug) — see
    processing.storage._has_conflicting_pending_fill's docstring for the
    incident (130 fields silently clobbered across 92 startups) this exists
    to prevent. If a pending review already proposes a DIFFERENT value for
    an empty field, a second proposal must be staged, not silently applied
    over whatever the first one eventually resolves to.
    """
    rid, _ = make("Stage Multicand", website="pytest-stage-multicand.com",
                  city="Munich", description="widget maker")

    # Simulate a pending review from an earlier run already proposing a
    # different value for this still-empty field.
    db.add(DuplicateReview(
        review_type="field_update", master_id=rid, master_name="PYTEST Stage Multicand",
        incoming_name="PYTEST Stage Multicand",
        proposed_changes={"funding_stage": {"old": None, "new": "Pre-Seed"}},
        risk_level="low", status="pending", source="pytest",
    ))
    db.commit()

    rid2, status2 = make("Stage Multicand", website="pytest-stage-multicand.com",
                         city="Munich", description="widget maker", funding_stage="Seed")
    assert rid2 == rid
    assert status2 == "staged_update"
    assert _get(db, rid).funding_stage is None  # NOT auto-applied

    reviews = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).all()
    new_candidates = {r.proposed_changes.get("funding_stage", {}).get("new")
                      for r in reviews if "funding_stage" in (r.proposed_changes or {})}
    assert new_candidates == {"Pre-Seed", "Seed"}  # both candidates preserved, neither silently wins


def test_conflict_stages_high_risk_master_untouched(make, db):
    rid, _ = make("Stage Conflict", website="pytest-stage-conflict.com", city="Munich",
                  description="widget maker")
    rid2, status2 = make("Stage Conflict", website="pytest-stage-conflict.com", city="Berlin",
                         description="widget maker")
    assert status2 == "staged_update"
    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).first()
    assert rev.risk_level == "high" and "city" in (rev.proposed_changes or {})
    assert _get(db, rid).city == "Munich"  # untouched


def test_shared_domain_not_merged(make, db):
    # two different companies on the same multi-tenant domain must stay separate
    r1, s1 = make("Shared Foods", website="linkedin.com/company/pytest-a", city="Paris",
                  description="vegan meal kits delivered weekly to homes")
    r2, s2 = make("Shared Robots", website="linkedin.com/company/pytest-b", city="Lisbon",
                  description="industrial welding robots for automotive factories")
    assert r1 != r2                      # not merged
    assert s2 in ("new_master", "staged_anomaly", "staged_duplicate")
    # never silently merged into one record
    assert not (s2 == "no_op")


def test_same_name_no_website_not_silently_merged(make):
    r1, _ = make("Nova Health", city="Hamburg", description="AI logistics routing for freight")
    r2, s2 = make("Nova Health", city="Lisbon", description="artisan vegan bakery and cafe chain")
    # different companies, same name, no website -> separate ids, never a silent merge
    assert not (r2 == r1 and s2 == "no_op")


def test_possible_duplicate_between_bare_stubs_tagged_minimal_evidence(make, db):
    """
    Phase J-2 (4 Aug, review-inbox-flooding audit): a possible_duplicate
    between two records with NO description and NO website on either side
    (exactly the shape of the hochschule-biberach.de "HBC Campus 1"/"HBC
    Campus 2" incident) must be tagged evidence_level="minimal" in the
    review's evidence blob — never suppressed, just marked so the dashboard
    can filter/bulk-triage these separately from reviews with real content.
    """
    r1, s1 = make("Campus Alpha 1")
    r2, s2 = make("Campus Alpha 2")
    assert s1 == "new_master"
    assert s2 == "staged_duplicate"
    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == r1).first()
    assert rev is not None
    assert (rev.evidence or {}).get("evidence_level") == "minimal"


def test_possible_duplicate_with_real_evidence_tagged_normal(make, db):
    r1, s1 = make("Bravo Robotics 1", description="modular warehouse picking robots")
    r2, s2 = make("Bravo Robotics 2", description="modular warehouse picking robots")
    assert s2 == "staged_duplicate"
    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == r1).first()
    assert rev is not None
    assert (rev.evidence or {}).get("evidence_level") == "normal"


def test_empty_duplicate_of_a_documented_master_auto_merges(make, db):
    """
    Auto-merge exception (14 Aug 2026) — the tripbot shape: an RSS "roundup"
    article names a real, already-well-documented company with zero
    individual facts. The incoming side has nothing to contribute and the
    master is independently verified real (has a website + description), so
    this must resolve with no human involved at all — see
    processing.storage's module docstring and _is_bare_master's docstring
    for why this is safe specifically BECAUSE the master isn't bare (unlike
    test_possible_duplicate_between_bare_stubs_tagged_minimal_evidence,
    which this must NOT regress).
    """
    r1, s1 = make("Auto Merge Rich Co", website="pytest-automerge-rich.com",
                  city="Munich", industry="Software",
                  description="a real, well-documented pytest company")
    assert s1 == "new_master"

    r2, s2 = make("Auto Merge Rich Co")  # bare name-only stub, no website/description
    # 29 Sep (autonomy plan A1): identical name + nothing conflicting is now
    # recognised as the same entity BEFORE insertion (matcher, same_entity),
    # so it resolves as a no_op rather than insert-then-auto_merged. The old
    # label is still reachable for non-identical names in the "high" risk
    # band; every behavioural assertion below is unchanged.
    assert s2 in ("no_op", "auto_merged_empty_duplicate")
    assert r2 == r1  # folded into the SAME existing master, no surviving second row

    rev = db.query(DuplicateReview).filter(
        DuplicateReview.master_id == r1, DuplicateReview.review_type == "possible_duplicate"
    ).first()
    assert rev is None  # nothing staged — there was nothing for a human to decide

    master = _get(db, r1)
    assert master.description == "a real, well-documented pytest company"  # untouched
    assert any(h.get("url") for h in (master.source_history or []))  # but provenance grew


def test_low_confidence_empty_duplicate_still_goes_to_a_human(make, db):
    """The auto-merge exception requires risk_level=="high" specifically —
    a merely "in the review band" match with an empty incoming side must
    still be staged, not auto-resolved, since weak identity evidence plus
    nothing to independently corroborate it is exactly where a wrong guess
    could silently swallow a genuinely different company. "Foxtrot Data" vs
    "Foxtrot Analytics Base" verified empirically (14 Aug 2026) to land in
    the matcher's risk_level=="low" band (name_sim ~0.75, emb ~0.84 — below
    STRONG on name but the aggregate score still clears the review band)."""
    r1, s1 = make("Foxtrot Analytics Base", website="pytest-foxtrot-base.com",
                  city="Munich", industry="Software", description="enterprise analytics tooling")
    assert s1 == "new_master"

    r2, s2 = make("Foxtrot Data")
    assert s2 != "auto_merged_empty_duplicate"
    assert s2 == "staged_duplicate"


def test_a_source_site_is_never_stored_as_the_company_website():
    """
    22 Sep 2026: 183 records carried the listing site they were found on as
    their own website — Isar Aerospace pointing at a munich-startup.de
    article, Avanera at tha.de. Wrong as data, and it breaks identity: the
    fingerprint is name+domain, so the same company picked up from two
    different articles gets two different fingerprints and never dedups.
    A visible share of the 362 same-name-different-domain duplicates left
    after the September merge came from this.
    """
    from processing.storage import clean_company_website

    for bad in (
        "https://www.munich-startup.de/news/isar-aerospace-raises",
        "https://www.tha.de/tha-funkenwerk/avanera.html",
        "https://startupsucht.com/startup-liste-verzeichnis-dresden",
        "https://www.uni-augsburg.de/en/forschung/einrichtungen",
    ):
        assert clean_company_website(bad, "X") == "", f"{bad} is a source site, not a company site"


def test_a_real_company_website_survives_the_check():
    """
    The guard only knows registered crawl sources and known aggregators, so it
    cannot suppress a genuine homepage. If this ever fails, the source list has
    grown to include something that is also a portfolio company.
    """
    from processing.storage import clean_company_website

    for good in ("https://isaraerospace.com", "https://www.kiwigrid.com",
                 "https://beeoled.com", "https://api.echobot.de"):
        assert clean_company_website(good, "X") == good


def test_same_name_no_website_incoming_matches_websited_master(make, db):
    """
    A1 (29 Sep): a website-less re-sighting of a company that HAS a website
    used to stage a possible_duplicate on every crawl — matcher branch (b)
    never claims a websited master by name alone. 261 of 316 pending
    duplicate reviews were this shape. It must now resolve to the same
    record, non-destructively.
    """
    rid, _ = make("Stage SameEntity", website="pytest-stage-sameentity.com", city="Munich",
                  description="widget maker")
    rid2, status2 = make("Stage SameEntity", city="Munich", description="widget maker")
    assert rid2 == rid
    assert status2 in ("no_op", "staged_update")
    dupes = db.query(DuplicateReview).filter(
        DuplicateReview.review_type == "possible_duplicate",
        DuplicateReview.master_id == rid).count()
    assert dupes == 0


def test_same_name_but_different_real_domains_is_not_collapsed(make, db):
    """The rule's whole point: two real, different domains under one name is
    the shape of 'same name, different company' — must still go to a human."""
    rid, _ = make("Stage TwoDomains", website="pytest-stage-twodomains-a.com", city="Munich",
                  description="widget maker")
    rid2, status2 = make("Stage TwoDomains", website="pytest-stage-twodomains-b.com",
                         city="Munich", description="widget maker")
    assert rid2 != rid


def test_same_name_conflicting_city_is_not_collapsed(make, db):
    rid, _ = make("Stage CityClash", website="pytest-stage-cityclash.com", city="Munich",
                  description="widget maker")
    rid2, status2 = make("Stage CityClash", city="Hamburg", description="widget maker")
    assert rid2 != rid or status2 == "staged_update"   # never silently absorbed as a no-op


def test_identical_name_the_rule_wont_merge_is_always_a_review_never_silent(make, db):
    """
    7 Oct 2026: an identical name that same_entity refuses (here: one copy has a
    website, the other none, and nothing else agrees — Attio's shape) used to
    fall through to fuzzy matching, which could return no_match and insert a
    second record with NO review. Attio and BLP Digital were duplicated that way.
    It must now always reach a person as a possible duplicate.
    """
    rid, _ = make("Stage Attiolike", website="pytest-stage-attiolike.com", country="Austria",
                  description="CRM for startups", source_url="https://pytest/feed-a")
    rid2, status2 = make("Stage Attiolike", description="an AI-native CRM platform",
                         source_url="https://pytest/feed-b")      # another page, nothing else agrees
    assert rid2 != rid
    assert status2 in ("staged_duplicate", "staged_anomaly")
    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid,
                                           DuplicateReview.review_type == "possible_duplicate").first()
    assert rev is not None and (rev.evidence or {}).get("held_because")


# ── sub_industry is never staged (30 Sep owner decision) ────────────────────

def test_a_reworded_sub_industry_is_kept_not_staged(make, db):
    """Two extraction runs word a free-form label differently. That is not a
    conflict anyone can adjudicate: 67 of 125 pending field reviews were this."""
    rid, _ = make("Stage SubInd", website="pytest-stage-subind.com", city="Munich",
                  description="widget maker", sub_industry="Fintech - Payments")
    rid2, status2 = make("Stage SubInd", website="pytest-stage-subind.com", city="Munich",
                         description="widget maker", sub_industry="Payments")
    assert rid2 == rid and status2 == "no_op"
    assert _get(db, rid).sub_industry == "Fintech - Payments"        # stored value kept
    assert db.query(DuplicateReview).filter(DuplicateReview.master_id == rid,
                                            DuplicateReview.review_type == "field_update").count() == 0


def test_an_empty_sub_industry_is_still_filled(make, db):
    rid, _ = make("Stage SubFill", website="pytest-stage-subfill.com", city="Munich",
                  description="widget maker")
    make("Stage SubFill", website="pytest-stage-subfill.com", city="Munich",
         description="widget maker", sub_industry="HealthTech")
    assert _get(db, rid).sub_industry == "HealthTech"


def test_web_verification_cannot_stage_it_either(make, db):
    """Ingest and web verification both stage through _create_review, so the
    policy is enforced there rather than at each caller."""
    from processing.storage import _create_review
    rid, _ = make("Stage SubWeb", website="pytest-stage-subweb.com", city="Munich",
                  description="widget maker", sub_industry="Fintech")
    master = _get(db, rid)
    _create_review(db, review_type="field_update", master=master, incoming_row=None,
                   incoming_data={}, proposed_changes={"sub_industry": {"old": "Fintech", "new": "X"}},
                   evidence={}, risk_level="high", confidence=None, source="pytest", run_id=None)
    assert db.query(DuplicateReview).filter(DuplicateReview.master_id == rid,
                                            DuplicateReview.review_type == "field_update").count() == 0
    _create_review(db, review_type="field_update", master=master, incoming_row=None, incoming_data={},
                   proposed_changes={"sub_industry": {"old": "Fintech", "new": "X"},
                                     "city": {"old": "Munich", "new": "Berlin"}},
                   evidence={}, risk_level="high", confidence=None, source="pytest", run_id=None)
    rev = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).first()
    assert set(rev.proposed_changes) == {"city"}          # only the real question is staged


def test_drain_closes_sub_industry_only_reviews_and_strips_mixed_ones(make, db):
    from scripts.drain_never_staged_reviews import run
    rid, _ = make("Stage SubDrain", website="pytest-stage-subdrain.com", city="Munich",
                  description="widget maker", sub_industry="Fintech")
    only = DuplicateReview(review_type="field_update", master_id=rid, master_name="PYTEST x",
                           incoming_name="x", risk_level="low", status="pending", source="pytest",
                           proposed_changes={"sub_industry": {"old": "Fintech", "new": "A"}})
    mixed = DuplicateReview(review_type="field_update", master_id=rid, master_name="PYTEST x",
                            incoming_name="x", risk_level="low", status="pending", source="pytest",
                            proposed_changes={"sub_industry": {"old": "Fintech", "new": "B"},
                                              "city": {"old": "Munich", "new": "Berlin"}})
    db.add_all([only, mixed])
    db.commit()
    a, b = only.id, mixed.id

    assert run(False, master_ids=[rid]) == {"closed": 1, "stripped": 1}     # dry run
    db.expire_all()
    assert db.query(DuplicateReview).get(a).status == "pending"

    run(True, master_ids=[rid])
    db.expire_all()
    closed, kept = db.query(DuplicateReview).get(a), db.query(DuplicateReview).get(b)
    assert closed.status == "rejected" and "policy_closed" in closed.evidence
    assert kept.status == "pending" and set(kept.proposed_changes) == {"city"}
    # No suppression: nobody judged that value bad, the policy just keeps the stored one.
    from database.models import SuppressedMatch
    assert db.query(SuppressedMatch).filter(SuppressedMatch.master_id == rid).count() == 0


def test_a_listing_page_as_website_does_not_create_a_copy(make, db):
    """
    26 Oct 2026: crawling cdtm.de, every page that mentioned Forto gave it the
    "website" cdtm.de/startups/forto. Storage stored no website (a listing
    site), but the matcher saw cdtm.de as Forto's domain and skipped the
    same-name/no-website rule — so each page inserted another copy (16-23
    each of five companies). The matcher must see the cleaned website.
    """
    rid, _ = make("Stage ListingSite", city="Munich", description="freight forwarder",
                  website="https://www.cdtm.de/startups/forto",
                  source_url="https://www.cdtm.de/startups/monzo")
    rid2, status2 = make("Stage ListingSite",
                         website="https://www.cdtm.de/startups/forto",
                         source_url="https://www.cdtm.de/people/students")
    assert rid2 == rid and status2 in ("no_op", "staged_update")
    assert _get(db, rid).website in (None, "")
    copies = db.query(Startup).filter(Startup.name.like("%Stage ListingSite")).count()
    assert copies == 1
