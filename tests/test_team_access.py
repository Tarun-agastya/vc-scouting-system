"""
Hosting groundwork (24 Nov 2026): what has to hold before colleagues can
open HubDrive through the door (deploy/door/).

  - no search words in the logs (processing/log_privacy.py)
  - who is asking: only a signed-in person, at the Mac too (api/identity.py)
  - deleting: anyone, to the trash, with a reason — every delete route, checked by scanning the app
  - no changes from other websites, no other host names
  - every change recorded with a name (AuditEvent)
"""
import gzip
import logging

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api import identity
from processing import log_privacy

MEMBER = "pytest-member@example.invalid"
OWNER = "pytest-owner@example.invalid"


def _request(headers=None, method="GET"):
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": method, "path": "/", "headers": raw})


def _door(email=MEMBER, **extra):
    h = {"X-HubDrive-Door": "1", **extra}
    if email is not None:
        h["X-Auth-Request-Email"] = email
    return h


# ── Logs ─────────────────────────────────────────────────────────────────────

def test_redact_hides_query_values_keeps_numbers_and_names():
    assert log_privacy.redact("/scout/list?q=dachser&limit=50") == "/scout/list?q=…&limit=50"
    line = ('HTTP Request: GET http://localhost:8888/search?q=Max%20Mustermann%20Sparkasse&format=json '
            '"HTTP/1.1 200 OK"')
    out = log_privacy.redact(line)
    assert "Mustermann" not in out and "Sparkasse" not in out
    assert "?q=…&format=…" in out and '"HTTP/1.1 200 OK"' in out
    assert log_privacy.redact("no query string here") == "no query string here"
    assert log_privacy.redact("/reviews?status=") == "/reviews?status="


def test_filter_redacts_uvicorn_access_args_and_plain_messages():
    f = log_privacy.RedactQueries()
    access = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                               '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:5000", "GET",
                                                           "/scout/list?q=dachser", "1.1", 200), None)
    f.filter(access)
    assert access.args[2] == "/scout/list?q=…" and access.getMessage().endswith("200")
    plain = logging.LogRecord("httpx", logging.INFO, __file__, 1, "HTTP Request: GET %s",
                              ("https://api.example/search?query=Anna%20Schmidt",), None)
    f.filter(plain)
    assert plain.getMessage() == "HTTP Request: GET https://api.example/search?query=…"


def test_redact_file_rewrites_in_place(tmp_path):
    log = tmp_path / "api.log"
    log.write_text('GET /scout/list?q=dachser HTTP/1.1" 200\nGET /health HTTP/1.1" 200\n')
    assert log_privacy.redact_file(log) == 1
    assert "dachser" not in log.read_text() and "/health" in log.read_text()


def test_rotate_archives_big_logs_and_keeps_a_few(tmp_path):
    big, small = tmp_path / "api.log", tmp_path / "worker.log"
    big.write_bytes(b"x" * (1024 * 1024 + 1))
    small.write_text("short\n")
    archive = tmp_path / "archive"
    archive.mkdir()
    for day in range(1, 9):
        (archive / f"api-2026-01-0{day}-0000.log.gz").write_bytes(b"")
    done = log_privacy.rotate(tmp_path, max_mb=1, keep=6)
    assert list(done) == ["api.log"]
    assert big.stat().st_size == 0 and small.read_text() == "short\n"
    kept = sorted(p.name for p in archive.glob("api-*.log.gz"))
    assert len(kept) == 6 and done["api.log"] in kept
    with gzip.open(archive / done["api.log"]) as g:
        assert len(g.read()) == 1024 * 1024 + 1


# ── Who is asking: everyone signs in (Dec 2026) ──────────────────────────────

pytestmark = pytest.mark.real_sign_in
SECRET = "pytest-door-secret-0123456789-abcdefghij"


@pytest.fixture(autouse=True)
def _fresh_cache():
    from database.connection import init_db
    init_db()                       # the People tables, as the API makes them at start
    identity.forget()
    yield
    identity.forget()


def test_coming_from_the_mac_is_nobody():
    assert identity.resolve(_request()) is None
    assert identity.resolve(_request({"Host": "127.0.0.1:8000"})) is None
    assert identity.resolve(_request({"Host": "localhost:8000"})) is None


def test_the_door_must_carry_its_secret_and_a_listed_email(monkeypatch, person):
    person(OWNER, "admin")
    monkeypatch.setattr(identity.settings, "door_secret", None)
    assert identity.resolve(_request(_door(OWNER))) is None, "no secret set: the door is off"
    monkeypatch.setattr(identity.settings, "door_secret", SECRET)
    assert identity.resolve(_request(_door(OWNER))) is None, "a marker without the secret is forged"
    with_secret = lambda email: _request(_door(email, **{"X-HubDrive-Door": SECRET}))
    assert identity.resolve(with_secret(OWNER)) == identity.User(OWNER, "admin", "door")
    assert identity.resolve(with_secret(MEMBER)) is None, "not on the People list"
    assert identity.resolve(with_secret(None)) is None, "no email"


