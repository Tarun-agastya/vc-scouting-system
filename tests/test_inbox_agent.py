"""
The Review Inbox agent (processing/inbox_agent, plans/AGENTIC_INBOX_PLAN.md,
owner decisions 15 Dec 2026). The company GPT is a script and the web is a
dict of fake pages: what is tested is the CHECK — a decision is carried out
only with a quote that is really on a page the agent opened, under the
owner's rules — and that every action goes through the reversible paths.
"""
import json

import pytest

PAGES = {}            # url -> text the fake web serves


@pytest.fixture(autouse=True)
def fake_web(monkeypatch):
    from ingestion import web_search
    from processing import page_fetch
    PAGES.clear()

    def fetch(url, render_if_empty=True, timeout=12):
        text = PAGES.get(url)
        return {"ok": text is not None, "status": 200 if text else 404, "final_url": url,
                "html": "", "text": text or "", "error": None if text else "HTTP 404"}
    monkeypatch.setattr(page_fetch, "fetch", fetch)
    monkeypatch.setattr(web_search, "search", lambda q, max_results=8, providers=None, timeout=15.0: [])
    import api.routes.reviews as rr
    monkeypatch.setattr(rr, "_reindex", lambda db, row: None)
    yield


@pytest.fixture
def row(db):
    from database.models import Startup
    from tests.conftest import PREFIX

    def _row(name, **kw):
        s = Startup(name=f"{PREFIX} {name}", **kw)
        db.add(s)
        db.commit()
        return s
    return _row


def review(db, kind, master, incoming=None, **kw):
    from database.models import DuplicateReview
    r = DuplicateReview(review_type=kind, master_id=master.id, master_name=master.name,
                        incoming_id=incoming.id if incoming else None,
                        incoming_name=incoming.name if incoming else master.name,
                        status="pending", risk_level="low", **kw)
    db.add(r)
    db.commit()
    return r


def script(*tool_calls, decide):
    """A fake chat_tools: runs the given tool calls through the real Toolbox
    (so the fetch log is real), then returns `decide`."""
    def chat(task, system, user, tools, run_tool, **kw):
        steps = []
        for name, args in tool_calls:
            run_tool(name, args)
            steps.append({"tool": name, "args": args})
        return {"decision": decide, "steps": steps, "model": "gpt-6.1-sol", "usd": 0.01, "turns": 3}
    return chat


def _settle(db, r, chat, apply=True, protected=frozenset()):
    from processing.inbox_agent.agent import settle
    return settle(db, r, apply=apply, protected=protected, chat=chat)


D = dict(confidence="high", reason="r", best_guess="", findings=[], keeper_id="", field="", value="",
         website_found="", new_name="", kind="startup", proof_url="", proof_quote="")


# ── duplicates ───────────────────────────────────────────────────────────────

def test_merge_with_its_own_site_naming_both(db, row):
    from database.models import Startup
    a = row("Nktek", website="https://pytest-nktek.example")
    b = row("HerdTek")
    PAGES["https://pytest-nktek.example/about"] = f"{a.name} (formerly {b.name}) builds herd sensors in Kempten."
    r = review(db, "possible_duplicate", a, b)
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-nktek.example/about"}), decide={
        **D, "action": "merge", "keeper_id": str(a.id), "proof_url": "https://pytest-nktek.example/about",
        "proof_quote": f"{a.name} (formerly {b.name})"}))
    assert out["result"] == "done" and out["action"] == "merge"
    assert db.query(Startup).filter(Startup.id == b.id).first() is None
    db.refresh(r)
    assert r.status == "approved" and r.evidence["auto_merge"]["via"] == "inbox agent"


def test_no_merge_on_a_quote_from_a_page_it_never_opened(db, row):
    from database.models import Startup
    a, b = row("Samename"), row("Samename")
    r = review(db, "possible_duplicate", a, b)
    out = _settle(db, r, script(decide={**D, "action": "merge", "keeper_id": str(a.id),
                                        "proof_url": "https://made-up.example", "proof_quote": "same company",
                                        "findings": [{"url": "https://x.example", "says": "a hint"}]}))
    assert out["action"] == "unsure" and db.query(Startup).filter(Startup.id == b.id).count() == 1
    db.refresh(r)
    assert r.status == "pending" and "a hint" in r.llm_explanation, "the owner gets the findings"


def test_no_merge_on_a_news_page_naming_only_one(db, row):
    a, b = row("Alpha Robotics", website="https://pytest-alpha.example"), row("Alphabot")
    PAGES["https://news.pytest.example/a"] = f"{a.name} raised money."
    r = review(db, "possible_duplicate", a, b)
    out = _settle(db, r, script(("fetch_page", {"url": "https://news.pytest.example/a"}), decide={
        **D, "action": "merge", "keeper_id": str(a.id), "proof_url": "https://news.pytest.example/a",
        "proof_quote": f"{a.name} raised money"}))
    assert out["action"] == "unsure"


