"""
Who may sign in to HubDrive, and how (Dec 2026, owner: protect it from our
own side — sign-in for everyone, only people on a list, some of them admins).

  Person (database/models.py)   one row per person on the list, admin or member
  add_person / reset_person     an admin adds someone, or resets them → a
                                one-time link (settings.invite_days); there
                                they choose a password (and connect their phone
                                when settings.signin_phone_code is on)
  sign_in                       email + password (+ 6-digit phone code) → a session
  person_for_session            the browser's cookie → the person, every request

Passwords: PBKDF2-SHA256, 600,000 rounds (OWASP's 2023 figure), salted per
person — Python's own hashlib; the Mac's Python has no scrypt. Phone codes:
TOTP (RFC 6238) — the 6-digit codes Microsoft Authenticator, Google
Authenticator or 1Password show; each code works once. Asked for only while
settings.signin_phone_code is on (off since 1 Dec 2026). settings.signin_max_failures
wrong tries (3) lock the account until an admin unlocks it (unlock_person, the
People page), or for settings.signin_lock_minutes when that is above 0. The session
cookie and the invite link are random tokens; only their SHA-256 is stored,
so a copy of the database signs nobody in.

Locked out, last admin included: on the Mac,
    python3 scripts/hubdrive_people.py reset <email>
"""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from datetime import datetime, timedelta
from typing import Optional, Tuple
from urllib.parse import quote

from config import settings
from database.models import Person, SignInSession

ROLES = ("admin", "member")
STEP = 30                           # seconds per phone code
_ROUNDS = 600_000                   # ~0.15 s a check on the Mac
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_TOUCH = timedelta(minutes=5)       # how stale last_seen_at may get before it is written

def _wrong() -> str:
    return "Email, password or code is wrong." if settings.signin_phone_code else "Email or password is wrong."
EXPIRED_LINK = "This link has expired or was already used. Ask an admin for a new one."


class AccountError(ValueError):
    """Something the person did not get right — the message is for them."""


def _now() -> datetime:
    return datetime.utcnow()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def normalise_email(email: str) -> str:
    return "".join((email or "").split()).lower()


# ── Passwords ────────────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ROUNDS)
    return f"pbkdf2_sha256${_ROUNDS}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    try:
        kind, rounds, salt, dk = (stored or "").split("$")
        if kind != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", (password or "").encode(), base64.b64decode(salt), int(rounds))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


_dummy_hash = None


