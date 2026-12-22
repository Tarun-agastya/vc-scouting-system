"""
Ask HubDrive U2-U5 (processing/query_guard.py, use_case_web.py,
use_case_board.py, contact_finder.py, outreach.py, site_watch.py).

  U2  a query naming the partner, a person, an email, a phone number or a web
      address is never sent; free search unless the paid button was clicked;
      every sent query is on record; web finds follow the request's rules
  U3  a stage change is on the timeline with who; the use case's tag follows
      the stage; Top 3 holds three; a new search keeps web finds and worked
      rows; the nightly search adds a new startup that would have made the list
  U4  role addresses on the startup's own domain only, never guessed; a
      removed address is never filled again; the partner isn't named unless
      ticked
  U5  a website is dead only after two failed checks; news must name the
      company

No test calls the model or the web: those calls are replaced. The rest runs on
the live database with PYTEST-named rows (tests/conftest.py removes them).
"""
import asyncio

import pytest

from processing import actor, use_case

MEMBER = "pytest-member@example.invalid"
AREA = {"title": "Low-carbon concrete", "summary": "Startups that make concrete with less CO2.",
        "keywords": ["concrete"], "exclude_keywords": [], "industries": [], "tech_clusters": []}


@pytest.fixture(autouse=True)
def _schema():
    from database.connection import init_db
    init_db()


def _use_case(db, **kw):
    from database.models import UseCase
    kw.setdefault("status", "done")
    uc = UseCase(title="PYTEST board", raw_text="Anfrage von ACME Bau GmbH, Max Mustermann",
                 breakdown=use_case.validate({"areas": [AREA], "criteria": {"region": "DACH"},
                                              "private_terms": ["ACME Bau GmbH", "Max Mustermann"]}),
                 created_by=MEMBER, partner="ACME Bau GmbH", **kw)
    db.add(uc)
    db.commit()
    return uc


def _cand(db, uc, **kw):
    from database.models import UseCaseCandidate
    kw = {"fit": "strong", "stage": "found", "origin": "search", **kw}
    c = UseCaseCandidate(use_case_id=uc.id, area=0, area_title=AREA["title"], **kw)
    db.add(c)
    db.commit()
    return c


# ── U2: the query guard ──────────────────────────────────────────────────────

def test_the_guard_blocks_private_names_people_and_contact_details():
    from processing.query_guard import check

    terms = ["ACME Bau GmbH", "Max Mustermann", "Bau"]
    founders = {"erika musterfrau"}
    ok = lambda q: check(q, terms, founders)[0]
    assert ok("Startup CO2-reduzierter Beton Schweiz")
    assert ok("Baustoffe Startups Industriebau"), "a private term blocks only as whole words"
    assert not ok("ACME Bau GmbH Startups Beton")
    assert not ok("startups like max mustermann")
    assert not ok("Erika Musterfrau carbon concrete"), "a founder's name in HubDrive is a person"
    assert not ok("concrete info@acme.de")
    assert not ok("concrete +49 89 1234567")
    assert not ok("site:acme.de concrete")
    assert not ok(" ".join(["word"] * 13))
    _, reasons = check("ACME Bau GmbH beton", terms, founders)
    assert reasons == ["names the partner or a person from the request"]


def _web_setup(db, monkeypatch, queries, pages):
    from processing import use_case_web

    uc = _use_case(db)
    use_case_web.set_queries(uc, 0, queries, status="planned")
    db.commit()
    sent = []

    def fake_search(q, paid):
        sent.append((q, paid))
        return [{"url": u, "title": "", "snippet": ""} for u in pages]
    monkeypatch.setattr(use_case_web, "_web_search", fake_search)
    return uc, sent