def test_different_companies_are_suppressed(db, row):
    from database.models import SuppressedMatch
    a, b = row("Different One"), row("Different Two")
    r = review(db, "possible_duplicate", a, b)
    out = _settle(db, r, script(decide={**D, "action": "different"}))
    assert out["action"] == "different"
    db.refresh(r)
    assert r.status == "rejected"
    assert db.query(SuppressedMatch).filter(SuppressedMatch.master_id == a.id).count() == 1


# ── field questions ──────────────────────────────────────────────────────────

def test_a_value_proven_on_its_own_site_is_set_and_logged(db, row):
    from database.models import FieldChange
    s = row("Cityco", website="https://pytest-cityco.example", city="Munich")
    PAGES["https://pytest-cityco.example/impressum"] = "Cityco GmbH, Hauptstr. 1, 86150 Augsburg"
    r = review(db, "field_update", s, proposed_changes={"city": {"old": "Munich", "new": "Berlin"}})
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-cityco.example/impressum"}), decide={
        **D, "action": "set", "field": "city", "value": "Augsburg",
        "proof_url": "https://pytest-cityco.example/impressum", "proof_quote": "86150 Augsburg"}))
    assert out["action"] == "set"
    db.refresh(s), db.refresh(r)
    assert s.city == "Augsburg" and r.status == "approved", "neither proposal fit: the agent's proven value wins"
    ch = db.query(FieldChange).filter(FieldChange.startup_id == s.id, FieldChange.field == "city").first()
    assert ch is not None and ch.source == "inbox agent"


def test_no_value_from_someone_elses_site(db, row):
    s = row("Thirdco", website="https://pytest-thirdco.example", city="Munich")
    PAGES["https://directory.pytest.example/thirdco"] = "Thirdco is based in Berlin"
    r = review(db, "field_update", s, proposed_changes={"city": {"old": "Munich", "new": "Berlin"}})
    out = _settle(db, r, script(("fetch_page", {"url": "https://directory.pytest.example/thirdco"}), decide={
        **D, "action": "set", "field": "city", "value": "Berlin",
        "proof_url": "https://directory.pytest.example/thirdco", "proof_quote": "based in Berlin"}))
    assert out["action"] == "unsure"
    db.refresh(s)
    assert s.city == "Munich"


# ── "Is this a startup?" ─────────────────────────────────────────────────────

def test_a_person_with_no_company_found_goes_to_kept_out(db, row):
    from database.models import RejectedCandidate, Startup
    s = row("Nils Meyerson")
    r = review(db, "legitimacy_check", s)
    out = _settle(db, r, script(("search_web", {"query": "a"}), ("search_web", {"query": "b"}),
                                decide={**D, "action": "person_no_company", "kind": "person"}))
    assert out["action"] == "person_no_company"
    assert db.query(Startup).filter(Startup.id == s.id).first() is None
    assert db.query(RejectedCandidate).filter(RejectedCandidate.name == s.name).count() == 1, "restorable"


def test_one_search_is_not_enough_to_give_up_on_a_person(db, row):
    s = row("Petra Quicksearch")
    r = review(db, "legitimacy_check", s)
    out = _settle(db, r, script(("search_web", {"query": "a"}),
                                decide={**D, "action": "person_no_company", "kind": "person"}))
    assert out["action"] == "unsure"


def test_rename_to_the_company_the_page_ties_to_the_person(db, row):
    s = row("Anna Founderin", raw_data={"founders": []})
    new = f"{s.name.split()[0]} Kitandkin"
    PAGES["https://pytest-kitandkin.example/team"] = f"{new} was founded by {s.name.split(' ', 1)[1]}."
    PAGES["https://pytest-kitandkin.example/team"] = f"{new} was founded by {s.name}."
    r = review(db, "legitimacy_check", s)
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-kitandkin.example/team"}), decide={
        **D, "action": "rename", "new_name": new, "proof_url": "https://pytest-kitandkin.example/team",
        "proof_quote": f"{new} was founded by"}))
    assert out["action"] == "rename"
    db.refresh(s), db.refresh(r)
    assert s.name == new and r.status == "approved"


def test_a_record_a_person_stood_up_for_is_never_moved(db, row):
    from database.models import Startup
    s = row("Protected Hub")
    r = review(db, "legitimacy_check", s)
    out = _settle(db, r, script(decide={**D, "action": "not_a_startup", "kind": "organisation"}),
                  protected=frozenset({str(s.id)}))
    assert out["action"] == "unsure" and db.query(Startup).filter(Startup.id == s.id).count() == 1


