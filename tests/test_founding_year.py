"""
Founding years (processing/founding_year.py): every year carries a proof, a
year is never taken from another company or from the model's memory, and a
person's year is never overwritten.
"""
import pytest

from processing import founding_year as fy

REC = {"id": "1", "name": "Tilde", "website": "https://tilde.example", "city": "Munich", "country": "Germany",
       "founders": [], "what": "software for small businesses", "excerpt": None, "source_url": None}


def _e(url, year, same=True):
    return {"url": url, "text": f"Tilde was founded in {year}", "same": same, "year": year}


def test_only_stated_founding_years_are_passages():
    assert fy.passages("Tilde wurde im Jahr 2021 in München gegründet.")
    assert fy.passages("Founded2026 Munich")
    assert not fy.passages("Raised 3 million in 2021. Copyright 2024.")
    assert not fy.passages("aktiv seit 2019")
    assert "foundingDate: 2020" in fy._plain('<script>{"foundingDate":"2020-03-01"}</script>')
    assert fy.passages(fy._plain('<script>{"foundingDate":"2020-03-01"}</script>'))


def test_the_decision_rules():
    d = fy.decide(REC, [_e("https://tilde.example/about", 2021), _e("https://a.example", 2015)])
    assert (d["status"], d["year"]) == ("proven", 2021), "the company's own site wins"
    d = fy.decide(REC, [_e("https://a.example/1", 2021), _e("https://b.example/2", 2021), _e("https://c.example", 2015)])
    assert (d["status"], d["year"]) == ("proven", 2021), "two independent sites agree"
    d = fy.decide(REC, [_e("https://a.example/1", 2021), _e("https://a.example/2", 2021)])
    assert (d["status"], d["year"]) == ("likely", 2021), "one site twice is one source"
    assert fy.decide(REC, [_e("https://a.example", 2021), _e("https://b.example", 2015)])["status"] == "conflict"
    assert fy.decide(REC, [_e("https://a.example", 1991, same=False)])["status"] == "not_found", "a namesake"


def test_a_year_the_passage_does_not_contain_is_dropped(monkeypatch):
    from reasoning.qwen_client import qwen_client
    monkeypatch.setattr(qwen_client, "routed_json", lambda *a, **k: ({"items": [
        {"i": 1, "same_company": "yes", "year": 2019}, {"i": 2, "same_company": "unsure", "year": 2021}]}, "m"))
    out = fy.judge(REC, [{"url": "https://a.example", "text": "Tilde was founded in 2021"},
                         {"url": "https://b.example", "text": "Tilde was founded in 2021"}])
    assert out[0]["year"] is None and out[1]["same"] is False
    assert fy.decide(REC, out)["status"] == "not_found"


def test_a_passage_naming_a_partner_stays_here_and_the_rest_is_still_judged(monkeypatch):
    from reasoning import cloud_llm
    from reasoning.qwen_client import qwen_client
    monkeypatch.setattr(cloud_llm, "partner_terms", lambda: ["Secretpartner"])
    sent = []
    monkeypatch.setattr(qwen_client, "routed_json", lambda t, sy, prompt, *a, **k: sent.append(prompt) or (
        {"items": [{"i": 1, "same_company": "yes", "year": 2021}]}, "m"))
    out = fy.judge(REC, [{"url": "https://a.example", "text": "Secretpartner and Tilde, founded in 2015"},
                         {"url": "https://b.example", "text": "Tilde was founded in 2021"}])
    assert "Secretpartner" not in sent[0] and [e["year"] for e in out] == [2021]


def test_a_search_that_is_down_is_not_recorded_as_not_found(monkeypatch):
    monkeypatch.setattr(fy, "site_evidence", lambda rec: [])
    monkeypatch.setattr("ingestion.web_search.search", lambda *a, **k: [])
    assert fy.find(REC) is None


@pytest.fixture
def stored(db, make):
    from database.models import Startup

    def _get(name, **f):
        rid, _ = make(name, **f)
        return db.query(Startup).filter(Startup.id == rid).first()
    return _get


def _r(status, year, url="https://x.example"):
    return {"status": status, "year": year, "url": url, "quote": "founded", "seen": {}}