def test_require_admin_refuses_members():
    req = _request()
    req.state.user = identity.User(MEMBER, "member", "password")
    with pytest.raises(HTTPException) as e:
        identity.require_admin(req)
    assert e.value.status_code == 403
    req.state.user = identity.User(OWNER, "admin", "password")
    assert identity.require_admin(req).name == OWNER
    with pytest.raises(HTTPException) as e:
        identity.require_admin(_request())
    assert e.value.status_code == 401


def test_require_reason():
    with pytest.raises(HTTPException) as e:
        identity.require_reason(_request(_door()))
    assert e.value.status_code == 422
    with pytest.raises(HTTPException):
        identity.require_reason(_request({"X-Delete-Reason": "x"}))
    assert identity.require_reason(_request({"X-Delete-Reason": "Doppelter%20Eintrag%20%E2%80%93%20M%C3%BCller"})) \
        == "Doppelter Eintrag – Müller"


def test_origin_check():
    ok = identity.origin_ok
    assert ok(_request())                                                    # a script: no Origin
    assert ok(_request({"Origin": "http://127.0.0.1:8000"}))
    assert ok(_request({"Origin": "http://localhost:8000", "Host": "localhost:8000"}))
    assert not ok(_request({"Origin": "https://evil.example", "Host": "127.0.0.1:8000"}))
    assert not ok(_request({"Origin": "null", "Host": "127.0.0.1:8000"}))


# ── Deleting: anyone, into the trash, with a reason (24 Nov 2026) ────────────

def test_every_delete_route_requires_a_reason():
    """A new delete endpoint without dependencies=[Depends(require_reason)]
    fails here; removing things for good (the trash's own deletes) and the
    People list are admins'. Endpoints that delete only for one `action` value, or only when
    a body lists copies to delete, check inside; they are listed with the
    test that proves it."""
    from fastapi.routing import APIRoute
    from api.main import app

    checked_inside = {"/reviews/entries/bulk", "/reviews/rejected-candidates/bulk",
                      "/reviews/duplicate-groups/{group_id}/merge"}
    admin_only = {"/trash/{trash_id}", "/trash/empty"}        # removing for good: no reason asked
    missing = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        deps = {d.call for d in route.dependant.dependencies}
        if route.path in admin_only or route.path.startswith("/auth/people"):
            if identity.require_admin not in deps:
                missing.append(f"{route.path} must be admin-only")
            if route.path in admin_only:
                continue
        deletes = "DELETE" in route.methods or "delete" in route.path.lower()
        if deletes and route.path not in checked_inside and identity.require_reason not in deps:
            missing.append(f"{sorted(route.methods)} {route.path}")
    assert not missing, f"delete routes without a reason or the admin check: {missing}"


def test_bulk_actions_need_a_reason_to_delete(db):
    import asyncio
    from api.routes import reviews

    with pytest.raises(HTTPException) as e:
        reviews.rejected_candidates_bulk(reviews.RejectedBulkRequest(ids=[], action="delete"),
                                         db=db, http=_request(_door()))
    assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        asyncio.run(reviews.bulk_inbox_entries(reviews.InboxBulk(entries=[], action="delete"),
                                               db=db, http=_request(_door())))
    assert e.value.status_code == 422
    out = reviews.rejected_candidates_bulk(reviews.RejectedBulkRequest(ids=[], action="delete"), db=db,
                                           http=_request(_door(**{"X-Delete-Reason": "not%20a%20startup"})))
    assert out is not None


# ── Through the real app ─────────────────────────────────────────────────────

@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from api.main import app
    from database.connection import engine
    from database.models import AuditEvent
    AuditEvent.__table__.create(bind=engine, checkfirst=True)   # what init_db does at start
    return TestClient(app, base_url="http://127.0.0.1:8000")


def test_whoami(client, person):
    assert client.get("/whoami").status_code == 401, "at the Mac, too, nobody without signing in"
    _, token, _ = person(MEMBER)
    client.cookies.set(identity.COOKIE, token)
    assert client.get("/whoami").json() == {"name": MEMBER, "role": "member", "via": "password",
                                            "can_delete": False}
    client.cookies.clear()
    assert client.get("/whoami", headers=_door()).status_code == 401, "a forged door is nobody"


def test_other_hosts_and_other_websites_are_refused(client):
    assert client.get("/whoami", headers={"Host": "evil.example"}).status_code == 400
    r = client.post("/theses", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_a_delete_without_a_reason_is_refused_and_recorded(client, db, person):
    from database.models import AuditEvent
    _, token, _ = person(MEMBER)
    client.cookies.set(identity.COOKIE, token)
    r = client.delete("/theses/pytest-theme")
    assert r.status_code == 422 and "reason" in r.json()["detail"]
    row = (db.query(AuditEvent).filter(AuditEvent.user_name == MEMBER, AuditEvent.method == "DELETE")
           .order_by(AuditEvent.at.desc()).first())
    assert row and (row.method, row.path, row.status, row.via) == ("DELETE", "/theses/pytest-theme", 422, "password")
