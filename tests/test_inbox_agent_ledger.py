"""
"What ChatGPT did" (processing/inbox_agent/ledger.py, plans/AGENTIC_INBOX_PLAN.md
A5): every agent action is listed with what Undo needs; Undo goes through the
existing reversible paths and gives the question back to a person for good;
too many undos of one kind pause that kind until the owner turns it back on.
"""
from datetime import datetime, timedelta

import pytest

from tests.conftest import PREFIX
from tests.test_inbox_agent import D, PAGES, _settle, fake_web, review, row, script  # noqa: F401 (fixtures)


def _actions(db, startup_id):
    from database.models import AgentAction
    return db.query(AgentAction).filter(AgentAction.startup_id == startup_id).all()


def _set_city(db, row):
    s = row("Ledgerco", website="https://pytest-ledgerco.example", city="Munich")
    PAGES["https://pytest-ledgerco.example/impressum"] = "Ledgerco GmbH, Hauptstr. 1, 86150 Augsburg"
    r = review(db, "field_update", s, proposed_changes={"city": {"old": "Munich", "new": "Berlin"}})
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-ledgerco.example/impressum"}), decide={
        **D, "action": "set", "field": "city", "value": "Augsburg",
        "proof_url": "https://pytest-ledgerco.example/impressum", "proof_quote": "86150 Augsburg"}))
    assert out["action"] == "set"
    return s, r


def test_a_value_set_is_listed_and_undo_puts_it_back_and_returns_the_question(db, row):
    from processing.inbox_agent import ledger
    from processing.inbox_agent.run import pick
    s, r = _set_city(db, row)
    [a] = _actions(db, s.id)
    assert a.kind == "set" and "Munich" in a.summary and "Augsburg" in a.summary
    assert a.proof_url.endswith("/impressum")
    res = ledger.undo(db, str(a.id), by="pytest")
    assert res["status"] == "undone"
    db.refresh(s), db.refresh(r), db.refresh(a)
    assert s.city == "Munich" and a.undone_at is not None and a.undone_by == "pytest"
    assert r.status == "pending" and r.proposed_changes["city"]["new"] == "Berlin"
    assert r.evidence["agent"]["undone"] is True
    assert str(r.id) not in pick(db, ids=[r.id]), "the agent never acts on it again"
    with pytest.raises(LookupError):
        ledger.undo(db, str(a.id), by="pytest")


def test_undo_refuses_when_the_value_was_changed_since(db, row):
    from processing.inbox_agent import ledger
    s, _ = _set_city(db, row)
    [a] = _actions(db, s.id)
    s.city = "Hamburg"
    db.commit()
    with pytest.raises(ledger.UndoConflict):
        ledger.undo(db, str(a.id), by="pytest")
    db.rollback()
    db.refresh(s)
    assert s.city == "Hamburg", "a later edit is never overwritten"


def test_a_merge_is_listed_and_undo_brings_the_other_record_back(db, row):
    from database.models import Startup
    from processing.inbox_agent import ledger
    a1 = row("Mergeco", website="https://pytest-mergeco.example")
    a2 = row("Mergeco", website="https://pytest-mergeco.example/en")
    PAGES["https://pytest-mergeco.example/impressum"] = f"{a1.name} GmbH — Impressum, Hauptstr. 1, 80331 München"
    r = review(db, "possible_duplicate", a1, a2)
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-mergeco.example/impressum"}), decide={
        **D, "action": "merge", "keeper_id": str(a1.id),
        "proof_url": "https://pytest-mergeco.example/impressum", "proof_quote": "Hauptstr. 1, 80331 München"}))
    assert out["action"] == "merge", out
    loser_id = a2.id
    [a] = _actions(db, a1.id)
    assert a.kind == "merge" and a.undo.get("snapshot_id")
    ledger.undo(db, str(a.id), by="pytest")
    assert db.query(Startup).filter(Startup.id == loser_id).first() is not None


