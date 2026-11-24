"""
Who is making this change, and why — for every write, wherever it happens.

api/main.py's middleware sets both for each request from the signed-in
person (api/identity.py) and, for a delete, the reason they typed. The change
log (processing/change_log.py) and the trash (processing/trash.py) read them,
so a field edit, a merge or a delete deep inside a helper is attributed
without passing a name through every call.

Outside a request — the worker's nightly jobs, scripts — nobody is set, and
the change is HubDrive's own ("HubDrive (automatic)").
"""
import contextvars
from contextlib import contextmanager
from typing import Optional

AUTOMATIC = "HubDrive (automatic)"

_who = contextvars.ContextVar("actor_who", default=None)
_reason = contextvars.ContextVar("actor_reason", default=None)


def set_actor(name: Optional[str], reason: Optional[str] = None) -> None:
    """For the current request (its context ends with it)."""
    _who.set(name)
    _reason.set(reason)


@contextmanager
def acting_as(name: Optional[str], reason: Optional[str] = None):
    """For scripts and tests: attribute the changes inside the block."""
    t1, t2 = _who.set(name), _reason.set(reason)
    try:
        yield
    finally:
        _who.reset(t1)
        _reason.reset(t2)


def who() -> Optional[str]:
    """The person making the change, or None when HubDrive does it itself."""
    return _who.get()


def who_or_automatic() -> str:
    return _who.get() or AUTOMATIC


def reason() -> Optional[str]:
    """The reason given for a delete in this request, if any."""
    return _reason.get()
