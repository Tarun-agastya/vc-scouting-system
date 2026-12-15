"""
"Is it a startup?" (27 Oct 2026, processing/legitimacy.py) — a judgement from
general signals instead of growing name lists. The cases are the real ones
from the 27 Oct newsletter backfill.
"""
import pytest

from processing.legitimacy import assess, website_matches_name

_CFG = {
    "enabled": True, "mode": "report", "hold_at": -2, "reject_at": -4, "max_age_years": 20,
    "articles": ["das", "der", "die", "ein", "eine"],
    "person_titles": ["dr", "prof"],
    "category_words": {
        "description_not_name": ["startup", "startups", "gründer", "unternehmen"],
        "event_or_program": ["award", "summit", "festival"],
        "investor_or_fund": ["ventures", "capital", "fonds"],
        "organisation": ["hub", "factory", "initiative"],
    },
}


def _v(record, excerpt=None):
    return assess(record, excerpt, _CFG)


def ent(t="startup", stated=True, evidence=None):
    return {"type": t, "name_is_stated": stated, "evidence": evidence}


# ── Junk is kept out ─────────────────────────────────────────────────────────

def test_a_description_in_place_of_a_name_is_rejected():
    r = _v({"name": "Das Berliner Startup", "_entity": ent("description_not_name", False)},
           "Das Berliner Startup hat 3 Mio. eingesammelt.")
    assert r["verdict"] == "reject"


def test_a_category_label_is_doubted_by_its_shape_alone():
    """Even when the extractor says nothing about it (older records)."""
    assert _v({"name": "Robotik-Startup"})["verdict"] in ("hold", "reject")
    assert _v({"name": "Greentech Startups"})["verdict"] in ("hold", "reject")


def test_the_model_alone_holds_a_name_but_never_keeps_it_out():
    """The 14B called the real startup Lightscale AI an event — one model's
    word is not enough to keep a name out."""
    for name, t in (("KI Connect", "event_or_program"), ("Project A", "investor_or_fund")):
        assert _v({"name": name, "_entity": ent(t)}, f"{name} lädt ein.")["verdict"] == "hold", name


def test_the_model_and_the_shape_together_keep_it_out():
    for name, t in (("GovTech Factory", "organisation"), ("CyberChampions Award", "event_or_program"),
                    ("Nordic Ventures", "investor_or_fund")):
        assert _v({"name": name, "_entity": ent(t)}, f"{name} lädt ein.")["verdict"] == "reject", name


def test_an_old_firm_is_rejected():
    r = _v({"name": "GEA Group", "founded_year": 1881, "employee_count": "500+", "_entity": ent("established_company")},
           "GEA Group sponsert den Wettbewerb.")
    assert r["verdict"] == "reject"


# ── A founder standing in for an unnamed startup is a lead: held ─────────────

def test_a_founders_name_is_held_never_rejected():
    r = _v({"name": "Suna Tamboga", "founders": ["Suna Tamboga"], "_entity": ent("person", False)},
           "Suna Tamboga baut eine KI-App für die Handwerkersuche.")
    assert r["verdict"] == "hold"


def test_a_titled_person_and_two_people_are_held():
    assert _v({"name": "Dr. Vivien Karl", "_entity": ent("person", False)}, "Dr. Vivien Karl gründet.")["verdict"] == "hold"
    assert _v({"name": "Garry Lazovskis and Minh Vu Ngo"})["verdict"] in ("accept", "hold")
    assert _v({"name": "Garry Lazovskis and Minh Vu Ngo", "_entity": ent("person", False)})["verdict"] == "hold"


# ── Real startups get in ─────────────────────────────────────────────────────

def test_a_funded_startup_is_accepted():
    r = _v({"name": "Polysense", "funding_stage": "Seed",
            "_entity": ent(evidence="Polysense hat in einer Seed-Runde 10,7 Millionen eingesammelt.")},
           "Das Startup Polysense hat in einer Seed-Runde 10,7 Millionen eingesammelt.")
    assert r["verdict"] == "accept" and r["score"] > 0


def test_a_bare_logo_grid_name_is_accepted():
    """No description, no website, no funding — absence of evidence is not junk
    (scripts/purge_non_companies.py's lesson: these are real leads)."""
    assert _v({"name": "Basemate", "_entity": ent()}, "Basemate\nMatestack\nArgá Medtech")["verdict"] == "accept"


def test_real_brands_that_share_a_shape_with_junk_are_accepted():
    for name in ("The Exploration Company", "Astra Labs", "Startup Autobahn", "Die-Hard Robotics"):
        assert _v({"name": name, "_entity": ent()}, f"{name} raised money.")["verdict"] == "accept", name


