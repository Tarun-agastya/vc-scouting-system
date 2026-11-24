"""
Web check, 24 Nov 2026: more evidence, and "Verify now" runs in the worker.

  - the company's own site is read (homepage, Impressum, About), found from
    the stored website or a result whose domain spells the name
  - address and general email are read straight off the Impressum
  - a finding must cite a page the model was shown; a founding year must be
    written on that page; LinkedIn must be a company page
  - POST /scout/startup/{id}/web-verify only queues; GET reports the outcome

No network, no model: the fetch and the search are replaced.
"""
from types import SimpleNamespace as NS

import pytest

from processing import web_verifier as wv

IMPRINT = ("Angaben gemäß § 5 DDG Willi Mobility GmbH Geschäftsadresse (Bürostandort) Westend Tower "
           "Grüneburgweg 58-62 60322 Frankfurt am Main Deutschland Registeranschrift c/o K-1 "
           "BusinessClub GmbH Hanauer Landstr. 204 60314 Frankfurt am Main Vertreten durch die "
           "Geschäftsführer: Tobias Fuchs Kontakt: E-Mail: tobias.fuchs@willidrop.com "
           "support@willidrop.com presse@other.example")


def _rec(**kw):
    base = dict(name="Willidrop", website=None, city="Hannover", country="Germany", address=None,
                contact_info=None, founded_year=None, short_description=None, description=None,
                sub_industry=None, funding_stage=None, employee_count=None, linkedin=None)
    return NS(**{**base, **kw})


def test_cloudflare_protected_email_is_decoded():
    html = ('E-Mail:<a href="/cdn-cgi/l/email-protection#x"><span class="__cf_email__" '
            'data-cfemail="8bf8fefbfbe4f9ffcbfce2e7e7e2eff9e4fba5e8e4e6">[email&#160;protected]</span></a>')
    assert "support@willidrop.com" in wv._decode_cf_emails(html)


def test_imprint_gives_business_address_city_and_role_mailbox_only():
    page = {"own_site": True, "title": "Impressum", "url": "https://willidrop.com/legal-notice",
            "snippet": IMPRINT}
    found = {f["field"]: f["correct_value"] for f in wv._imprint_findings(_rec(), [page])}
    assert found == {"address": "Westend Tower Grüneburgweg 58-62, 60322 Frankfurt am Main",
                     "city": "Frankfurt am Main",
                     "contact_info": "support@willidrop.com"}, "first.last@ and other domains are skipped"
    assert wv._imprint_findings(_rec(address="X", contact_info="y"), [page]) == []
    assert wv._imprint_findings(_rec(), [{**page, "own_site": False}]) == []


def test_own_site_from_stored_website_or_a_result_that_spells_the_name():
    results = [{"url": "https://dealroom.co/news/willidrop"}, {"url": "https://www.willidrop.com/about"}]
    assert wv._own_site(_rec(), results) == "https://www.willidrop.com"
    assert wv._own_site(_rec(website="https://willidrop.de/x"), []) == "https://willidrop.de"
    assert wv._own_site(_rec(), [{"url": "https://ai-beavers.com/shipped/willidrop"}]) is None


def test_search_reads_the_own_site_and_searches_again_when_none_found(monkeypatch):
    calls = []

    def fake_search(q, max_results=5, **kw):
        calls.append(q)
        return ([{"title": "News", "url": "https://dealroom.co/n", "snippet": "x" * 900}] if len(calls) == 1
                else [{"title": "Willidrop", "url": "https://willidrop.com", "snippet": "home"}])

    import ingestion.web_search
    monkeypatch.setattr(ingestion.web_search, "search", fake_search)
    monkeypatch.setattr(wv, "_fetch", lambda url: ("", "Impressum text " * 10) if url.endswith("legal-notice")
                        else ("", None))
    out = wv._search_record(_rec())
    assert calls == ["Willidrop Hannover startup founded", '"Willidrop"']
    assert out[0]["own_site"] and out[0]["url"] == "https://willidrop.com/legal-notice"
    assert all(len(r["snippet"]) <= wv._SITE_CHARS for r in out)
    assert len(out) <= wv._MAX_RESULTS


def test_findings_must_cite_a_shown_page_and_a_year_must_be_on_it():
    results = [{"title": "About", "url": "https://willidrop.com/about", "snippet": "Founded in 2025 in Hannover"}]

    def verdict(field, value, url="https://willidrop.com/about"):
        return {"findings": [{"field": field, "verdict": "contradicted", "correct_value": value,
                              "source_url": url}]}

    rec = _rec()
    assert wv.build_proposal(rec, verdict("founded_year", "2025"), results)["founded_year"]["new"] == "2025"
    assert wv.build_proposal(rec, verdict("founded_year", "2021"), results) == {}, "year not on the page"
    assert wv.build_proposal(rec, verdict("city", "Berlin", "https://invented.example"), results) == {}
    assert wv.build_proposal(rec, verdict("linkedin", "https://www.linkedin.com/in/someone",
                                          "https://willidrop.com/about"), results) == {}
    ok = wv.build_proposal(rec, verdict("linkedin", "https://www.linkedin.com/company/willidrop/"), results)
    assert ok["linkedin"]["new"].endswith("/company/willidrop/")


def test_prompt_marks_empty_fields():
    prompt = wv._build_verification_prompt(_rec(), [])
    assert "  - address: EMPTY" in prompt and "  - city: 'Hannover'" in prompt


# ── Verify now: queued, then reported ────────────────────────────────────────

def test_verify_now_queues_and_reports(make, db, monkeypatch):
    from processing import jobs
    from api.routes import scout

    rid, _ = make("Webcheck Probe", city="Hannover")
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or "job-1")
    monkeypatch.setattr(scout, "_web_check_job", lambda sid, unfinished_only=False: None)
    out = scout.web_verify_startup(str(rid), db=db)
    assert out == {"status": "queued", "job_id": "job-1"}
    assert queued == [("web_verify_selected", {"ids": [str(rid)]})], "the worker does the work, never the API"

    monkeypatch.setattr(scout, "_web_check_job",
                        lambda sid, unfinished_only=False: {"id": "job-1", "status": "running"})
    assert scout.web_verify_startup(str(rid), db=db)["status"] == "running", "a second click joins the first"

    from database.models import Startup
    s = db.query(Startup).filter(Startup.id == rid).first()
    s.verification_evidence = {"reason": "web_verified", "auto_filled": {"website": {"value": "https://x.de"}},
                               "web_verdict": {"identity_match": True, "summary": "ok"},
                               "search_results": [{"title": "Home", "url": "https://x.de", "own_site": True}]}
    db.commit()
    monkeypatch.setattr(scout, "_web_check_job", lambda sid, unfinished_only=False: {
        "id": "job-1", "status": "done", "created_at": None, "started_at": None, "finished_at": None,
        "error": None, "result": {"run_id": "r1"}})
    st = scout.web_verify_status(str(rid), db=db)
    assert st["job"]["status"] == "done" and st["result"]["filled"] == {"website": {"value": "https://x.de"}}
    assert st["result"]["sources"] == [{"title": "Home", "url": "https://x.de", "own_site": True}]
    with pytest.raises(Exception):
        scout.web_verify_startup("00000000-0000-0000-0000-000000000000", db=db)
