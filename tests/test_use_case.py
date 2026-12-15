"""
Ask HubDrive (processing/use_case.py, api/routes/usecases.py).

  - the model's breakdown is cleaned: known industries/clusters only, region
    DACH by default, at most five needs
  - the region rule: DACH only, a startup with no stored country is left out
    unless the person includes them
  - a "strong" fit must quote the stored text, or it is shown as partial
  - the search never goes to the web and never changes a startup
  - a request is deleted into the Trash and comes back with its results
  - the pasted text is forgotten after 90 days, the results stay

No test calls the model: the model calls are replaced, the rest runs on the
live database with PYTEST-named rows (tests/conftest.py removes them).
"""
import asyncio
from datetime import datetime, timedelta

import pytest

from processing import actor, use_case

MEMBER = "pytest-member@example.invalid"


@pytest.fixture(autouse=True)
def _schema():
    from database.connection import init_db
    init_db()


def _crit(**kw):
    return {"region": "DACH", "countries": [], "founded_after": 0, "funding_stages": [],
            "include_unknown_country": False, **kw}


def _row(country=None, city=None, founded_year=None, funding_stage=None):
    return {"country": country, "city": city, "founded_year": founded_year, "funding_stage": funding_stage}


# ── Understanding the request ────────────────────────────────────────────────

def test_the_breakdown_keeps_only_known_labels_and_defaults_to_dach():
    raw = {"areas": [{"title": f"Need {i}", "summary": "Startups that make low-carbon concrete.",
                      "keywords": ["concrete", "Beton", "concrete"], "exclude_keywords": [],
                      "industries": ["Construction & Real Estate", "Made-up Industry"],
                      "tech_clusters": ["Aggregates, Concrete & Cement Tech", "Nonsense"]} for i in range(7)],
           "criteria": {"region": "Mars", "countries": ["Schweiz", "Deutschland"], "founded_after": 1700,
                        "funding_stages": []},
           "private_terms": ["DACHSER", "Tarun"]}
    bd = use_case.validate(raw)
    assert len(bd["areas"]) == 5
    a = bd["areas"][0]
    assert a["industries"] == ["Construction & Real Estate"]
    assert a["tech_clusters"] == ["Aggregates, Concrete & Cement Tech"]
    assert a["keywords"] == ["concrete", "Beton"]
    assert bd["criteria"]["region"] == "DACH"
    assert bd["criteria"]["countries"] == ["switzerland", "germany"]
    assert bd["criteria"]["founded_after"] == 0
    assert bd["criteria"]["include_unknown_country"] is False
    assert bd["private_terms"] == ["DACHSER", "Tarun"]


def test_the_catch_all_label_is_never_a_search_label():
    # 1 Dec 2026: the model answered a data-privacy request with "Other /
    # Uncategorized"; every unclassified record got the tag boost and the top 20
    # were space and hospitality firms, while anymize and caralegal sank.
    raw = {"areas": [{"title": "Data privacy", "summary": "Startups that anonymise personal data.",
                      "keywords": ["anonymization"], "exclude_keywords": [],
                      "industries": ["Other / Uncategorized", "Cybersecurity"],
                      "tech_clusters": ["Other / Uncategorized"]}]}
    a = use_case.validate(raw)["areas"][0]
    assert a["industries"] == ["Cybersecurity"]
    assert a["tech_clusters"] == []


# ── The region rule ──────────────────────────────────────────────────────────

def test_dach_only_leaves_out_other_countries_and_unknown_ones():
    assert use_case._passes(_row("Germany"), _crit()) is None
    assert use_case._passes(_row("Österreich"), _crit()) is None
    assert use_case._passes(_row("Netherlands"), _crit()) == "outside DACH"
    assert use_case._passes(_row(None), _crit()) == "no country"
    assert use_case._passes(_row(None), _crit(include_unknown_country=True)) is None
    assert use_case._passes(_row("Netherlands"), _crit(region="EU")) is None
    assert use_case._passes(_row("United States"), _crit(region="EU")) == "outside the EU"