def test_its_own_website_outweighs_a_doubt():
    r = _v({"name": "Eversion Hub", "website": "https://eversionhub.de"}, "Eversion Hub entwickelt Sensoren.")
    assert r["verdict"] == "accept"
    # ...but not a clear non-startup's: an event has a website too
    r = _v({"name": "KI Connect", "website": "https://ki-connect.de", "_entity": ent("event_or_program")})
    assert r["verdict"] == "hold"


def test_a_name_missing_from_its_own_source_text_is_held():
    r = _v({"name": "Invented Robotics", "_entity": ent()}, "Ein Münchner Startup baut Roboter.")
    assert r["verdict"] == "hold"
    assert any(x["signal"] == "name_not_in_text" for x in r["reasons"])


def test_website_matches_name():
    assert website_matches_name("Polysense", "https://www.polysense.io/de")
    assert website_matches_name("Qodia GmbH", "qodia.de")
    assert website_matches_name("ARC Intelligence", "arc-intelligence.com")
    assert not website_matches_name("Polysense", "https://www.gruenderszene.de/polysense")
    assert not website_matches_name("Mika", "https://linkedin.com/company/mika")


# ── Wired into storage ───────────────────────────────────────────────────────

@pytest.fixture
def enforce(monkeypatch):
    import config.tuning_loader as tl
    orig = tl.get_legitimacy_config
    monkeypatch.setattr(tl, "get_legitimacy_config", lambda: {**orig(), "enabled": True, "mode": "enforce"})


@pytest.fixture
def report(monkeypatch):
    import config.tuning_loader as tl
    orig = tl.get_legitimacy_config
    monkeypatch.setattr(tl, "get_legitimacy_config", lambda: {**orig(), "enabled": True, "mode": "report"})


def test_report_mode_stores_everything_and_records_the_verdict(make, db, report):
    from database.models import Startup
    rid, status = make("Legit Report Award", country="Germany",
                       _entity=ent("event_or_program"), _source_excerpt="PYTEST Legit Report Award lädt ein")
    assert status == "new_master"
    row = db.query(Startup).filter(Startup.id == rid).first()
    assert row.raw_data["_legitimacy"]["verdict"] == "reject"


def test_enforce_keeps_junk_out_and_counts_repeat_sightings(make, db, enforce):
    from database.models import RejectedCandidate, Startup
    for _ in range(2):
        rid, status = make("Legit Junk Summit", country="Germany", description="Ein Event.",
                           _entity=ent("event_or_program"), _source_excerpt="PYTEST Legit Junk Summit lädt ein")
        assert (rid, status) == (None, "rejected")
    assert db.query(Startup).filter(Startup.name == "PYTEST Legit Junk Summit").count() == 0
    c = db.query(RejectedCandidate).filter(RejectedCandidate.name == "PYTEST Legit Junk Summit").one()
    assert c.seen_count == 2 and c.kind == "event_or_program" and c.source_excerpt


def test_enforce_holds_the_uncertain_for_the_overnight_check(make, db, enforce):
    from database.models import DuplicateReview
    rid, status = make("Legit Founder Name", country="Germany", founders=["PYTEST Legit Founder Name"],
                       _entity=ent("person", False), _source_excerpt="PYTEST Legit Founder Name baut eine App")
    assert status == "new_master" and rid
    rv = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).one()
    assert rv.review_type == "legitimacy_check" and rv.status == "checking"


def test_a_known_company_is_never_judged_again(make, db, enforce):
    rid, status = make("Legit Known Co", website="pytest-legit-known.com", country="Germany")
    assert status == "new_master"
    rid2, status2 = make("Legit Known Co", website="pytest-legit-known.com", country="Germany",
                         _entity=ent("description_not_name", False))
    assert rid2 == rid and status2 != "rejected"


def test_restore_brings_it_in_and_it_is_not_judged_again(make, db, enforce):
    from database.models import RejectedCandidate, Startup
    from processing import legitimacy
    make("Legit Restore Ventures", country="Germany", _entity=ent("investor_or_fund"),
         _source_excerpt="PYTEST Legit Restore Ventures")
    c = db.query(RejectedCandidate).filter(RejectedCandidate.name == "PYTEST Legit Restore Ventures").one()
    out = legitimacy.restore(db, str(c.id))
    assert out["status"] == "new_master"
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == out["id"]).count() == 1
    assert db.query(RejectedCandidate).filter(RejectedCandidate.id == c.id).one().status == "restored"


