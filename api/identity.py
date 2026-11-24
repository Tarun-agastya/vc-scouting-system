"""
Who is asking — the owner at this Mac, or a colleague through the door.

HubDrive answers 127.0.0.1 only (launchd/com.vcscouting.api.plist), so the
only way in from another computer is the door (deploy/door/): a proxy on
this Mac that does HTTPS and Microsoft sign-in and then forwards the
request with two headers it sets itself, after removing any copy the
browser sent — the door marker, and the signed-in person's email.

  no marker            → the request was made on this Mac: the owner
                         (unless it names the door's host: refused)
  marker + email       → that colleague; "owner" if listed in
                         settings.owner_emails, else "member"
  marker, no email     → the door let something through unsigned: refused

Members can read and work with everything, delete included — a delete
goes to the trash and needs a reason (require_reason); only the owner can
remove things from the trash for good (require_owner). This module only decides
who; api/main.py's middleware records what they did (AuditEvent).
"""
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from config import settings


@dataclass(frozen=True)
class User:
    name: str   # email through the door; "owner" at the Mac
    role: str   # "owner" | "member"
    via: str    # "mac" | "door"


OWNER_AT_MAC = User("owner", "owner", "mac")


def _csv(value: str) -> list:
    return [v.strip().lower() for v in (value or "").split(",") if v.strip()]


def resolve(request: Request) -> Optional[User]:
    """The person behind this request, or None when the door sent no one."""
    if request.headers.get(settings.door_marker_header) is None:
        # Asked for by the colleagues' name but without the marker: the door
        # is misconfigured. Refused, so a broken door never makes everyone
        # the owner. At the Mac the owner uses 127.0.0.1 / localhost.
        host = request.headers.get("host", "").rsplit(":", 1)[0].lower()
        if host in _csv(settings.door_hostnames):
            return None
        return OWNER_AT_MAC
    email = (request.headers.get(settings.door_user_header) or "").strip().lower()
    if not email:
        return None
    return User(email, "owner" if email in _csv(settings.owner_emails) else "member", "door")


def current_user(request: Request) -> User:
    user = getattr(request.state, "user", None) or resolve(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to HubDrive first")
    return user


def require_owner(request: Request) -> User:
    """Route dependency for what only the owner may do: removing things from
    the trash for good."""
    user = current_user(request)
    if user.role != "owner":
        raise HTTPException(status_code=403,
                            detail="Only the HubDrive owner can remove things for good.")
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