def test_named_countries_and_founding_year():
    swiss = _crit(countries=["switzerland"])
    assert use_case._passes(_row("Schweiz"), swiss) is None
    assert use_case._passes(_row("Germany"), swiss) == "other country"
    young = _crit(founded_after=2020)
    assert use_case._passes(_row("Germany", founded_year=2015), young) == "too old"
    assert use_case._passes(_row("Germany", founded_year=2022), young) is None
    assert use_case._passes(_row("Germany"), young) is None, "an unknown year is not a reason to drop it"


# ── Judging ──────────────────────────────────────────────────────────────────

CAND = {"id": "x", "name": "Probe", "short_description": "Carbon fibre instead of steel in precast concrete.",
        "description": "Kahnt builds a plant for CO2-storing carbon-concrete elements."}


def test_a_strong_fit_needs_a_quote_from_the_stored_text():
    ok = use_case.apply_judgement(CAND, {"fit": "strong", "quote": "carbon fibre instead of steel",
                                         "reason": "Fits.", "usp_line": "Carbon instead of steel"})
    assert (ok["fit"], ok["grounded"]) == ("strong", True)
    made_up = use_case.apply_judgement(CAND, {"fit": "strong", "quote": "zero-emission cement for asphalt",
                                              "reason": "Fits.", "usp_line": "x"})
    assert (made_up["fit"], made_up["grounded"], made_up["quote"]) == ("partial", False, "")
    assert "Not backed" in made_up["reason"]
    one_word = use_case.apply_judgement(CAND, {"fit": "strong", "quote": "concrete", "reason": "", "usp_line": ""})
    assert one_word["fit"] == "partial", "a single word proves nothing"


def test_no_description_is_not_judged_and_a_no_fit_has_no_usp():
    empty = use_case.apply_judgement({**CAND, "short_description": "", "description": None},
                                     {"fit": "strong", "quote": "", "reason": "", "usp_line": ""})
    assert empty["fit"] == "unjudged"
    no = use_case.apply_judgement(CAND, {"fit": "no", "quote": "", "reason": "Other field.", "usp_line": "x"})
    assert (no["fit"], no["usp_line"]) == ("no", "")


def test_judge_batch_maps_answers_back_by_number(monkeypatch):
    from reasoning.qwen_client import qwen_client

    seen = {}

    def fake(title, summary, startups):
        seen["sent"] = startups
        return {"judgements": [{"n": 2, "fit": "no", "quote": "", "reason": "Other field.", "usp_line": ""},
                               {"n": 1, "fit": "strong", "quote": "carbon fibre instead of steel",
                                "reason": "Fits.", "usp_line": "Carbon instead of steel"}]}

    monkeypatch.setattr(qwen_client, "judge_fit_batch", fake)
    empty = {**CAND, "name": "Empty", "short_description": "", "description": ""}
    out = use_case.judge_batch({"title": "T", "summary": "S"}, [CAND, empty, {**CAND, "name": "Other"}])
    assert [o["fit"] for o in out] == ["strong", "unjudged", "no"]
    assert [s["name"] for s in seen["sent"]] == ["Probe", "Other"], "a startup with no text is not sent"


# ── The whole search, stored ─────────────────────────────────────────────────

AREA = {"title": "Low-carbon concrete", "summary": "Startups that make concrete with less CO2.",
        "keywords": ["concrete"], "exclude_keywords": [], "industries": [], "tech_clusters": []}


def _use_case(db, **kw):
    from database.models import UseCase
    uc = UseCase(title="PYTEST request", raw_text="Startups für CO2-armen Beton", status="understood",
                 breakdown=use_case.validate({"areas": [AREA], "criteria": {"region": "DACH"}}),
                 created_by=MEMBER, **kw)
    db.add(uc)
    db.commit()
    return uc


