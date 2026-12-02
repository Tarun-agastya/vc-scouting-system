"""
Who is asking. Since Dec 2026 everyone signs in — at the Mac too — and only
people on the People list get in (processing/accounts.py).

  session cookie        → the person it belongs to (password + phone code)
  door marker + email   → Microsoft sign-in through the door (deploy/door/),
                          believed only when the marker carries
                          settings.door_secret, and only for an email that
                          is on the People list
  anything else         → nobody: 401, and the dashboard shows the sign-in page

Until Dec 2026 a request made on this Mac was the owner without signing in.
That was safe on one desk and a trap the moment any road led to the Mac: a
tunnel or a proxy also connects from the Mac, so everyone it let in would
have been the owner. Now where a request comes from decides nothing.

Members read and work with everything, delete included — a delete goes to
the trash and needs a reason (require_reason). Admins also manage the
People list and remove things from the trash for good (require_admin).
This module only decides who; api/main.py's middleware records what they
did (AuditEvent).
"""
import hmac
import threading
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from config import settings

COOKIE = "hubdrive_session"


@dataclass(frozen=True)
class User:
    name: str   # the person's email
    role: str   # "admin" | "member"
    via: str    # "password" | "door" (Microsoft sign-in)


def _csv(value: str) -> list:
    return [v.strip().lower() for v in (value or "").split(",") if v.strip()]


# Every request looks its cookie up; the dashboard polls every few seconds,
# so answers are kept for a short while. forget() after a sign-out, a reset
# or a removal makes those take effect at once in this process.
_CACHE_SECONDS = 30
_cache: dict = {}
_cache_lock = threading.Lock()


def forget() -> None:
    with _cache_lock:
        _cache.clear()


def _cached(key: str, load):
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    value = load()
    with _cache_lock:
        if len(_cache) > 500:
            _cache.clear()
        _cache[key] = (now + _CACHE_SECONDS, value)
    return value


def _from_db(fn):
    from database.connection import SessionLocal
    db = SessionLocal()
    try:
        return fn(db)
    finally:
        db.close()


def _door_user(request: Request) -> Optional[User]:
    secret = settings.door_secret or ""
    marker = request.headers.get(settings.door_marker_header) or ""
    if not secret or not hmac.compare_digest(marker.encode(), secret.encode()):
        return None
    email = "".join((request.headers.get(settings.door_user_header) or "").split()).lower()
    if not email:
        return None

    def load(db):
        from database.models import Person
        p = db.query(Person).filter(Person.email == email).first()
        return User(p.email, p.role, "door") if p else None
    return _cached("door:" + email, lambda: _from_db(load))


def _session_user(token: str) -> Optional[User]:
    from processing import accounts

    def load(db):
        p = accounts.person_for_session(db, token)
        return User(p.email, p.role, "password") if p else None
    return _cached("s:" + accounts.token_hash(token), lambda: _from_db(load))


def resolve(request: Request) -> Optional[User]:
    """The signed-in person behind this request, or None. A marker that
    does not carry the door's secret counts as no marker at all."""
    if request.headers.get(settings.door_marker_header) is not None:
        user = _door_user(request)
        if user is not None:
            return user
    token = request.cookies.get(COOKIE)
    return _session_user(token) if token else None


def current_user(request: Request) -> User:
    user = getattr(request.state, "user", None) or resolve(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to HubDrive first")
    return user


def require_admin(request: Request) -> User:
    """Route dependency for what only admins may do: the People list, and
    removing things from the trash for good."""
    user = current_user(request)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Only a HubDrive admin can do this.")
    return user


REASON_HEADER = "X-Delete-Reason"
MIN_REASON = 3


def delete_reason(request: Request) -> Optional[str]:
    """The reason the dashboard sends with a delete (URL-encoded, so umlauts
    survive an HTTP header)."""
    from urllib.parse import unquote

    raw = request.headers.get(REASON_HEADER)
    return " ".join(unquote(raw).split())[:2000] if raw else None


def require_reason(request: Request) -> str:
    """Route dependency for every delete (24 Nov 2026, owner): anyone may
    delete — it goes to the trash — but must say why. The reason and the
    person go into the trash entry (processing/actor.py carries them).
    tests/test_trash.py fails for a delete route without it."""
    reason = delete_reason(request) or ""
    if len(reason) < MIN_REASON:
        raise HTTPException(status_code=422,
                            detail="Say why you're deleting this — a short reason is required.")
    return reason


def allowed_hosts() -> list:
    """Host headers HubDrive answers. Anything else is refused, so a web page
    whose domain is pointed at 127.0.0.1 ("DNS rebinding") gets nothing."""
    return ["127.0.0.1", "localhost"] + _csv(settings.door_hostnames)


def allowed_origins() -> list:
    port = settings.api_port
    return ([f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
            + [f"https://{h}" for h in _csv(settings.door_hostnames)])


def origin_ok(request: Request) -> bool:
    """A change may come from HubDrive's own pages, or from a script (no
    Origin header at all) — never from another website open in the same
    browser. Browsers always send Origin with a cross-site POST, form posts
    included, which the CORS settings alone do not stop."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    if origin in allowed_origins():
        return True
    host = request.headers.get("host", "")
    return bool(host) and urlparse(origin).netloc == host