def _spend_the_same_time(password: str) -> None:
    """An unknown email takes as long as a wrong password, so the answer
    time does not tell who is on the list."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _dummy_hash)


def password_problem(password: str, email: str) -> Optional[str]:
    password = password or ""
    if len(password) < settings.password_min_length:
        return (f"Choose a password of at least {settings.password_min_length} characters — "
                "a few words in a row are easy to remember.")
    if password.strip().lower() in (email, email.split("@")[0]) or len(set(password)) < 4:
        return "That password is too easy to guess. Choose another one."
    return None


# ── Phone codes (TOTP, RFC 6238) ─────────────────────────────────────────────

def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def matching_step(person: Person, code: str, now: Optional[float] = None) -> Optional[int]:
    """The time step the code belongs to, or None. One step either side is
    allowed for a phone clock that is a little off; a step at or before the
    last one used is refused, so an overheard code cannot be used again."""
    code = "".join((code or "").split())
    if not person.totp_secret or not re.fullmatch(r"\d{6}", code):
        return None
    current = int((time.time() if now is None else now) // STEP)
    last = person.totp_last_step if person.totp_last_step is not None else -1
    for step in (current - 1, current, current + 1):
        if step > last and hmac.compare_digest(code_at(person.totp_secret, step), code):
            return step
    return None


def otpauth_uri(email: str, secret: str) -> str:
    return (f"otpauth://totp/HubDrive:{quote(email)}?secret={secret}"
            f"&issuer=HubDrive&digits=6&period={STEP}")


def qr_svg(text: str) -> str:
    import segno
    return segno.make(text, error="m").svg_inline(scale=5, border=2, dark="#111111", light="#ffffff")


# ── Sessions ─────────────────────────────────────────────────────────────────

def _new_session(db, person: Person) -> str:
    now = _now()
    db.query(SignInSession).filter(SignInSession.expires_at <= now).delete(synchronize_session=False)
    token = secrets.token_urlsafe(32)
    db.add(SignInSession(token_hash=token_hash(token), person_id=person.id, created_at=now,
                         last_seen_at=now, expires_at=now + timedelta(days=settings.session_days)))
    return token


def script_session(db, person: Person, hours: int = 1) -> str:
    """A short sign-in for curl on the Mac (scripts/hubdrive_people.py
    token). Whoever can run scripts on the Mac can already reset anyone, so
    this gives nothing new — it only saves the detour."""
    if not person.password_hash:
        raise AccountError(f"{person.email} hasn't finished setting up yet.")
    token = _new_session(db, person)
    db.flush()
    db.query(SignInSession).filter(SignInSession.token_hash == token_hash(token)).update(
        {"expires_at": _now() + timedelta(hours=hours)}, synchronize_session=False)
    db.commit()
    return token


def person_for_session(db, token: Optional[str]) -> Optional[Person]:
    if not token:
        return None
    session = db.get(SignInSession, token_hash(token))
    now = _now()
    if session is None or session.expires_at <= now:
        return None
    person = db.get(Person, session.person_id)
    if person is None or not person.password_hash:
        return None
    if now - (session.last_seen_at or now) > _TOUCH:
        session.last_seen_at = now
        db.commit()
    return person


def end_session(db, token: Optional[str]) -> None:
    if token:
        db.query(SignInSession).filter(SignInSession.token_hash == token_hash(token)).delete(
            synchronize_session=False)
        db.commit()


def _end_sessions(db, person_id) -> None:
    db.query(SignInSession).filter(SignInSession.person_id == person_id).delete(synchronize_session=False)


# ── Signing in ───────────────────────────────────────────────────────────────

def _code_ok(person: Person, code: str) -> Tuple[bool, Optional[int]]:
    """(passes, the code's time step). Without phone codes, always passes."""
    if not settings.signin_phone_code:
        return True, None
    step = matching_step(person, code)
    return step is not None, step


# A lock that only an admin lifts (settings.signin_lock_minutes = 0).
LOCKED_FOR_GOOD = datetime(9999, 1, 1)


def _locked_message(until: datetime, now: datetime) -> str:
    if until >= LOCKED_FOR_GOOD:
        return "Too many wrong tries — this account is locked. Ask a HubDrive admin to unlock it."
    minutes = max(1, int((until - now).total_seconds() // 60) + 1)
    return f"Too many wrong tries. Try again in {minutes} minutes, or ask a HubDrive admin to unlock it."


def unlock_person(db, person: Person) -> None:
    """Lift a lock without touching the password — for a colleague who
    mistyped. (Reset sign-in is for a forgotten password.)"""
    person.failed_signins, person.locked_until = 0, None
    db.commit()


def sign_in(db, email: str, password: str, code: str = "") -> Tuple[Person, str]:
    email = normalise_email(email)
    person = db.query(Person).filter(Person.email == email).first() if email else None
    if person is None or not person.password_hash:
        _spend_the_same_time(password)
        raise AccountError(_wrong())
    now = _now()
    if person.locked_until and person.locked_until > now:
        raise AccountError(_locked_message(person.locked_until, now))
    ok, step = _code_ok(person, code) if verify_password(password, person.password_hash) else (False, None)
    if not ok:
        person.failed_signins = (person.failed_signins or 0) + 1
        locked = person.failed_signins >= settings.signin_max_failures
        if locked:
            person.locked_until = (now + timedelta(minutes=settings.signin_lock_minutes)
                                   if settings.signin_lock_minutes > 0 else LOCKED_FOR_GOOD)
            person.failed_signins = 0
        db.commit()
        raise AccountError(_locked_message(person.locked_until, now) if locked else _wrong())
    person.failed_signins, person.locked_until = 0, None
    person.last_signin_at = now
    if step is not None:
        person.totp_last_step = step
    token = _new_session(db, person)
    db.commit()
    return person, token


# ── Invites: adding and resetting people ─────────────────────────────────────

def _new_invite(person: Person) -> str:
    """Clears the password and the phone, and gives a new one-time link. A new
    phone secret is made either way, so switching phone codes on later only
    needs a reset, not a migration."""
    token = secrets.token_urlsafe(32)
    person.invite_hash = token_hash(token)
    person.invite_expires_at = _now() + timedelta(days=settings.invite_days)
    person.password_hash, person.totp_secret, person.totp_last_step = None, new_totp_secret(), None
    person.failed_signins, person.locked_until = 0, None
    return token


def add_person(db, email: str, name: str = "", role: str = "member", by: str = "") -> Tuple[Person, str]:
    email = normalise_email(email)
    if not _EMAIL.fullmatch(email):
        raise AccountError("That doesn't look like an email address.")
    if role not in ROLES:
        raise AccountError("Role must be admin or member.")
    if db.query(Person).filter(Person.email == email).first():
        raise AccountError(f"{email} is already on the list. Use “Reset sign-in” to send a new link.")
    person = Person(email=email, name=(name or "").strip()[:120] or None, role=role, created_by=by or None)
    token = _new_invite(person)
    db.add(person)
    db.commit()
    return person, token


def reset_person(db, person: Person) -> str:
    token = _new_invite(person)
    _end_sessions(db, person.id)
    db.commit()
    return token


def person_for_invite(db, token: str) -> Person:
    person = (db.query(Person).filter(Person.invite_hash == token_hash(token)).first()
              if token else None)
    if person is None or not person.invite_expires_at or person.invite_expires_at <= _now():
        raise AccountError(EXPIRED_LINK)
    return person


def invite_view(db, token: str) -> dict:
    person = person_for_invite(db, token)
    view = {"email": person.email, "name": person.name, "role": person.role,
            "phone_code": settings.signin_phone_code,
            "password_min_length": settings.password_min_length}
    if settings.signin_phone_code:
        secret = person.totp_secret
        view["qr_svg"] = qr_svg(otpauth_uri(person.email, secret))
        view["secret"] = " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))
    return view


def accept_invite(db, token: str, password: str, code: str = "") -> Tuple[Person, str]:
    person = person_for_invite(db, token)
    problem = password_problem(password, person.email)
    if problem:
        raise AccountError(problem)
    ok, step = _code_ok(person, code)
    if not ok:
        raise AccountError("That code didn't match. Make sure the phone sets its time automatically, "
                           "and type the newest code.")
    person.password_hash = hash_password(password)
    person.totp_last_step, person.last_signin_at = step, _now()
    person.invite_hash = person.invite_expires_at = None
    token = _new_session(db, person)
    db.commit()
    return person, token


# ── The list ─────────────────────────────────────────────────────────────────

def _admins(db) -> int:
    return db.query(Person).filter(Person.role == "admin").count()


def set_role(db, person: Person, role: str) -> None:
    if role not in ROLES:
        raise AccountError("Role must be admin or member.")
    if person.role == "admin" and role != "admin" and _admins(db) <= 1:
        raise AccountError("HubDrive needs at least one admin. Make someone else admin first.")
    person.role = role
    db.commit()


def remove_person(db, person: Person) -> None:
    if person.role == "admin" and _admins(db) <= 1:
        raise AccountError("HubDrive needs at least one admin. Make someone else admin first.")
    _end_sessions(db, person.id)
    db.delete(person)
    db.commit()


def status_of(person: Person) -> str:
    now = _now()
    if person.password_hash:
        return "locked" if person.locked_until and person.locked_until > now else "active"
    if person.invite_expires_at and person.invite_expires_at > now:
        return "invited"
    return "link expired"


def describe(person: Person) -> dict:
    iso = lambda d: d.isoformat() if d else None
    return {"id": str(person.id), "email": person.email, "name": person.name, "role": person.role,
            "status": status_of(person), "invite_expires_at": iso(person.invite_expires_at),
            "last_signin_at": iso(person.last_signin_at), "created_by": person.created_by,
            "created_at": iso(person.created_at)}


def list_people(db) -> list:
    rows = db.query(Person).order_by(Person.role, Person.email).all()
    return [describe(p) for p in rows]


def counts(db) -> dict:
    total = db.query(Person).count()
    active = db.query(Person).filter(Person.password_hash.isnot(None)).count()
    return {"people": total, "active": active}