def test_analyse_stores_judged_results_and_never_touches_the_web(db, make, monkeypatch):
    from database.models import Startup, UseCaseCandidate
    from ingestion import web_search

    rid, _ = make("Concrete Probe", country="Germany", city="Ulm",
                  description="Makes concrete with carbon fibre instead of steel reinforcement.")
    probe = {"id": str(rid), "name": "PYTEST Concrete Probe", "short_description": None,
             "description": "Makes concrete with carbon fibre instead of steel reinforcement.",
             "relevance_score": 0.9, "matched_signals": ["keywords: concrete"]}
    monkeypatch.setattr(use_case, "search_db", lambda db, bd: {"areas": [[probe]], "pool": 1, "left_out": {"no country": 3}})
    monkeypatch.setattr(use_case, "judge_batch", lambda area, batch: [
        {"fit": "strong", "reason": "Fits.", "quote": "carbon fibre instead of steel", "grounded": True,
         "usp_line": "Carbon instead of steel"} for _ in batch])
    calls = []
    monkeypatch.setattr(web_search, "search", lambda *a, **k: calls.append(a) or [])

    uc = _use_case(db)
    before = db.query(Startup).filter(Startup.id == rid).one().description
    with actor.acting_as(MEMBER):
        out = asyncio.run(use_case.analyse(str(uc.id)))
    assert out["counts"] == {"strong": 1}
    assert calls == [], "the database search must never go to the web"
    db.expire_all()
    rows = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
    assert [(r.name, r.fit, r.stage, r.changed_by) for r in rows] == [("PYTEST Concrete Probe", "strong", "found", MEMBER)]
    assert db.query(Startup).filter(Startup.id == rid).one().description == before

    rows[0].stage, rows[0].note = "shortlisted", "call Monday"
    db.commit()
    asyncio.run(use_case.analyse(str(uc.id)))
    db.expire_all()
    again = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
    assert [(r.stage, r.note) for r in again] == [("shortlisted", "call Monday")], "a new search keeps the stage"


def test_old_pasted_texts_are_forgotten_but_results_stay(db):
    from database.models import UseCase

    old = _use_case(db, created_at=datetime.utcnow() - timedelta(days=91))
    new = _use_case(db)
    use_case.forget_old_texts(db)
    db.expire_all()
    old, new = db.get(UseCase, old.id), db.get(UseCase, new.id)
    assert old.raw_text is None and old.raw_text_deleted_at is not None and old.breakdown
    assert new.raw_text


# ── Through the API ──────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    from processing import jobs

    queued = []
    # Never queue for the live worker: it would run the model on test text.
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or "pytest-job")
    monkeypatch.setattr(jobs, "get", lambda job_id: None)
    c = TestClient(app, base_url="http://127.0.0.1:8000")
    c.queued = queued
    return c


def test_a_request_is_read_searched_edited_and_deleted_into_the_trash(client, db):
    from processing import trash

    r = client.post("/usecases", json={"text": "Wir suchen Startups für CO2-armen Beton", "title": "PYTEST beton", "no_partner": True})
    assert r.status_code == 200, r.text
    uc = r.json()
    assert uc["status"] == "new" and client.queued[-1][0] == "use_case_breakdown"
    assert client.post(f"/usecases/{uc['id']}/search").status_code == 409, "not understood yet"

    bd = {"areas": [AREA], "criteria": {"region": "DACH", "include_unknown_country": True}}
    r = client.patch(f"/usecases/{uc['id']}", json={"breakdown": bd})
    assert r.status_code == 200 and r.json()["breakdown"]["criteria"]["include_unknown_country"] is True
    assert client.patch(f"/usecases/{uc['id']}", json={"breakdown": {"areas": []}}).status_code == 422

    r = client.post(f"/usecases/{uc['id']}/search")
    assert r.status_code == 200 and r.json()["status"] == "searching"
    assert client.queued[-1] == ("use_case_analyse", {"use_case_id": uc["id"], "by": "owner"})
    assert any(u["id"] == uc["id"] for u in client.get("/usecases").json()["use_cases"])

    assert client.delete(f"/usecases/{uc['id']}").status_code == 422, "no reason, no delete"
    r = client.delete(f"/usecases/{uc['id']}", headers={"X-Delete-Reason": "Test%20request"})
    assert r.status_code == 200
    assert client.get(f"/usecases/{uc['id']}").status_code == 404
    trash.restore(db, r.json()["trash_id"])
    back = client.get(f"/usecases/{uc['id']}").json()
    assert back["text"] == "Wir suchen Startups für CO2-armen Beton" and back["breakdown"]["areas"][0]["title"] == AREA["title"]


def test_the_page_never_shows_the_private_names(client, db):
    from database.models import UseCase

    r = client.post("/usecases", json={"text": "Anfrage von DACHSER", "title": "PYTEST private", "partner": "DACHSER"})
    uc = db.get(UseCase, r.json()["id"])
    uc.breakdown = use_case.validate({"areas": [AREA], "private_terms": ["DACHSER"]})
    db.commit()
    got = client.get(f"/usecases/{uc.id}").json()
    assert got["breakdown"]["private_terms"] == 1
    assert "DACHSER" not in str(got["breakdown"])