def test_web_search_sends_only_allowed_queries_and_keeps_the_rules(db, monkeypatch):
    from database.models import CandidateEvent, UseCaseCandidate
    from processing import use_case_web

    uc, sent = _web_setup(db, monkeypatch, ["green concrete startups Switzerland", "ACME Bau GmbH concrete"],
                          ["https://list.example/concrete"])
    # A query edited to look allowed is still checked again when sent.
    web = dict(uc.web)
    web["0"]["queries"].append({"q": "Max Mustermann concrete", "ok": True, "reasons": []})
    uc.web = web
    db.commit()
    found = [
        {"name": "PYTEST Betonwerk Neu", "description": "Makes concrete with recycled binders.",
         "website": "https://betonwerk-neu.ch", "_page": "https://list.example/concrete"},
        {"name": "PYTEST Béton Paris", "description": "Concrete.", "country": "France",
         "_page": "https://list.example/concrete"},
        {"name": "PYTEST Nowhere Concrete", "description": "Concrete.", "_page": "https://list.example/concrete"},
    ]
    monkeypatch.setattr(use_case_web, "_read_and_extract", lambda url, chars: found)
    monkeypatch.setattr(use_case, "judge_batch", lambda area, batch: [
        {"fit": "strong", "reason": "Fits.", "quote": "concrete with recycled binders", "grounded": True,
         "usp_line": "Recycled binders", "usp_line_de": "Recycelte Bindemittel"} for _ in batch])

    with actor.acting_as(MEMBER):
        out = asyncio.run(use_case_web.search(str(uc.id), 0, paid=False))
    assert sent == [("green concrete startups Switzerland", False)], "only the allowed query, and free"
    assert out["found"] == 1
    db.expire_all()
    rows = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()
    assert [(r.name, r.origin, r.startup_id, r.source_url) for r in rows] == [
        ("PYTEST Betonwerk Neu", "web", None, "https://list.example/concrete")]
    assert rows[0].web_data["country"] == "Switzerland", "a .ch website counts as Switzerland"
    logged = [e.detail for e in db.query(CandidateEvent).filter(CandidateEvent.use_case_id == uc.id,
                                                                CandidateEvent.kind == "web_query").all()]
    assert [(e["query"], e["service"]) for e in logged] == [
        ("green concrete startups Switzerland", use_case_web.FREE_LABEL)]
    left = db.get(type(uc), uc.id).web["0"]["left_out"]
    assert left == {"outside DACH": 1, "no country": 1}


def test_the_free_search_never_reaches_a_paid_service(monkeypatch):
    from ingestion import web_search
    from processing import use_case_web

    seen = []
    monkeypatch.setattr(web_search, "search", lambda q, max_results=5, providers=None: seen.append(providers) or [])
    use_case_web._web_search("concrete startups", paid=False)
    use_case_web._web_search("concrete startups", paid=True)
    assert seen == [web_search.FREE_PROVIDERS, None]


def test_a_new_database_search_keeps_web_finds_and_worked_rows(db, make, monkeypatch):
    from database.models import UseCaseCandidate

    rid, _ = make("Kept Probe", country="Germany", description="Concrete with carbon fibre.")
    gone, _ = make("Gone Probe", country="Germany", description="Concrete.")
    uc = _use_case(db, status="understood")
    _cand(db, uc, name="PYTEST web find", origin="web", fit="partial")
    _cand(db, uc, name="PYTEST Kept Probe", startup_id=rid, stage="contacted", note="called")
    _cand(db, uc, name="PYTEST Gone Probe", startup_id=gone)
    probe = {"id": str(rid), "name": "PYTEST Kept Probe", "description": "Concrete with carbon fibre.",
             "relevance_score": 0.8, "matched_signals": []}
    monkeypatch.setattr(use_case, "search_db", lambda db, bd: {"areas": [[probe]], "pool": 1, "left_out": {}})
    monkeypatch.setattr(use_case, "judge_batch", lambda area, batch: [
        {"fit": "partial", "reason": "Part.", "quote": "", "grounded": False, "usp_line": "", "usp_line_de": ""}])
    asyncio.run(use_case.analyse(str(uc.id)))
    db.expire_all()
    rows = {r.name: r for r in db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id).all()}
    assert set(rows) == {"PYTEST web find", "PYTEST Kept Probe"}, "the untouched one no longer found is dropped"
    assert (rows["PYTEST Kept Probe"].stage, rows["PYTEST Kept Probe"].note, rows["PYTEST Kept Probe"].fit) == (
        "contacted", "called", "partial")


