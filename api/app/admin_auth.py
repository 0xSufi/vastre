"""Admin authentication and auditing.

The rule this module exists to enforce: **an admin route is invisible to
everyone else**. A non-admin gets 404, never 403, because 403 confirms the
endpoint exists and tells an attacker where to aim. The surface that can read
every tenant's balance should not advertise itself.

Two dependencies:

    admin        — any live grant. Read-only admins pass.
    admin_write  — a grant that is not read-only. Everything destructive.
"""
import datetime as dt

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .admin_models import AdminAudit, AdminGrant
from .auth import current_user
from .db import get_db
from .models import User

# Deliberately the same shape FastAPI emits for an unrouted path, so a probe
# cannot distinguish "no such endpoint" from "not allowed".
NOT_FOUND = HTTPException(404, "Not Found")


def _grant(db: Session, user: User) -> AdminGrant | None:
    g = (
        db.query(AdminGrant)
        .filter(AdminGrant.user_id == user.id, AdminGrant.revoked_at.is_(None))
        .one_or_none()
    )
    return g


def admin(
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> User:
    """Any live admin grant, read-only included."""
    if _grant(db, user) is None:
        raise NOT_FOUND
    request.state.admin_user = user
    return user


def admin_write(
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> User:
    """A grant that may change something.

    Read-only is the default for new grants, so this is the narrower door and
    an operator has to be given write access deliberately.
    """
    g = _grant(db, user)
    if g is None:
        raise NOT_FOUND
    if g.read_only:
        # Here 403 is right: the caller has already proven they are an admin,
        # so there is nothing left to hide, and they need to know why.
        raise HTTPException(403, "this admin grant is read-only")
    request.state.admin_user = user
    return user


def audit(
    db: Session,
    actor: User,
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | int | None = None,
    reason: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
    ok: bool = True,
    detail: str | None = None,
) -> AdminAudit:
    """Record one admin mutation.

    Called *before* committing the change it describes, so the audit row and
    the change land in the same transaction: an action can never succeed
    unaudited, and an audit row can never describe something that was rolled
    back.
    """
    row = AdminAudit(
        actor_id=actor.id,
        actor_email=actor.email,
        action=action,
        target_type=target_type,
        target_id=None if target_id is None else str(target_id),
        reason=reason,
        before=before,
        after=after,
        ok=ok,
        detail=detail,
    )
    db.add(row)
    return row


def require_reason(reason: str | None, what: str) -> str:
    """Destructive admin actions must say why.

    An audit trail of 'admin destroyed instance 41' with no reason is a log
    line. The reason is the part a future incident review actually needs, so it
    is enforced rather than encouraged.
    """
    text = (reason or "").strip()
    if len(text) < 8:
        raise HTTPException(
            400,
            f"{what} needs a reason of at least 8 characters — it goes in the "
            "audit log and is what someone reads when asking why this happened",
        )
    return text


def grant_json(g: AdminGrant, email: str | None = None) -> dict:
    return {
        "id": g.id,
        "user_id": g.user_id,
        "email": email,
        "read_only": g.read_only,
        "granted_by": g.granted_by,
        "note": g.note,
        "created_at": g.created_at.isoformat() if g.created_at else None,
        "live": g.live,
    }


def audit_json(a: AdminAudit) -> dict:
    return {
        "id": a.id,
        "ts": a.ts.isoformat() if a.ts else None,
        "actor": a.actor_email,
        "actor_id": a.actor_id,
        "action": a.action,
        "target": (
            f"{a.target_type} {a.target_id}" if a.target_type else None
        ),
        "target_type": a.target_type,
        "target_id": a.target_id,
        "reason": a.reason,
        "before": a.before,
        "after": a.after,
        "ok": a.ok,
        "detail": a.detail,
    }


def _now():
    return dt.datetime.now(dt.timezone.utc)