def test_a_move_out_is_listed_and_undo_restores_it(db, row):
    from database.models import RejectedCandidate, Startup
    from processing.inbox_agent import ledger
    s = row("Ledger Hub Movedout")
    name = s.name
    r = review(db, "legitimacy_check", s)
    out = _settle(db, r, script(decide={**D, "action": "not_a_startup", "kind": "organisation"}))
    assert out["action"] == "not_a_startup"
    [a] = _actions(db, s.id)
    assert a.kind == "move_out" and a.undo.get("candidate_id")
    ledger.undo(db, str(a.id), by="pytest")
    assert db.query(Startup).filter(Startup.name == name).count() == 1
    assert db.query(RejectedCandidate).filter(RejectedCandidate.name == name).first().status == "restored"


def test_different_companies_undo_lifts_the_suppression(db, row):
    from database.models import SuppressedMatch
    from processing.inbox_agent import ledger
    a1, a2 = row("Diffco One"), row("Diffco Two")
    r = review(db, "possible_duplicate", a1, a2)
    PAGES["https://pytest-diffco.example"] = "Diffco One builds drones in Munich"
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-diffco.example"}), decide={
        **D, "action": "different", "proof_url": "https://pytest-diffco.example",
        "proof_quote": "Diffco One builds drones in Munich"}))
    assert out["action"] == "different", out
    supp = lambda: db.query(SuppressedMatch).filter(SuppressedMatch.master_id == a1.id,  # noqa: E731
                                                    SuppressedMatch.kind == "known_different").count()
    assert supp() == 1
    [a] = _actions(db, a1.id)
    ledger.undo(db, str(a.id), by="pytest")
    db.refresh(r)
    assert r.status == "pending" and supp() == 0


def _fake_history(db, kind, n, undone):
    from database.models import AgentAction
    now = datetime.utcnow()
    for i in range(n):
        db.add(AgentAction(kind=kind, startup_name=f"{PREFIX} history {i}", summary="x", undo={},
                           at=now + timedelta(seconds=i),
                           undone_at=now if i < undone else None, undone_by="pytest" if i < undone else None))
    db.commit()


def test_too_many_undos_pause_that_kind_until_the_owner_turns_it_back_on(db, row):
    from processing.inbox_agent import ledger
    _fake_history(db, "set", 50, undone=6)            # 12% of the last 50
    assert "set" in ledger.stopped_kinds(db)
    s = row("Pausedco", website="https://pytest-pausedco.example", city="Munich")
    PAGES["https://pytest-pausedco.example/impressum"] = "Pausedco GmbH, 86150 Augsburg"
    r = review(db, "field_update", s, proposed_changes={"city": {"old": "Munich", "new": "Berlin"}})
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-pausedco.example/impressum"}), decide={
        **D, "action": "set", "field": "city", "value": "Augsburg",
        "proof_url": "https://pytest-pausedco.example/impressum", "proof_quote": "86150 Augsburg"}))
    assert out["action"] == "unsure" and "paused" in out["why"]
    db.refresh(s)
    assert s.city == "Munich"
    ledger.resume(db, "set", by=f"{PREFIX} owner")
    assert "set" not in ledger.stopped_kinds(db), "only actions after the resume count"


def test_five_undos_in_fifty_do_not_pause(db):
    from processing.inbox_agent import ledger
    _fake_history(db, "rename", 50, undone=5)          # exactly 10%: not more than
    assert "rename" not in ledger.stopped_kinds(db)


def test_the_card_endpoint_and_undo_endpoint(db, row):
    from fastapi.testclient import TestClient
    from api.main import app
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    s, _ = _set_city(db, row)
    body = client.get("/reviews/agent").json()
    assert {"runs", "actions", "kinds", "nightly", "stop_rule"} <= set(body)
    mine = [a for a in body["actions"] if a["startup_id"] == str(s.id)]
    assert mine and mine[0]["can_undo"]
    assert client.post(f"/reviews/agent/{mine[0]['id']}/undo").status_code == 200
    assert client.post(f"/reviews/agent/{mine[0]['id']}/undo").status_code == 404
    member = {"X-Pytest-User": "pytest-member@example.invalid"}
    assert client.post("/reviews/agent/resume", json={"kind": "set"}, headers=member).status_code == 403


def test_the_digest_lists_actions_to_spot_check(db, row):
    from processing.digest import build_digest
    _set_city(db, row)
    _, body = build_digest(db)
    assert "Spot-check" in body
    picks = [l for l in body.splitlines() if l.startswith("    - ")]
    assert 1 <= len(picks) <= 5, "at most 5 picked at random from the window's actions"