# ── 2 Dec 2026: enough to judge a startup on the page, and its one-pager ─────

def test_a_one_pager_is_found_by_record_name_or_website():
    from api.routes.usecases import _domain, _one_pager_for

    pages = {"id": {"rec-1": "kiprotect"}, "name": {"anymize": "anymize"},
             "domain": {"voliro.com": "voliro"}, "making": {"rec-9"}}
    assert _domain("https://www.Voliro.com/company/") == "voliro.com"
    assert _one_pager_for(pages, "rec-1", "Other name", None) == {"status": "ready", "slug": "kiprotect"}
    assert _one_pager_for(pages, "x", "Voliro AG", "voliro.com")["slug"] == "voliro"
    assert _one_pager_for(pages, "x", "anymize", "")["slug"] == "anymize"
    assert _one_pager_for(pages, "rec-9", "anymize", "")["status"] == "making"
    assert _one_pager_for(pages, "x", "Unknown GmbH", "unknown.de") == {"status": "none", "slug": None}


def test_the_judge_sees_team_and_funding_and_must_say_why_for_this_need():
    from reasoning.prompts import USE_CASE_FIT_PROMPT

    text = use_case._judge_text({"city": "Kiel", "country": "Germany", "founded_year": 2025,
                                 "employee_count": "11-50", "funding_stage": "Seed",
                                 "short_description": "Anonymises personal data before AI use."})
    assert "team 11-50" in text and "Seed" in text and "founded 2025" in text
    assert "WHY" in USE_CASE_FIT_PROMPT and "generic sentence" in USE_CASE_FIT_PROMPT


def test_the_why_line_does_not_repeat_the_fit():
    c = {"short_description": "Anonymises personal data before it reaches AI models."}
    j = {"fit": "strong", "quote": "Anonymises personal data before it reaches AI models",
         "reason": "Strong: removes personal data before AI — exactly what the need asks.",
         "usp_line": "x", "usp_line_de": "x"}
    assert use_case.apply_judgement(c, j)["reason"] == "removes personal data before AI — exactly what the need asks."


def test_judging_runs_side_by_side_only_when_the_cloud_judges(db, monkeypatch):
    """C3 (Dec 2026): with judge_fit in the cloud, several batches go at once
    and skip the GPU lock; locally, one at a time as always. Order is kept."""
    import threading
    import time as _time
    from config import settings
    from reasoning import cloud_llm

    cands = [{"id": None, "name": f"PYTEST Cand {i}", "short_description": None, "description": "Beton.",
              "relevance_score": 0.5, "matched_signals": []} for i in range(8)]
    monkeypatch.setattr(use_case, "search_db", lambda db, bd: {"areas": [cands], "pool": 8, "left_out": {}})
    monkeypatch.setattr(settings, "usecase_judge_batch", 2)
    monkeypatch.setattr(settings, "cloud_llm_concurrency", 4)
    state = {"now": 0, "max": 0, "order": []}
    guard = threading.Lock()

    def judge(area, batch):
        with guard:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        _time.sleep(0.05)
        with guard:
            state["now"] -= 1
            state["order"] += [c["name"] for c in batch]
        return [{"fit": "partial", "reason": "r", "quote": "", "grounded": False, "usp_line": ""} for _ in batch]
    monkeypatch.setattr(use_case, "judge_batch", judge)
    merged = {}
    monkeypatch.setattr(use_case, "merge_results", lambda db, uc, bd, judged: merged.update(
        names=[c["name"] for _, _, c, _ in judged]))

    uc = _use_case(db)
    with actor.acting_as(MEMBER):
        asyncio.run(use_case.analyse(str(uc.id)))
    assert state["max"] == 1, "the local model judges one batch at a time"

    state.update(max=0, order=[])
    monkeypatch.setattr(cloud_llm, "routed", lambda task: task == "judge_fit")
    with actor.acting_as(MEMBER):
        asyncio.run(use_case.analyse(str(uc.id)))
    assert state["max"] >= 2, "the cloud judges several batches at once"
    assert merged["names"] == [c["name"] for c in cands], "results keep their order"
