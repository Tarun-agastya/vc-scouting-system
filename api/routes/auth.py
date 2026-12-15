"""
Signing in, and the People list (processing/accounts.py, Dec 2026).

Open to everyone (api/main.py PUBLIC_PATHS) — they are how one gets in:
  GET    /auth/status                   is anyone set up yet?
  POST   /auth/signin                   email + password (+ phone code) → session cookie
  POST   /auth/invite/look              an invite link's token → who it is for (+ the QR code)
  POST   /auth/invite/accept            token + new password (+ first code) → session cookie

Signed in:
  POST   /auth/signout

Admins only:
  GET    /auth/people                   everyone on the list
  POST   /auth/people                   add someone → their one-time link
  PATCH  /auth/people/{id}              admin or member
  POST   /auth/people/{id}/reset        new password and phone → a new link
  DELETE /auth/people/{id}              take someone off the list (needs a reason)

Invite tokens travel in the body, never in a URL path or query, so they do
not land in the access log; the link itself carries the token after "#",
which browsers never send to the server.
"""
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api import identity
from api.identity import require_admin, require_reason
from config import settings
from database.connection import get_db
from database.models import AuditEvent, Person
from processing import accounts

router = APIRouter()

_WRONG_PAUSE = 0.4   # seconds added to every failed sign-in


class SignIn(BaseModel):
    email: str
    password: str
    code: str = ""          # only checked while settings.signin_phone_code is on


class InviteToken(BaseModel):
    token: str


class InviteAccept(BaseModel):
    token: str
    password: str
    code: str = ""


class NewPerson(BaseModel):
    email: str
    name: str = ""
    role: str = "member"


class RoleChange(BaseModel):
    role: str


def _record(db, name: str, role: str, path: str, status: int) -> None:
    """Sign-ins go to the Activity page like any change. The middleware does
    not see them, because nobody is signed in yet when they start."""
    try:
        db.add(AuditEvent(user_name=name[:254], role=role, via="password", method="POST", path=path,
                          status=status))
        db.commit()
    except Exception:
        db.rollback()


def _set_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(identity.COOKIE, token, max_age=settings.session_days * 86400, path="/",
                        httponly=True, samesite="lax", secure=request.url.scheme == "https")


def _link(request: Request, token: str) -> str:
    return f"{str(request.base_url).rstrip('/')}/dashboard/setup.html#{token}"


def _person(db, person_id: str) -> Person:
    try:
        person = db.get(Person, uuid.UUID(person_id))
    except ValueError:
        person = None
    if person is None:
        raise HTTPException(status_code=404, detail="Not on the list any more")
    return person


@router.get("/status")
def status(db: Session = Depends(get_db)):
    return {"setup_needed": accounts.counts(db)["active"] == 0, "phone_code": settings.signin_phone_code}


@router.post("/signin")
def sign_in(body: SignIn, request: Request, response: Response, db: Session = Depends(get_db)):
    try:
        person, token = accounts.sign_in(db, body.email, body.password, body.code)
    except accounts.AccountError as exc:
        db.rollback()
        known = db.query(Person).filter(Person.email == accounts.normalise_email(body.email)).first()
        _record(db, known.email if known else "(not on the list)", known.role if known else "", "/auth/signin", 401)
        time.sleep(_WRONG_PAUSE)
        raise HTTPException(status_code=401, detail=str(exc))
    _record(db, person.email, person.role, "/auth/signin", 200)
    _set_cookie(request, response, token)
    return {"name": person.email, "role": person.role}


@router.post("/signout")
def sign_out(request: Request, response: Response, db: Session = Depends(get_db)):
    accounts.end_session(db, request.cookies.get(identity.COOKIE))
    identity.forget()
    response.delete_cookie(identity.COOKIE, path="/")
    return {"status": "signed out"}


@router.post("/invite/look")
def invite_look(body: InviteToken, db: Session = Depends(get_db)):
    try:
        return accounts.invite_view(db, body.token)
    except accounts.AccountError as exc:
        raise HTTPException(status_code=410, detail=str(exc))


@router.post("/invite/accept")
def invite_accept(body: InviteAccept, request: Request, response: Response, db: Session = Depends(get_db)):
    try:
        person, token = accounts.accept_invite(db, body.token, body.password, body.code)
    except accounts.AccountError as exc:
        db.rollback()
        expired = str(exc) == accounts.EXPIRED_LINK
        raise HTTPException(status_code=410 if expired else 422, detail=str(exc))
    _record(db, person.email, person.role, "/auth/invite/accept", 200)
    identity.forget()
    _set_cookie(request, response, token)
    return {"name": person.email, "role": person.role}


@router.get("/people", dependencies=[Depends(require_admin)])
def people(db: Session = Depends(get_db)):
    return {"people": accounts.list_people(db), "invite_days": settings.invite_days,
            "session_days": settings.session_days}


@router.post("/people")
def add_person(body: NewPerson, request: Request, user=Depends(require_admin), db: Session = Depends(get_db)):
    try:
        person, token = accounts.add_person(db, body.email, body.name, body.role, by=user.name)
    except accounts.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    return {"person": accounts.describe(person), "link": _link(request, token)}


@router.patch("/people/{person_id}", dependencies=[Depends(require_admin)])
def change_role(person_id: str, body: RoleChange, db: Session = Depends(get_db)):
    person = _person(db, person_id)
    try:
        accounts.set_role(db, person, body.role)
    except accounts.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    identity.forget()
    return {"person": accounts.describe(person)}


@router.post("/people/{person_id}/reset", dependencies=[Depends(require_admin)])
def reset_person(person_id: str, request: Request, db: Session = Depends(get_db)):
    person = _person(db, person_id)
    token = accounts.reset_person(db, person)
    identity.forget()
    return {"person": accounts.describe(person), "link": _link(request, token)}


@router.post("/people/{person_id}/unlock", dependencies=[Depends(require_admin)])
def unlock_person(person_id: str, db: Session = Depends(get_db)):
    """Lift a sign-in lock; the password stays as it is."""
    person = _person(db, person_id)
    accounts.unlock_person(db, person)
    identity.forget()
    return {"person": accounts.describe(person)}


@router.delete("/people/{person_id}", dependencies=[Depends(require_admin), Depends(require_reason)])
def remove_person(person_id: str, db: Session = Depends(get_db)):
    person = _person(db, person_id)
    try:
        accounts.remove_person(db, person)
    except accounts.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    identity.forget()
    return {"status": "removed"}