def test_an_established_company_is_never_moved(db, row):
    s = row("Oldco")
    r = review(db, "legitimacy_check", s)
    out = _settle(db, r, script(decide={**D, "action": "not_a_startup", "kind": "established_company"}))
    assert out["action"] == "unsure"


def test_report_mode_changes_nothing(db, row):
    from database.models import Startup
    s = row("Some Hub")
    r = review(db, "legitimacy_check", s)
    out = _settle(db, r, script(decide={**D, "action": "not_a_startup", "kind": "organisation"}), apply=False)
    assert out["result"] == "done" and out["action"] == "not_a_startup"
    db.refresh(r)
    assert r.status == "pending" and "agent" not in (r.evidence or {})
    assert db.query(Startup).filter(Startup.id == s.id).count() == 1


# ── the run ──────────────────────────────────────────────────────────────────

def test_a_run_writes_a_report_and_respects_the_selection(db, row, monkeypatch, tmp_path):
    from processing.inbox_agent import run as runmod
    monkeypatch.setattr(runmod, "REPORT_DIR", tmp_path)
    s1, s2 = row("Run Hub One"), row("Run Hub Two")
    r1, r2 = review(db, "legitimacy_check", s1), review(db, "legitimacy_check", s2)
    out = runmod.run(apply=False, ids=[str(r1.id), str(r2.id)], usd_cap=5,
                     chat=script(decide={**D, "action": "not_a_startup", "kind": "organisation"}))
    assert out["questions"] == 2 and out["done"] == 2 and out["usd"] == 0.02
    lines = [json.loads(x) for x in open(out["report"])]
    assert {l["review"] for l in lines} == {str(r1.id), str(r2.id)}


def test_two_questions_on_one_field_are_settled_together(db, row):
    """COBY had two open tag questions; settled one by one, the second would
    overwrite the first (the 12 Aug 2026 clobber)."""
    s = row("Cobyco", website="https://pytest-cobyco.example", tags=["Old"])
    PAGES["https://pytest-cobyco.example/"] = "An AI plush buddy for children."
    r1 = review(db, "field_update", s, proposed_changes={"tags": {"old": ["Old"], "new": ["AI", "Assistive"]}})
    r2 = review(db, "field_update", s, proposed_changes={"tags": {"old": ["Old"], "new": ["AI", "Companion"]}})
    seen = {}

    def chat(task, system, user, tools, run_tool, **kw):
        seen["goal"] = user
        run_tool("fetch_page", {"url": "https://pytest-cobyco.example/"})
        return {"decision": {**D, "action": "set", "field": "tags", "value": "['AI', 'Companion Devices']",
                             "proof_url": "https://pytest-cobyco.example/", "proof_quote": "AI plush buddy"},
                "steps": [], "model": "gpt-6.1-sol", "usd": 0.01}
    out = _settle(db, r1, chat)
    assert "Assistive" in seen["goal"] and "Companion" in seen["goal"], "it saw both proposals"
    assert out["action"] == "set"
    db.refresh(s), db.refresh(r1), db.refresh(r2)
    assert s.tags == ["AI", "Companion Devices"]
    assert r1.status == "approved" and r2.status == "approved", "both questions settled by one decision"


def test_same_name_duplicates_merge_on_a_news_page_naming_them(db, row):
    from database.models import Startup
    a, b = row("Arcosx"), row("Arcosx")
    PAGES["https://news.pytest.example/arcosx"] = f"Das Münchner Startup {a.name} hat 5,5 Millionen Euro erhalten."
    r = review(db, "possible_duplicate", a, b)
    out = _settle(db, r, script(("fetch_page", {"url": "https://news.pytest.example/arcosx"}), decide={
        **D, "action": "merge", "keeper_id": str(a.id), "proof_url": "https://news.pytest.example/arcosx",
        "proof_quote": "hat 5,5 Millionen Euro erhalten"}))
    assert out["action"] == "merge" and db.query(Startup).filter(Startup.id == b.id).first() is None


def test_tags_without_a_website_are_judged_from_the_description(db, row):
    s = row("Nositeco", tags=["Old"])
    r = review(db, "field_update", s, proposed_changes={"tags": {"old": ["Old"], "new": ["Food"]}})
    out = _settle(db, r, script(decide={**D, "action": "set", "field": "tags", "value": "Food, Nutrition"}))
    assert out["action"] == "set"
    db.refresh(s)
    assert s.tags == ["Food", "Nutrition"]
    r2 = review(db, "field_update", s, proposed_changes={"city": {"old": "Munich", "new": "Berlin"}})
    out = _settle(db, r2, script(decide={**D, "action": "set", "field": "city", "value": "Berlin"}))
    assert out["action"] == "unsure", "a fact (city) still needs its own website"


