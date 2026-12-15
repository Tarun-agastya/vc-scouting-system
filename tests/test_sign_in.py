"""
Everyone signs in (Dec 2026 — processing/accounts.py, api/routes/auth.py):

  - passwords are salted PBKDF2; phone codes are standard TOTP, each used once
  - an invite link sets up a password and a phone once, then stops working
  - wrong tries lock the account for a while; an unknown email looks the same
  - reset and remove end every session at once
  - HubDrive always keeps one admin
  - only the sign-in pages, the dashboard's code and /health are open
  - phone codes are a setting (signin_phone_code, off since 1 Dec 2026): the
    tests above run with them ON so they stay ready; the "without a phone
    code" tests at the end cover what is live
"""
import base64
import time

import pytest

from api import identity
from processing import accounts

pytestmark = pytest.mark.real_sign_in

MEMBER = "pytest-member@example.invalid"
ADMIN = "pytest-admin@example.invalid"


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    from database.connection import init_db
    monkeypatch.setattr(accounts.settings, "signin_phone_code", True)
    init_db()                       # the People tables, as the API makes them at start
    identity.forget()
    yield
    identity.forget()


def _next_code(p):
    return accounts.code_at(p.totp_secret, p.totp_last_step + 1)


# ── Passwords and phone codes ────────────────────────────────────────────────

def test_password_hash_is_salted_and_checks():
    a, b = accounts.hash_password("pytest horse staple"), accounts.hash_password("pytest horse staple")
    assert a != b and a.startswith("pbkdf2_sha256$600000$")
    assert accounts.verify_password("pytest horse staple", a)
    assert not accounts.verify_password("pytest horse stapl", a)
    assert not accounts.verify_password("anything", None) and not accounts.verify_password("x", "garbage")


