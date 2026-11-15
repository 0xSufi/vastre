"""Operator admin: grants and the audit trail.

Two decisions worth stating.

**Admin is a grant, not a flag on the user.** A boolean says someone is an
admin; a grant row says who made them one, when, and lets it be revoked with
that history intact. For the surface that can see every tenant's money and
destroy anyone's rental, "who gave this person the keys" is the first question
after an incident.

**Every mutation is audited with a reason.** Not "an admin destroyed instance
41" but "admin X destroyed instance 41 because Y, and here is what it looked
like before". An audit row that cannot answer *why* is a log line, not an audit.
"""
import datetime as dt

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)

from .db import Base


def _now():
    return dt.datetime.now(dt.timezone.utc)


class AdminGrant(Base):
    """Admin rights for one account.

    `read_only` exists because most operator work is looking, not touching, and
    the safe default for a dangerous surface is that it cannot change anything.
    """

    __tablename__ = "admin_grants"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, unique=True)
    read_only = Column(Boolean, nullable=False, default=True)
    # Null for the bootstrap admin, who by definition has nobody above them.
    granted_by = Column(Integer, ForeignKey("users.id"))
    note = Column(String(255))
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    revoked_at = Column(DateTime(timezone=True))

    @property
    def live(self) -> bool:
        return self.revoked_at is None


class AdminAudit(Base):
    """One row per state-changing admin action.

    `before` and `after` are snapshots of just the fields that moved, so a row
    is readable years later without replaying the code that wrote it.
    """

    __tablename__ = "admin_audit"

    id = Column(Integer, primary_key=True)
    ts = Column(DateTime(timezone=True), nullable=False, default=_now)
    # Nullable because not every actor is an account. Bootstrapping the first
    # admin happens from a shell on the database host, and the operating system
    # user behind it has no user row — inventing one would put a fictitious id
    # in the audit trail. actor_email is the identity that is always present.
    actor_id = Column(Integer, ForeignKey("users.id"))
    actor_email = Column(String(255), nullable=False)
    action = Column(String(64), nullable=False)
    target_type = Column(String(32))  # machine | instance | user | volume
    target_id = Column(String(64))
    # Required by the API, not by the column: a nullable column keeps rows
    # written by future callers that forget, rather than losing the audit.
    reason = Column(Text)
    before = Column(JSON)
    after = Column(JSON)
    ok = Column(Boolean, nullable=False, default=True)
    detail = Column(Text)


Index("ix_admin_audit_ts", AdminAudit.ts)
Index("ix_admin_audit_actor", AdminAudit.actor_id)
Index("ix_admin_audit_target", AdminAudit.target_type, AdminAudit.target_id)