# ── U3: the board ────────────────────────────────────────────────────────────

def test_stage_changes_are_on_the_timeline_and_move_the_tag(db, make):
    from database.models import CandidateEvent, Startup
    from processing import use_case_board as board

    rid, _ = make("Tagged Probe", country="Germany", tags=["Top-Match"])
    uc = _use_case(db)
    c = _cand(db, uc, name="PYTEST Tagged Probe", startup_id=rid)
    tag = board.tag_for(uc)
    with actor.acting_as(MEMBER):
        board.update(db, uc, c, {"stage": "shortlisted"})
        db.commit()
    db.expire_all()
    assert tag in db.get(Startup, rid).tags and "Top-Match" in db.get(Startup, rid).tags
    ev = db.query(CandidateEvent).filter(CandidateEvent.candidate_id == c.id).one()
    assert (ev.kind, ev.detail["from"], ev.detail["to"], ev.by) == ("stage", "found", "shortlisted", MEMBER)

    old_title = uc.title
    uc.title = "PYTEST board renamed"
    board.rename_tags(db, uc, old_title)
    db.commit()
    db.expire_all()
    assert board.tag_for(uc) in db.get(Startup, rid).tags and tag not in db.get(Startup, rid).tags

    c = db.get(type(c), c.id)
    board.update(db, uc, c, {"stage": "found"})
    db.commit()
    db.expire_all()
    assert db.get(Startup, rid).tags == ["Top-Match"], "back to found takes the tag off"
    with pytest.raises(ValueError):
        board.update(db, uc, db.get(type(c), c.id), {"stage": "maybe"})


def test_top3_holds_three_and_a_next_step_needs_a_date(db):
    from processing import use_case_board as board

    uc = _use_case(db)
    cands = [_cand(db, uc, name=f"PYTEST pin {i}") for i in range(4)]
    for c in cands[:3]:
        board.update(db, uc, c, {"pinned": True})
        db.commit()
    with pytest.raises(ValueError, match="Top 3 is full"):
        board.update(db, uc, cands[3], {"pinned": True})
    with pytest.raises(ValueError):
        board.update(db, uc, cands[3], {"next_step": "call", "next_step_at": "next week"})
    board.update(db, uc, cands[3], {"next_step": "call", "next_step_at": "2026-12-08"})
    db.commit()
    assert cands[3].next_step_at.date().isoformat() == "2026-12-08"


def test_the_nightly_search_adds_a_new_startup_that_would_have_made_the_list(db, make):
    from database.models import Startup, UseCaseCandidate
    from processing import use_case_board as board

    old, _ = make("Old Concrete", country="Germany", description="Something else entirely.")
    new, _ = make("New Concrete Maker", country="Germany", city="Ulm",
                  description="Startup that makes concrete with less CO2 using recycled binders.")
    abroad, _ = make("Paris Concrete", description="Startup that makes concrete with less CO2.")
    db.get(Startup, abroad).country = "France"       # an older record: ingestion itself is DACH only
    db.commit()
    uc = _use_case(db)
    _cand(db, uc, name="PYTEST Old Concrete", startup_id=old, score=0.0001)
    out = board.standing_search(db, use_case_ids=[uc.id])
    db.expire_all()
    added = db.query(UseCaseCandidate).filter(UseCaseCandidate.use_case_id == uc.id,
                                              UseCaseCandidate.origin == "nightly").all()
    names = {a.name for a in added}
    assert "PYTEST New Concrete Maker" in names and "PYTEST Paris Concrete" not in names
    assert all(a.fit == "unjudged" and a.stage == "found" for a in added)
    assert out["added"] == len(added)
    assert board.standing_search(db, use_case_ids=[uc.id])["added"] == 0, "never added twice"


# ── U4: contacts and drafts ──────────────────────────────────────────────────

