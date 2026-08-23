"""Bearer-token auth for users, and machine-key auth for host daemons."""
from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from .db import get_db
from .models import Machine, User


def _token(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    return authorization.split(" ", 1)[1].strip()


def current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    user = db.query(User).filter(User.api_key == _token(authorization)).one_or_none()
    if user is None:
        raise HTTPException(401, "invalid api key")
    return user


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
