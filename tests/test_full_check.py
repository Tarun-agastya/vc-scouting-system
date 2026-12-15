"""
The full check (processing/full_check.py), the subdomain rule it and the
auto-merge share, and the Review Inbox batch filter on duplicate groups — all
15 Dec 2026. No company GPT: the judge is a stub.
"""
import json
from types import SimpleNamespace

import pytest


@pytest.fixture
def row(db):
    """A startup row straight in the table (ingestion would merge same names)."""
    from database.models import Startup
    from tests.conftest import PREFIX

    def _row(name, **kw):
        s = Startup(name=f"{PREFIX} {name}", **kw)
        db.add(s)
        db.commit()
        return s
    return _row


def test_subdomains_of_one_site_are_one_website():
    from processing.auto_merge import site_key
    assert site_key("en.smapone.com") == site_key("smapone.com") == "smapone.com"
    assert site_key("api.echobot.de") == "echobot.de"
    assert site_key("shop.foo.co.uk") == "foo.co.uk"
    assert site_key("acme.webflow.io") == "acme.webflow.io", "a site builder's tenants are different companies"
    assert site_key("mail.gruenderszene.de") is None, "a newsletter's mail host is nobody's website"
    assert site_key("vyoma.de") != site_key("vyoma.space")


def test_same_name_on_a_subdomain_is_no_longer_two_companies():
    from processing.auto_merge import same_entity
    a = {"name": "smapOne", "website": "https://www.smapone.com"}
    b = {"name": "smapOne", "website": "https://en.smapone.com"}
    ok, why = same_entity(a, b)
    assert ok, why


def _v(etype="startup", is_su=True, conf="high", problems=()):
    return {"entity_type": etype, "is_startup": is_su, "confidence": conf, "problems": list(problems),
            "better_name": "", "reason": "r", "model": "gpt-6.1-sol"}


def test_what_the_full_check_does_with_each_verdict():
    from processing.full_check import decide
    s = SimpleNamespace(id="x")
    assert decide(s, _v(), False) == "ok"
    assert decide(s, _v("organisation", False), False) == "move_out"
    assert decide(s, _v("organisation", False), True) == "flag", "a record a person stood up for is never moved"
    assert decide(s, _v("organisation", False, "medium"), False) == "ask"
    assert decide(s, _v("person", False), False) == "ask", "a person's name: the owner renames, never moved"
    assert decide(s, _v("startup", True, "high", ["name_is_a_person"]), False) == "ask"
    assert decide(s, _v("established_company", False, "high", ["established_or_large"]), False) == "flag", \
        "stored year and staff are often wrong (Langdock 'founded 2000') — listed, never moved"
    assert decide(s, _v("startup", True, "high", ["website_not_its_own"]), False) == "flag"
    assert decide(s, None, False) == "ok"
    d = _v("description_not_name", False)
    assert decide(s, d, False) == "move_out", "a description with no company named: nothing to rename to"
    assert decide(s, {**d, "better_name": "Acme"}, False) == "ask", "the text names the real company: the owner renames"
    empty = SimpleNamespace(id="y", description="", short_description="", website="", raw_data={})
    assert decide(empty, _v("description_not_name", False, "low"), False) == "move_out", \
        "an empty record whose name is no name (Sifted's scrambled text) goes"
    assert decide(empty, _v("startup", False, "low"), False) != "move_out", \
        "a name-only possible startup (a logo-grid find) is never moved"


def test_a_report_run_changes_nothing_and_writes_the_verdicts(row, db, monkeypatch, tmp_path):
    from database.models import DuplicateReview, Startup
    from processing import full_check as fc
    monkeypatch.setattr(fc, "REPORT_DIR", tmp_path)
    monkeypatch.setattr(fc, "ready", lambda: (True, ""))
    real = row("Realco", website="https://pytest-realco.example")
    hub = row("Innovation Hub")
    ids = {str(real.id), str(hub.id)}

    monkeypatch.setattr(fc, "candidate_pairs", lambda db, rows: [])
    monkeypatch.setattr(fc, "judge_batch", lambda rows: [
        _v("organisation", False) if "Hub" in r.name else _v() for r in rows])

    out = fc.run(apply=False, pairs=False, ids=list(ids))
    assert out["startups"] == 2 and out["move_out"] == 1 and out["ok"] == 1
    assert db.query(Startup).filter(Startup.id == hub.id).count() == 1, "a report run moves nothing"
    assert db.query(DuplicateReview).filter(DuplicateReview.master_id == hub.id).count() == 0
    rows = [json.loads(x) for x in open(out["report"])]
    assert {r["id"] for r in rows} == ids

    # an apply run reuses the report's verdicts — the model isn't asked again
    monkeypatch.setattr(fc, "judge_batch", lambda rows: pytest.fail("asked the model again"))
    out = fc.run(apply=True, pairs=False, ids=list(ids))
    assert out["reused_verdicts"] == 2 and out["moved_out"] == 1
    assert db.query(Startup).filter(Startup.id == hub.id).count() == 0
    assert db.query(Startup).filter(Startup.id == real.id).count() == 1


def test_refuses_without_the_company_gpt(monkeypatch):
    from processing import full_check as fc
    from reasoning import cloud_llm
    monkeypatch.setattr(cloud_llm, "routed", lambda task, **kw: False)
    assert "refused" in fc.run()


def test_batch_filter_also_narrows_duplicate_groups(row, db):
    from database.models import DuplicateReview
    from processing.duplicate_groups import list_groups
    a, b = row("Batchco"), row("Batchco")
    c, d = row("Otherco"), row("Otherco")
    for (m, i, run) in ((a, b, "pytest-batch-1"), (c, d, "pytest-batch-2")):
        db.add(DuplicateReview(review_type="possible_duplicate", master_id=m.id, master_name=m.name,
                               incoming_id=i.id, incoming_name=i.name, status="pending", run_id=run,
                               risk_level="low"))
    db.commit()
    names = {g["keeper_name"] for g in list_groups(db, run_id="pytest-batch-1")}
    assert a.name in names and c.name not in names


def test_only_an_admin_starts_it_and_never_two_at_once(monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    from processing import full_check as fc, jobs
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or "pytest-job")
    monkeypatch.setattr(jobs, "unfinished", lambda kind=None, requested_by=None: [])
    monkeypatch.setattr(jobs, "latest", lambda kind: None)
    monkeypatch.setattr(fc, "ready", lambda: (True, ""))
    c = TestClient(app, base_url="http://127.0.0.1:8000")
    assert c.post("/reviews/full-check", headers={"X-Pytest-User": "pytest-member@example.invalid"},
                  json={}).status_code == 403
    assert c.post("/reviews/full-check", json={}).json()["status"] == "queued"
    assert c.post("/reviews/full-check", json={"apply": True}).status_code == 200
    assert queued == [("full_check", {"apply": False}), ("full_check", {"apply": True})]
    monkeypatch.setattr(jobs, "unfinished", lambda kind=None, requested_by=None: [{"id": "x"}])
    assert c.post("/reviews/full-check", json={}).status_code == 409
    monkeypatch.setattr(fc, "ready", lambda: (False, "the company GPT is off"))
    assert c.get("/reviews/full-check").json()["ready"] is False