def test_only_role_addresses_on_the_startups_own_domain():
    from processing.contact_finder import _emails, pick

    site = "https://www.litherm.com"
    assert pick(["max.mustermann@litherm.com", "info@litherm.de"], site, "Litherm") == "info@litherm.de"
    assert pick(["kontakt@litherm.com", "info@litherm.com"], site) == "kontakt@litherm.com", "kontakt before info"
    assert pick(["info@agency.de", "jobs@litherm.com", "datenschutz@litherm.com"], site) is None
    assert pick(["hello@oxara.ch"], "https://oxara.ch") == "hello@oxara.ch"
    key = 0x2e
    hidden = f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in "hello@kahn.example")
    html = (f'<a href="/cdn-cgi/l/email-protection" data-cfemail="{hidden}">[email&#160;protected]</a>'
            "<p>office [at] example [dot] de</p>")
    from processing.page_fetch import decode_cf_emails
    found = _emails(decode_cf_emails(html), "")
    assert "hello@kahn.example" in found, "Cloudflare-hidden address decoded"
    assert "office@example.de" in found, "written-out address read"


def test_the_finder_reads_the_imprint_and_never_guesses(monkeypatch):
    from processing import contact_finder, page_fetch

    pages = {
        "https://kahn.example/": {"ok": True, "final_url": "https://kahn.example/", "text": "Welcome",
                                  "html": '<a href="/impressum">Impressum</a>'},
        "https://kahn.example/impressum": {"ok": True, "final_url": "https://kahn.example/impressum",
                                           "text": "Kontakt: info@kahn.example, Geschäftsführer max@kahn.example",
                                           "html": ""},
    }
    blank = {"ok": True, "final_url": "", "text": "", "html": ""}
    monkeypatch.setattr(page_fetch, "fetch", lambda url, **k: pages.get(url, {**blank, "final_url": url}))
    r = contact_finder.find("kahn.example/", "Kahn")
    assert (r["status"], r["email"], r["source_url"]) == ("found", "info@kahn.example", "https://kahn.example/impressum")

    monkeypatch.setattr(page_fetch, "fetch", lambda url, **k: {**blank, "final_url": url})
    r = contact_finder.find("https://ferrum.example", "Ferrum")
    assert (r["status"], r["email"]) == ("none", None) and len(r["pages"]) > 1
    monkeypatch.setattr(page_fetch, "fetch", lambda url, **k: {**blank, "ok": False, "final_url": url})
    assert contact_finder.find("https://down.example")["status"] == "unreachable"


def test_a_removed_or_typed_address_is_never_overwritten():
    from types import SimpleNamespace
    from processing.contact_finder import apply

    found = {"status": "found", "email": "info@x.example", "source_url": "https://x.example/impressum"}
    for status in ("removed", "manual"):
        s = SimpleNamespace(contact_status=status, contact_email=None, contact_source_url=None, contact_checked_at=None)
        assert apply(s, found) is False and s.contact_email is None
    s = SimpleNamespace(contact_status="found", contact_email="info@x.example", contact_source_url="u", contact_checked_at=None)
    apply(s, {"status": "none", "email": None, "source_url": None})
    assert s.contact_email == "info@x.example", "a later miss doesn't erase a published address"


def test_the_draft_does_not_name_the_partner_unless_asked(db):
    from types import SimpleNamespace
    from processing import outreach

    uc = _use_case(db, partner_sector="logistics")
    c = SimpleNamespace(name="PYTEST Concrete", usp_line="Carbon instead of steel", usp_line_de="Carbon statt Stahl")
    s = SimpleNamespace(contact_email="info@concrete.example", contact_source_url="https://concrete.example/impressum",
                        contact_status="found")
    de = outreach.draft(uc, c, s, lang="de")
    assert "ACME" not in de["subject"] + de["body"] and "Bereich logistics" in de["body"]
    assert "Carbon statt Stahl" in de["body"] and de["to"] == "info@concrete.example"
    assert de["mailto"].startswith("mailto:info%40concrete.example?subject=")
    named = outreach.draft(uc, c, s, lang="en", name_partner=True)
    assert "Our partner ACME Bau GmbH" in named["body"] and "Carbon instead of steel" in named["body"]
    assert outreach.fill("{partner.__class__} {startup}", {"startup": "X"}) == "{partner.__class__} X"


# ── U5: website and news ─────────────────────────────────────────────────────