def test_a_person_both_checks_call_a_person_goes_out_even_if_the_agent_says_unsure(db, row):
    from database.models import Startup
    s = row("Madeleine Gahrson")
    r = review(db, "legitimacy_check", s, evidence={"judge": {"entity_type": "person", "confidence": "high"}})
    out = _settle(db, r, script(("search_web", {"query": "a"}), ("search_web", {"query": "b"}),
                                decide={**D, "action": "unsure", "kind": "person", "confidence": "low"}))
    assert out["action"] == "person_no_company"
    assert db.query(Startup).filter(Startup.id == s.id).first() is None


def test_unsure_about_a_person_the_earlier_check_did_not_call_a_person_stays(db, row):
    s = row("Maybe Person")
    r = review(db, "legitimacy_check", s, evidence={"judge": {"entity_type": "startup"}})
    out = _settle(db, r, script(("search_web", {"query": "a"}), ("search_web", {"query": "b"}),
                                decide={**D, "action": "unsure", "kind": "person", "confidence": "low"}))
    assert out["action"] == "unsure"


def test_a_website_already_stored_on_another_record_becomes_a_duplicate_question(db, row):
    """16 Dec: 'autarkize GmbH' had no website; the agent found autarkize.com,
    which 'Autarkize' already had — the write broke the unique fingerprint.
    Now: nothing is written, and the two are asked as one company."""
    from database.models import DuplicateReview
    from processing.storage import refresh_identity_fingerprint
    other = row("Autarky", website="https://pytest-autarky.example")
    refresh_identity_fingerprint(other)
    db.commit()
    s = row("Autarky", city="Munich")
    PAGES["https://pytest-autarky.example/impressum"] = f"{s.name} GmbH, Hauptstr. 1, 86150 Augsburg"
    r = review(db, "field_update", s, proposed_changes={"city": {"old": "Munich", "new": "Berlin"}})
    out = _settle(db, r, script(("fetch_page", {"url": "https://pytest-autarky.example/impressum"}), decide={
        **D, "action": "set", "field": "city", "value": "Augsburg", "website_found": "https://pytest-autarky.example",
        "proof_url": "https://pytest-autarky.example/impressum", "proof_quote": "86150 Augsburg"}))
    assert out["result"] == "left" and "already stored" in out["why"]
    db.refresh(s), db.refresh(r)
    assert s.website in (None, "") and s.city == "Munich" and r.status == "pending"
    pair = db.query(DuplicateReview).filter(DuplicateReview.review_type == "possible_duplicate",
                                            DuplicateReview.incoming_id == s.id,
                                            DuplicateReview.master_id == other.id).all()
    assert len(pair) == 1 and pair[0].status == "pending"


def test_a_run_that_moves_a_record_out_still_reports_it(db, row, monkeypatch, tmp_path):
    """16 Dec: moving out deletes the record's reviews; the runner read the
    review's type afterwards and the 9 moves were reported as crashes."""
    from processing.inbox_agent import run as runmod
    monkeypatch.setattr(runmod, "REPORT_DIR", tmp_path)
    s = row("Run Hub Moved")
    r = review(db, "legitimacy_check", s)
    rid, name = str(r.id), s.name
    out = runmod.run(apply=True, ids=[rid], usd_cap=5,
                     chat=script(decide={**D, "action": "not_a_startup", "kind": "organisation"}))
    assert out.get("failed") is None and out["done"] == 1
    line = json.loads(open(out["report"]).read().splitlines()[0])
    assert line["type"] == "legitimacy_check" and line["name"] == name and line["action"] == "not_a_startup"


def test_a_record_its_own_description_calls_a_startup_is_never_moved_as_a_person(db, row):
    """16 Dec: 'Bugsense Diagnostics' (its own name was also in its founder
    list) went to Kept out as a person. Its description says it is a startup."""
    s = row("Bugsensio Diagnostics")
    s.description = f"{s.name}, a Munich-based Medtech startup, received 1.23 million euros."
    db.commit()
    r = review(db, "legitimacy_check", s, evidence={"judge": {"entity_type": "person"}})
    out = _settle(db, r, script(("search_web", {"query": "a"}), ("search_web", {"query": "b"}),
                                decide={**D, "action": "person_no_company", "kind": "person"}))
    assert out["action"] == "unsure" and "description" in out["why"]
    db.refresh(r)
    assert r.status == "pending"
