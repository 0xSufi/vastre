"""Bearer-token auth.

Three kinds of credential reach this layer:

  * a user's primary API key — unscoped, can do anything the account can
  * a scoped `ApiKey` row — may be read-only, so a CI job cannot spend money
  * a machine key — issued to a host daemon, and useless for anything else

Read-only enforcement lives here rather than on each route, because a rule that
has to be remembered at 30 call sites is a rule that will be forgotten at one.
"""
import datetime as dt

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from .db import get_db
from .models import ApiKey, Machine, User

# Methods that change something. Anything not here is a read.
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _token(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    return authorization.split(" ", 1)[1].strip()


def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    token = _token(authorization)

    user = db.query(User).filter(User.api_key == token).one_or_none()
    if user is not None:
        request.state.api_scope = "full"
        return user

    scoped = db.query(ApiKey).filter(ApiKey.key == token).one_or_none()
    if scoped is None or not scoped.live:
        raise HTTPException(401, "invalid api key")

    if scoped.scope == "readonly" and request.method in WRITE_METHODS:
        raise HTTPException(
            403,
            "this API key is read-only; use a full-scope key to make changes",
        )

    scoped.last_used_at = dt.datetime.now(dt.timezone.utc)
    request.state.api_scope = scoped.scope
    owner = db.get(User, scoped.user_id)
    if owner is None:
        raise HTTPException(401, "invalid api key")
    return owner


def current_host(user: User = Depends(current_user)) -> User:
    if not user.is_host:
        raise HTTPException(403, "this account is not a host account")
    return user


def current_machine(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Machine:
    """Daemon auth. The machine key is issued once at registration."""
    machine = (
        db.query(Machine).filter(Machine.machine_key == _token(authorization)).one_or_none()
    )
    if machine is None:
        raise HTTPException(401, "invalid machine key")
    return machine