def test_a_website_is_dead_only_after_two_failed_weeks():
    from types import SimpleNamespace
    from processing.site_watch import apply_site

    s = SimpleNamespace(website_status="ok", website_fail_streak=0, website_checked_at=None)
    assert apply_site(s, "fail") is None and s.website_status == "ok"
    assert apply_site(s, "fail") == "newly_dead" and s.website_status == "dead"
    assert apply_site(s, "fail") is None, "already dead is not news"
    apply_site(s, "ok")
    assert (s.website_status, s.website_fail_streak) == ("ok", 0)


def test_news_must_name_the_company():
    from processing.site_watch import names_company, news_kind

    assert names_company("Oxara", "Oxara raises CHF 3m seed round")
    assert not names_company("Oxara", "Oxarament launches")
    assert not names_company("AI", "AI startups raise money"), "too short to tell"
    assert news_kind("Oxara meldet Insolvenz an") == "insolvency"
    assert news_kind("Oxara raises seed") == "funding"
    assert news_kind("Oxara at Swissbau") == "news"


# ── Through the API ──────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    from processing import jobs

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or "pytest-job")
    monkeypatch.setattr(jobs, "get", lambda job_id: None)
    c = TestClient(app, base_url="http://127.0.0.1:8000")
    c.queued = queued
    return c


def test_the_board_through_the_api(client, db, make):
    from processing import use_case_web

    rid, _ = make("Api Probe", country="Germany", website="https://api-probe.example")
    uc = _use_case(db)
    c = _cand(db, uc, name="PYTEST Api Probe", startup_id=rid)
    base = f"/usecases/{uc.id}"

    r = client.put(f"{base}/web/0/queries", json={"queries": ["ACME Bau GmbH beton", "green concrete startups"]})
    assert r.status_code == 200
    qs = r.json()["web"]["0"]["queries"]
    assert [q["ok"] for q in qs] == [False, True]
    r = client.post(f"{base}/web/0/search", json={"paid": False})
    assert r.status_code == 200 and client.queued[-1][0] == "use_case_web" and client.queued[-1][1]["paid"] is False
    use_case_web.set_queries(db.get(type(uc), uc.id), 0, ["ACME Bau GmbH beton"])
    db.commit()
    assert client.post(f"{base}/web/0/search", json={}).status_code == 409, "nothing may be sent"

    r = client.patch(f"{base}/candidates/{c.id}", json={"stage": "shortlisted", "next_step_at": "2026-12-08"})
    assert r.status_code == 200
    row = r.json()["results"][0]["candidates"][0]
    assert (row["stage"], row["next_step_at"]) == ("shortlisted", "2026-12-08")
    assert client.patch(f"{base}/candidates/{c.id}", json={"stage": "nope"}).status_code == 422

    r = client.post(f"{base}/contacts", json={})
    assert r.status_code == 200 and client.queued[-1] == ("contact_find", {"startup_ids": [str(rid)], "by": "owner"})
    assert "PYTEST Api Probe" in client.get(f"{base}/export.csv").text
    d = client.get(f"{base}/candidates/{c.id}/draft", params={"lang": "en"}).json()
    assert "ACME" not in d["body"]

    sid = f"/usecases/startups/{rid}"
    assert client.get(sid).json()["use_cases"][0]["stage"] == "shortlisted"
    assert client.put(f"{sid}/contact", json={"email": "not an email"}).status_code == 422
    assert client.put(f"{sid}/contact", json={"email": "info@api-probe.example"}).json()["contact"]["status"] == "manual"
    assert client.delete(f"{sid}/contact").status_code == 422, "removing needs a reason"
    got = client.delete(f"{sid}/contact", headers={"X-Delete-Reason": "Startup%20asked"}).json()
    assert got["contact"] == {"email": None, "source_url": None, "status": "removed", "checked_at": got["contact"]["checked_at"]}

    assert client.patch(base, json={"status": "closed"}).json()["closed"] is True
    assert client.patch(base, json={"status": "open"}).json()["status"] == "done"
    kinds = [e["kind"] for e in client.get(f"{base}/events").json()["events"]]
    assert {"stage", "next_step", "contacts_requested", "closed", "open"} <= set(kinds)
