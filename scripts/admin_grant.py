#!/usr/bin/env python3
"""Bootstrap the first admin, or manage grants from the machine itself.

The admin API can only create admins if an admin already exists. Something has
to break that circle, and the right something is shell access to the database
host — not an HTTP endpoint, which would be a way in for anyone who reaches the
API. If you can run this, you already own the deployment.

    python scripts/admin_grant.py you@example.com --write
    python scripts/admin_grant.py --list
    python scripts/admin_grant.py you@example.com --revoke

New grants are read-only unless `--write` is passed. Everything this script
does is recorded in the same audit table the API writes to, attributed to the
operating system user who ran it, because "someone with shell access did this"
is a fact an incident review needs.
"""
import argparse
import getpass
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))

from app.admin_models import AdminAudit, AdminGrant  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import User  # noqa: E402

BOLD, DIM, GREEN, RED, RESET = "\033[1m", "\033[2m", "\033[32m", "\033[31m", "\033[0m"


def _shell_actor() -> str:
    try:
        who = getpass.getuser()
    except Exception:
        who = os.environ.get("USER", "unknown")
    return f"{who}@{socket.gethostname()} (shell)"


def _log(db, action, target_id, detail, actor_id=None):
    """Audit a grant change made from the shell.

    `actor_id` is null: the operating system user is not an account, and
    inventing one would put a fictitious user id in the audit trail. The
    actor_email column carries who it really was.
    """
    db.add(
        AdminAudit(
            actor_id=actor_id,
            actor_email=_shell_actor(),
            action=action,
            target_type="user",
            target_id=str(target_id),
            reason="bootstrap via scripts/admin_grant.py",
            detail=detail,
            ok=True,
        )
    )


def list_grants(db) -> int:
    rows = db.query(AdminGrant).order_by(AdminGrant.id).all()
    if not rows:
        print(f"{DIM}No admin grants. Nobody can reach /api/v0/admin/.{RESET}")
        return 0
    print(f"{BOLD}{'EMAIL':<38} {'ACCESS':<10} {'STATE':<9} NOTE{RESET}")
    for g in rows:
        u = db.get(User, g.user_id)
        access = "read-only" if g.read_only else "write"
        state = f"{GREEN}live{RESET}" if g.live else f"{DIM}revoked{RESET}"
        pad = 9 + len(state) - len("revoked" if not g.live else "live")
        print(
            f"{(u.email if u else '<deleted>'):<38} {access:<10} "
            f"{state:<{pad}} {g.note or ''}"
        )
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("email", nargs="?", help="account to grant or revoke")
    p.add_argument("--write", action="store_true",
                   help="allow mutations; without this the grant can only look")
    p.add_argument("--revoke", action="store_true", help="remove an existing grant")
    p.add_argument("--list", action="store_true", help="show all grants")
    p.add_argument("--note", default=None, help="why this person has admin")
    args = p.parse_args()

    # The admin tables may not exist yet on a deployment that predates them,
    # and this script is the one tool that runs before the API ever starts —
    # so it applies the same schema fixes startup would.
    Base.metadata.create_all(
        engine, tables=[AdminGrant.__table__, AdminAudit.__table__]
    )
    from app.main import ensure_columns  # noqa: E402

    ensure_columns(engine)

    db = SessionLocal()
    try:
        if args.list or not args.email:
            return list_grants(db)

        user = db.query(User).filter(User.email == args.email).one_or_none()
        if user is None:
            print(f"{RED}No account for {args.email}.{RESET}", file=sys.stderr)
            print(f"{DIM}Register it first; admin is granted to an existing "
                  f"account, never created alongside one.{RESET}", file=sys.stderr)
            return 1

        existing = (
            db.query(AdminGrant).filter(AdminGrant.user_id == user.id).one_or_none()
        )

        if args.revoke:
            if existing is None or not existing.live:
                print(f"{DIM}{args.email} is not an admin.{RESET}")
                return 0
            existing.revoked_at = __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            )
            _log(db, "grant.revoke", user.id, f"revoked {args.email} from shell")
            db.commit()
            print(f"{GREEN}Revoked admin from {args.email}.{RESET}")
            return 0

        access = "write" if args.write else "read-only"
        if existing is not None:
            existing.revoked_at = None
            existing.read_only = not args.write
            existing.note = args.note or existing.note
            _log(db, "grant.create", user.id, f"re-granted {access} from shell")
            db.commit()
            print(f"{GREEN}Updated {args.email} to {access} admin.{RESET}")
            return 0

        db.add(
            AdminGrant(
                user_id=user.id,
                read_only=not args.write,
                granted_by=None,  # bootstrap: nobody above them
                note=args.note or "bootstrap admin",
            )
        )
        _log(db, "grant.create", user.id, f"bootstrapped {access} admin from shell")
        db.commit()
        print(f"{GREEN}{args.email} is now a {access} admin.{RESET}")
        if not args.write:
            print(f"{DIM}Read-only: they can see everything and change nothing. "
                  f"Re-run with --write to allow mutations.{RESET}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