def test_phone_codes_match_the_standard():
    """RFC 6238 test vector (SHA-1): at 59 seconds the 8-digit code is
    94287082, so the 6-digit one is 287082."""
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert accounts.code_at(secret, 59 // 30) == "287082"


def test_a_code_works_once_and_only_near_now():
    p = accounts.Person(email=MEMBER, totp_secret=accounts.new_totp_secret(), totp_last_step=None)
    now = 1_800_000_000
    step = now // 30
    assert accounts.matching_step(p, accounts.code_at(p.totp_secret, step), now) == step
    assert accounts.matching_step(p, accounts.code_at(p.totp_secret, step - 1), now) == step - 1
    assert accounts.matching_step(p, accounts.code_at(p.totp_secret, step - 3), now) is None
    p.totp_last_step = step
    assert accounts.matching_step(p, accounts.code_at(p.totp_secret, step), now) is None, "used already"
    assert accounts.matching_step(p, "12 34", now) is None and accounts.matching_step(p, "", now) is None


# ── Invites ──────────────────────────────────────────────────────────────────

def test_an_invite_sets_up_once(db):
    p, token = accounts.add_person(db, f"  {MEMBER.upper()} ", "Pytest Person", "member", by="pytest")
    assert p.email == MEMBER and p.password_hash is None and accounts.status_of(p) == "invited"
    assert p.invite_hash != token and len(p.invite_hash) == 64, "only the link's hash is stored"
    view = accounts.invite_view(db, token)
    assert view["email"] == MEMBER and "<svg" in view["qr_svg"]
    with pytest.raises(accounts.AccountError, match="at least"):
        accounts.accept_invite(db, token, "short", "000000")
    with pytest.raises(accounts.AccountError, match="code didn't match"):
        accounts.accept_invite(db, token, "pytest long enough password", "000000" if
                               accounts.code_at(p.totp_secret, int(time.time() // 30)) != "000000" else "111111")
    code = accounts.code_at(p.totp_secret, int(time.time() // 30))
    p, session = accounts.accept_invite(db, token, "pytest long enough password", code)
    assert accounts.status_of(p) == "active" and accounts.person_for_session(db, session).email == MEMBER
    with pytest.raises(accounts.AccountError, match="expired or was already used"):
        accounts.invite_view(db, token)
    with pytest.raises(accounts.AccountError, match="already on the list"):
        accounts.add_person(db, MEMBER)


def test_bad_emails_and_roles_are_refused(db):
    with pytest.raises(accounts.AccountError):
        accounts.add_person(db, "not-an-email")
    with pytest.raises(accounts.AccountError):
        accounts.add_person(db, MEMBER, role="owner")


# ── Signing in ───────────────────────────────────────────────────────────────

def test_sign_in_needs_password_and_code(db, person):
    p, _, password = person(MEMBER)
    with pytest.raises(accounts.AccountError, match="wrong"):
        accounts.sign_in(db, MEMBER, "wrong password here", _next_code(p))
    with pytest.raises(accounts.AccountError, match="wrong"):
        accounts.sign_in(db, MEMBER, password, "000000" if _next_code(p) != "000000" else "111111")
    with pytest.raises(accounts.AccountError, match="wrong"):
        accounts.sign_in(db, "pytest-nobody@example.invalid", password, _next_code(p))
    p2, token = accounts.sign_in(db, MEMBER.upper(), password, _next_code(p))
    assert p2.email == MEMBER and p2.failed_signins == 0
    assert accounts.person_for_session(db, token).email == MEMBER


def test_too_many_wrong_tries_lock_the_account(db, person, monkeypatch):
    monkeypatch.setattr(accounts.settings, "signin_max_failures", 3)
    p, _, password = person(MEMBER)
    for _ in range(2):
        with pytest.raises(accounts.AccountError, match="wrong"):
            accounts.sign_in(db, MEMBER, "pytest not the password", _next_code(p))
    with pytest.raises(accounts.AccountError, match="Too many"):
        accounts.sign_in(db, MEMBER, "pytest not the password", _next_code(p))
    with pytest.raises(accounts.AccountError, match="Too many"):     # even with the right password
        accounts.sign_in(db, MEMBER, password, _next_code(p))
    db.refresh(p)
    assert accounts.status_of(p) == "locked"
    accounts.reset_person(db, p)
    assert accounts.status_of(p) == "invited" and p.locked_until is None


def test_reset_and_remove_end_every_session(db, person):
    p, token, _ = person(MEMBER)
    new_link = accounts.reset_person(db, p)
    assert new_link and accounts.person_for_session(db, token) is None
    code = accounts.code_at(p.totp_secret, int(time.time() // 30))
    p, token = accounts.accept_invite(db, new_link, "pytest a new long password", code)
    assert accounts.person_for_session(db, token) is not None
    accounts.remove_person(db, p)
    assert accounts.person_for_session(db, token) is None


def test_there_is_always_an_admin(db, person):
    admin, _, _ = person(ADMIN, "admin")
    others = db.query(accounts.Person).filter(accounts.Person.role == "admin",
                                              accounts.Person.email != ADMIN).count()
    if others:
        pytest.skip("real admins exist on this database; the last-admin rule can't be shown here")
    with pytest.raises(accounts.AccountError, match="at least one admin"):
        accounts.set_role(db, admin, "member")
    with pytest.raises(accounts.AccountError, match="at least one admin"):
        accounts.remove_person(db, admin)
    second, _, _ = person(MEMBER, "member")
    accounts.set_role(db, second, "admin")
    accounts.set_role(db, admin, "member")
    assert admin.role == "member"


# ── Through the app ──────────────────────────────────────────────────────────

@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from api.main import app
    return TestClient(app, base_url="http://127.0.0.1:8000")


def test_only_the_way_in_is_open():
    from api import main
    # /robots.txt (8 Dec 2026): tells search engines to stay out; says nothing else.
    assert main.PUBLIC_PATHS == {"/", "/health", "/robots.txt", "/auth/status", "/auth/signin",
                                 "/auth/invite/look", "/auth/invite/accept"}, \
        "a new open address must be a deliberate choice"


def test_without_a_sign_in_only_the_way_in_answers(client):
    for path in ("/whoami", "/scout/list", "/usecases", "/auth/people", "/trash", "/docs"):
        assert client.get(path).status_code == 401, path
    assert client.get("/health").status_code == 200
    assert client.get("/auth/status").status_code == 200
    assert client.get("/dashboard/signin.html").status_code == 200
    assert client.get("/dashboard/js/app.js").status_code == 200


def test_sign_in_sets_a_private_cookie_and_sign_out_ends_it(client, person):
    p, _, password = person(MEMBER)
    r = client.post("/auth/signin", json={"email": MEMBER, "password": "pytest wrong one", "code": _next_code(p)})
    assert r.status_code == 401 and "wrong" in r.json()["detail"]
    r = client.post("/auth/signin", json={"email": MEMBER, "password": password, "code": _next_code(p)})
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and f"max-age={7 * 86400}" in cookie
    assert client.get("/whoami").json()["name"] == MEMBER
    assert client.get("/auth/people").status_code == 403, "members don't manage people"
    client.post("/auth/signout")
    identity.forget()
    assert client.get("/whoami").status_code == 401


def test_an_admin_adds_resets_and_removes_people(client, person, db):
    _, token, _ = person(ADMIN, "admin")
    client.cookies.set(identity.COOKIE, token)
    r = client.post("/auth/people", json={"email": MEMBER, "name": "Pytest", "role": "member"})
    assert r.status_code == 200, r.text
    link = r.json()["link"]
    assert link.startswith("http://127.0.0.1:8000/dashboard/setup.html#"), "the token rides after #"
    pid = r.json()["person"]["id"]
    assert any(x["email"] == MEMBER for x in client.get("/auth/people").json()["people"])
    looked = client.post("/auth/invite/look", json={"token": link.split("#", 1)[1]})
    assert looked.status_code == 200 and looked.json()["email"] == MEMBER
    r = client.post(f"/auth/people/{pid}/reset")
    assert r.status_code == 200 and r.json()["link"] != link
    assert client.post("/auth/invite/look", json={"token": link.split("#", 1)[1]}).status_code == 410
    assert client.delete(f"/auth/people/{pid}").status_code == 422, "removing needs a reason"
    r = client.delete(f"/auth/people/{pid}", headers={"X-Delete-Reason": "left%20the%20team"})
    assert r.status_code == 200
    assert db.query(accounts.Person).filter(accounts.Person.email == MEMBER).first() is None


def test_a_script_sign_in_lasts_an_hour(db, person):
    from datetime import datetime, timedelta
    from database.models import SignInSession
    p, _, _ = person(MEMBER)
    token = accounts.script_session(db, p)
    assert accounts.person_for_session(db, token).email == MEMBER
    row = db.get(SignInSession, accounts.token_hash(token))
    assert row.expires_at <= datetime.utcnow() + timedelta(hours=1, minutes=1)
    invited, _ = accounts.add_person(db, "pytest-new@example.invalid")
    with pytest.raises(accounts.AccountError, match="hasn't finished"):
        accounts.script_session(db, invited)


# ── Without a phone code (what is live since 1 Dec 2026) ─────────────────────

@pytest.fixture
def no_phone(monkeypatch):
    monkeypatch.setattr(accounts.settings, "signin_phone_code", False)


def test_without_a_phone_code_setup_is_a_password_only(db, no_phone):
    p, token = accounts.add_person(db, MEMBER, "Pytest", "member", by="pytest")
    view = accounts.invite_view(db, token)
    assert view["phone_code"] is False and "qr_svg" not in view and "secret" not in view
    p, session = accounts.accept_invite(db, token, "pytest long enough password")
    assert accounts.status_of(p) == "active" and accounts.person_for_session(db, session).email == MEMBER


def test_without_a_phone_code_the_password_alone_signs_in(db, person, no_phone):
    p, _, password = person(MEMBER)
    with pytest.raises(accounts.AccountError, match="Email or password is wrong"):
        accounts.sign_in(db, MEMBER, "pytest not the password")
    p2, token = accounts.sign_in(db, MEMBER, password)
    assert accounts.person_for_session(db, token).email == MEMBER


def test_without_a_phone_code_wrong_tries_still_lock(db, person, no_phone, monkeypatch):
    monkeypatch.setattr(accounts.settings, "signin_max_failures", 2)
    _, _, password = person(MEMBER)
    for _ in range(2):
        with pytest.raises(accounts.AccountError):
            accounts.sign_in(db, MEMBER, "pytest not the password")
    with pytest.raises(accounts.AccountError, match="Too many"):
        accounts.sign_in(db, MEMBER, password)


def test_without_a_phone_code_the_page_asks_for_none(client, person, no_phone):
    assert client.get("/auth/status").json()["phone_code"] is False
    _, _, password = person(MEMBER)
    r = client.post("/auth/signin", json={"email": MEMBER, "password": password})
    assert r.status_code == 200, r.text


def test_three_wrong_passwords_lock_until_an_admin_unlocks(db, person, no_phone, monkeypatch):
    """GT Hub, 8 Dec 2026, for hosting: 3 wrong tries, then locked until an
    admin unlocks — no lock that lifts by itself. Unlock keeps the password."""
    from datetime import timedelta
    from config import Settings
    assert Settings.model_fields["signin_max_failures"].default == 3
    assert Settings.model_fields["signin_lock_minutes"].default == 0
    monkeypatch.setattr(accounts.settings, "signin_max_failures", 3)
    monkeypatch.setattr(accounts.settings, "signin_lock_minutes", 0)
    p, _, password = person(MEMBER)
    for _ in range(2):
        with pytest.raises(accounts.AccountError, match="wrong"):
            accounts.sign_in(db, MEMBER, "pytest not the password")
    with pytest.raises(accounts.AccountError, match="Ask a HubDrive admin to unlock"):
        accounts.sign_in(db, MEMBER, "pytest not the password")
    # a week later it is still locked, also with the right password
    monkeypatch.setattr(accounts, "_now", lambda: accounts.datetime.utcnow() + timedelta(days=7))
    with pytest.raises(accounts.AccountError, match="locked"):
        accounts.sign_in(db, MEMBER, password)
    db.refresh(p)
    assert accounts.status_of(p) == "locked"
    accounts.unlock_person(db, p)
    p2, token = accounts.sign_in(db, MEMBER, password)          # same password works again
    assert accounts.person_for_session(db, token).email == MEMBER


def test_only_an_admin_may_unlock(client, person, no_phone, monkeypatch):
    p, _, _ = person(MEMBER)
    r = client.post(f"/auth/people/{p.id}/unlock")
    assert r.status_code in (401, 403)