def test_not_a_startup_from_the_inbox_moves_it_to_kept_out(make, db, enforce):
    from api.routes.reviews import _do_reject
    from database.models import DuplicateReview, RejectedCandidate, Startup
    rid, _ = make("Legit Inbox Person", country="Germany", _entity=ent("person", False),
                  _source_excerpt="PYTEST Legit Inbox Person spricht")
    rv = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).one()
    rv.status = "pending"
    db.commit()
    out = _do_reject(db, rv)
    assert out["rejected_candidate"]
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == rid).count() == 0
    c = db.query(RejectedCandidate).filter(RejectedCandidate.name == "PYTEST Legit Inbox Person").one()
    assert c.data["name"] == "PYTEST Legit Inbox Person"


def test_keep_from_the_inbox_settles_it(make, db, enforce):
    from api.routes.reviews import _do_approve
    from database.models import DuplicateReview, Startup
    rid, _ = make("Legit Keep Me", country="Germany", _entity=ent("person", False),
                  _source_excerpt="PYTEST Legit Keep Me baut")
    rv = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).one()
    rv.status = "pending"
    db.commit()
    _do_approve(db, rv)
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == rid).one().raw_data["_legitimacy"]["settled"] == "kept by a person"


# ── The overnight check (second opinion → free search → owner) ──────────────

def _held(make, db, name):
    from database.models import DuplicateReview
    rid, _ = make(name, country="Germany", _entity=ent("person", False),
                  _source_excerpt=f"PYTEST {name} baut eine App")
    return rid, db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).one()


def _judge(monkeypatch, **verdict):
    from reasoning.qwen_client import qwen_client
    base = {"entity_type": "startup", "is_startup": True, "company_name": "", "confidence": "high", "reason": "r"}
    monkeypatch.setattr(qwen_client, "judge_entity", lambda *a, **k: {**base, **verdict})


def _search(monkeypatch, official=None):
    from processing import legitimacy
    calls = []
    monkeypatch.setattr(legitimacy, "_web_support",
                        lambda n, c: calls.append(n) or {"query": n, "official": official, "results": []})
    return calls


def test_a_clear_second_opinion_accepts_only_with_its_own_website(make, db, enforce, monkeypatch):
    """Owner, 15 Dec 2026: the model alone never confirms a startup — the
    company GPT called five people in a logo grid startups. Without a website
    the sure opinion goes on to the web search and the owner; once the record
    has a website that spells its name, it is accepted without searching."""
    from database.models import DuplicateReview, Startup
    from processing.legitimacy import check_one
    _judge(monkeypatch)
    calls = _search(monkeypatch)
    rid, _ = make("Legit Night Accept", country="Germany", _entity=ent("organisation"),
                  _source_excerpt="PYTEST Legit Night Accept baut eine App")
    rv = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).one()
    assert check_one(db, rv) == "asks_owner" and rv.status == "pending" and calls

    calls.clear()
    db.query(Startup).filter(Startup.id == rid).update({"website": "https://pytestlegitnightaccept.de"})
    db.commit()
    assert check_one(db, rv) == "accepted" and rv.status == "approved" and not calls

def test_a_person_is_not_accepted_on_the_second_opinion_alone(make, db, enforce, monkeypatch):
    """Paul Ripke, 19 Nov 2026: the extractor said "a person", the second
    opinion said "a startup", and that was enough. Now it needs its own
    website, or the owner decides."""
    from processing.legitimacy import check_one
    _judge(monkeypatch)
    calls = _search(monkeypatch)
    rid, rv = _held(make, db, "Legit Night Person")
    assert check_one(db, rv) == "asks_owner" and rv.status == "pending" and calls
    _search(monkeypatch, official="https://morgenrotlabs.de")
    rid2, rv2 = _held(make, db, "Morgenrot Labs")
    assert check_one(db, rv2) == "accepted"


def test_a_bare_topic_tag_is_kept_out_but_a_described_company_is_not():
    tag = {"name": "Venture Capital", "_entity": ent(), "_link_is_topic_page": True}
    assert _v(tag)["verdict"] == "reject"
    assert _v({**tag, "name": "Thomas Müller", "_entity": ent("person")})["verdict"] == "reject"
    described = {**tag, "name": "Cylib", "one_liner": "Recycelt Lithium-Ionen-Batterien."}
    assert _v(described)["verdict"] == "accept", "real companies arrive by tag links too — with a description"
    assert _v({"name": "Dortmund", "_entity": ent()})["verdict"] == "accept", "no tag link: no new doubt"