def test_writing_fills_confirms_corrects_and_keeps_history(db, stored):
    from database.models import FieldChange
    s = stored("Yearco Alpha")
    assert fy.apply(db, s, _r("likely", 2021)) == "filled" and s.founded_year == 2021
    assert fy.apply(db, s, _r("proven", 2021)) == "confirmed" and s.founded_year_status == "proven"
    assert fy.apply(db, s, _r("likely", 2015)) == "kept" and s.founded_year == 2021
    assert s.founded_year_status == "conflict"
    assert fy.apply(db, s, _r("proven", 2020)) == "corrected"
    db.refresh(s)
    assert (s.founded_year, s.founded_year_status, s.founded_year_source_url) == (2020, "proven", "https://x.example")
    assert [c.source for c in db.query(FieldChange).filter(
        FieldChange.startup_id == s.id, FieldChange.field == "founded_year")] == ["founding_year"] * 2


def test_a_persons_year_is_never_overwritten_and_a_new_year_loses_the_old_proof(db, stored):
    from fastapi.testclient import TestClient
    from api.main import app
    s = stored("Yearco Beta")
    fy.apply(db, s, _r("proven", 2020))
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    assert client.patch(f"/scout/startup/{s.id}", json={"founded_year": 2018}).status_code == 200
    db.refresh(s)
    assert (s.founded_year, s.founded_year_status, s.founded_year_source_url) == (2018, "manual", None)
    assert fy.apply(db, s, _r("proven", 2020)) == "manual" and s.founded_year == 2018
    t = stored("Yearco Gamma")
    fy.apply(db, t, _r("proven", 2020))
    t.founded_year = 2001
    db.commit()
    assert t.founded_year_status is None, "the proof was for the other year"
    body = client.get("/scout/list", params={"founded": "too_old", "q": "Yearco", "limit": 50}).json()
    assert str(t.id) not in str(body), "an unproven year never counts as too old"


def test_only_a_proven_old_year_keeps_a_new_name_out(db, stored, monkeypatch):
    from database.models import DuplicateReview, RejectedCandidate, Startup
    from processing import legitimacy
    from reasoning.qwen_client import qwen_client
    assert legitimacy.assess({"name": "Oldco", "founded_year": 1980, "website": "https://oldco.example"})["verdict"] == "hold"
    monkeypatch.setattr(qwen_client, "judge_entity", lambda *a, **k: {
        "entity_type": "startup", "confidence": "high", "company_name": "", "reason": "x"})
    for name, status, gone in (("Yearco Old", "proven", True), ("Yearco Maybe", "conflict", False)):
        s = stored(name)
        s.founded_year = 1980
        db.commit()
        rev = DuplicateReview(review_type="legitimacy_check", master_id=s.id, master_name=s.name, evidence={},
                              risk_level="high", confidence=0, status="checking")
        db.add(rev)
        db.commit()
        monkeypatch.setattr(fy, "find", lambda rec, st=status, **k: _r(st, 1980 if st == "proven" else None))
        sid, full = s.id, s.name
        outcome = legitimacy.check_one(db, rev)
        assert (outcome == "rejected") is gone
        assert (db.query(Startup).filter(Startup.id == sid).first() is None) is gone
        assert (db.query(RejectedCandidate).filter(RejectedCandidate.name == full).first() is not None) is gone


def test_nothing_runs_when_the_company_gpt_is_off():
    assert "refused" in fy.run(limit=1)


def test_the_search_services_own_profile_is_not_a_second_source():
    j = [{"url": u, "text": "founded 2025", "same": True, "year": 2025}
         for u in ("https://tavily.com/knowledge/company/x", "https://www.linkedin.com/company/x")]
    out = fy.decide(REC, j)
    assert out["status"] == "likely" and out["seen"] == {"2025": ["linkedin.com"]}


def test_seven_years_is_the_limit_and_a_company_exactly_that_old_still_counts():
    from datetime import date
    from processing import legitimacy
    now = date.today().year
    assert fy.max_age_years() == 7
    assert not fy.too_old(now - 7) and fy.too_old(now - 8) and not fy.too_old(None)
    def verdict(year):
        return legitimacy.assess({"name": "Oldco", "founded_year": year, "website": "https://oldco.example"})["verdict"]
    assert verdict(now - 7) == "accept" and verdict(now - 8) == "hold"


def test_an_unproven_year_never_tips_a_company_into_rejection():
    from datetime import date
    from processing import legitimacy
    label = {"name": "Robotik-Startup"}
    assert legitimacy.assess(label)["verdict"] == "hold"
    assert legitimacy.assess({**label, "founded_year": date.today().year - 8})["verdict"] == "hold"