def test_storage_judges_a_name_that_only_resembles_a_stored_one(make, db, enforce):
    """Until 24 Nov 2026 only a name matching nothing was judged; a tag that
    looked like a stored company (possible_duplicate) went in unjudged."""
    make("Legit Tag Capital Partners", country="Germany", description="A fund.")
    rid, status = make("Legit Tag Capital", country="Germany", _entity=ent(),
                       website="https://www.deutsche-startups.de/tag/legit-tag-capital/")
    assert (rid, status) == (None, "rejected")


def test_a_clear_non_startup_is_moved_out(make, db, enforce, monkeypatch):
    from database.models import RejectedCandidate, Startup
    from processing.legitimacy import check_one
    _judge(monkeypatch, entity_type="event_or_program", is_startup=False)
    rid, rv = _held(make, db, "Legit Night Event")
    assert check_one(db, rv) == "rejected"
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == rid).count() == 0
    assert db.query(RejectedCandidate).filter(RejectedCandidate.name == "PYTEST Legit Night Event").count() == 1


def test_unsure_then_its_own_website_found_accepts(make, db, enforce, monkeypatch):
    from processing.legitimacy import check_one
    _judge(monkeypatch, confidence="medium")
    _search(monkeypatch, official="https://legitnightweb.de")
    rid, rv = _held(make, db, "Legit Night Web")
    assert check_one(db, rv) == "accepted"


def test_a_founder_name_goes_to_the_owner_with_the_real_name_suggested(make, db, enforce, monkeypatch):
    from database.models import Startup
    from processing.legitimacy import check_one
    _judge(monkeypatch, entity_type="person", is_startup=False, company_name="Handwerk AI")
    calls = _search(monkeypatch)
    rid, rv = _held(make, db, "Legit Night Founder")
    assert check_one(db, rv) == "asks_owner"
    assert rv.status == "pending" and rv.evidence["suggested_name"] == "Handwerk AI"
    assert calls == ["Handwerk AI"], "searches the suggested name"
    assert rv.llm_explanation, "so the nightly explainer leaves it alone"
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == rid).one().name == "PYTEST Legit Night Founder", "never renamed by itself"


def test_the_lookup_never_spends_paid_credits(monkeypatch):
    import ingestion.web_search as ws
    from processing import legitimacy
    used = []
    monkeypatch.setattr(ws, "_PROVIDERS", [(n, (lambda n: lambda *a: used.append(n) or [])(n))
                                           for n in ("exa", "tavily", "serper", "searxng", "duckduckgo")])
    legitimacy._web_support("Some Name", "Berlin")
    assert used and set(used) <= {"searxng", "duckduckgo"}


def test_a_bare_newsletter_name_is_spot_checked_and_never_moved_out(make, db, enforce, monkeypatch):
    """KI Connect / Project A: the 7B labeller said "startup". The overnight
    14B may doubt it — then the OWNER decides; nothing is moved out."""
    from database.models import DuplicateReview, Startup
    from processing.legitimacy import check_one
    rid, status = make("Legit Spot Event", source="newsletter", country="Germany", _entity=ent(),
                       _source_excerpt="PYTEST Legit Spot Event lädt zu Keynotes ein")
    assert status == "new_master"
    rv = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).one()
    assert rv.evidence["spot_check"] and rv.status == "checking"
    _judge(monkeypatch, entity_type="event_or_program", is_startup=False)
    calls = _search(monkeypatch)
    assert check_one(db, rv) == "asks_owner" and rv.status == "pending"
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == rid).count() == 1


def test_a_spot_check_that_finds_nothing_wrong_closes_quietly(make, db, enforce, monkeypatch):
    from database.models import DuplicateReview
    from processing.legitimacy import check_one
    rid, _ = make("Legit Spot Fine", source="newsletter", country="Germany", _entity=ent(),
                  _source_excerpt="PYTEST Legit Spot Fine baut Batterien")
    rv = db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).one()
    _judge(monkeypatch, confidence="medium")
    assert check_one(db, rv) == "accepted"


def test_a_funded_or_websited_newsletter_name_is_not_spot_checked(make, db, enforce):
    from database.models import DuplicateReview
    rid, _ = make("Legit Spot Funded", source="newsletter", country="Germany", funding_stage="Seed",
                  _entity=ent(), _source_excerpt="PYTEST Legit Spot Funded sammelt Seed ein")
    assert db.query(DuplicateReview).filter(DuplicateReview.master_id == rid).count() == 0
