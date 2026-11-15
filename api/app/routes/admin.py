"""Operator admin API.

Three rules hold everywhere in this file.

**The surface is invisible.** Every route depends on `admin` or `admin_write`,
and a caller without a grant gets 404 — the same response an unrouted path
gives. Nothing here confirms its own existence to a normal API key.

**Nothing destructive happens quietly.** Mutations require a written reason and
land in `admin_audit` in the same transaction as the change. Destroying someone
else's rental additionally requires the caller to have been shown the
settlement first: the unconfirmed call returns the preview and refuses.

**No route ever returns another account's credentials.** Not the API key, not a
scoped key, not an SSH key — public or private. An operator can see what a
tenant is spending and what they are running; they cannot become them.
"""
import datetime as dt
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import admin_ops, billing, scheduler
from ..admin_auth import (
    admin,
    admin_write,
    audit,
    audit_json,
    grant_json,
    require_reason,
)
from ..admin_models import AdminAudit, AdminGrant
from ..db import get_db
from ..models import Instance, Ledger, Machine, User, Volume

router = APIRouter(prefix="/api/v0/admin", tags=["admin"])


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _f(x) -> float:
    return float(Decimal(x or 0))


def _machine(db: Session, machine_id: int) -> Machine:
    m = db.get(Machine, machine_id)
    if m is None:
        raise HTTPException(404, f"no machine {machine_id}")
    return m


def _instance(db: Session, instance_id: int) -> Instance:
    i = db.get(Instance, instance_id)
    if i is None:
        raise HTTPException(404, f"no instance {instance_id}")
    return i


def _user(db: Session, user_id: int) -> User:
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, f"no user {user_id}")
    return u


# ============================================================ grants & audit ==
@router.get("/whoami/")
def whoami(actor: User = Depends(admin), db: Session = Depends(get_db)):
    """Confirms the caller is an admin and says what kind.

    The console calls this on load: a 404 means "hide the admin nav entirely",
    which is what a non-admin must see.
    """
    g = (
        db.query(AdminGrant)
        .filter(AdminGrant.user_id == actor.id, AdminGrant.revoked_at.is_(None))
        .one()
    )
    return {"email": actor.email, "grant": grant_json(g, actor.email)}


@router.get("/grants/")
def list_grants(
    include_revoked: bool = Query(False),
    actor: User = Depends(admin),
    db: Session = Depends(get_db),
):
    q = db.query(AdminGrant)
    if not include_revoked:
        q = q.filter(AdminGrant.revoked_at.is_(None))
    out = []
    for g in q.order_by(AdminGrant.id).all():
        u = db.get(User, g.user_id)
        row = grant_json(g, u.email if u else None)
        row["revoked_at"] = g.revoked_at.isoformat() if g.revoked_at else None
        out.append(row)
    return {"grants": out}


class GrantIn(BaseModel):
    email: str
    read_only: bool = True
    note: str | None = None
    reason: str | None = None


@router.post("/grants/")
def create_grant(
    body: GrantIn,
    actor: User = Depends(admin_write),
    db: Session = Depends(get_db),
):
    """Make someone an admin.

    Granting admin is itself an audited, reasoned action — it is the single
    most consequential thing anyone can do in this API.
    """
    reason = require_reason(body.reason, "granting admin")
    target = db.query(User).filter(User.email == body.email).one_or_none()
    if target is None:
        raise HTTPException(404, f"no account for {body.email}")

    existing = (
        db.query(AdminGrant).filter(AdminGrant.user_id == target.id).one_or_none()
    )
    if existing is not None and existing.live:
        raise HTTPException(409, f"{body.email} is already an admin")

    if existing is not None:
        # Re-granting a revoked admin reuses the row (user_id is unique), but
        # the audit trail keeps both events.
        existing.revoked_at = None
        existing.read_only = body.read_only
        existing.granted_by = actor.id
        existing.note = body.note
        existing.created_at = _now()
        g = existing
    else:
        g = AdminGrant(
            user_id=target.id,
            read_only=body.read_only,
            granted_by=actor.id,
            note=body.note,
        )
        db.add(g)

    audit(
        db,
        actor,
        "grant.create",
        target_type="user",
        target_id=target.id,
        reason=reason,
        after={"email": target.email, "read_only": body.read_only, "note": body.note},
    )
    db.commit()
    return {"success": True, "grant": grant_json(g, target.email)}


@router.delete("/grants/{user_id}/")
def revoke_grant(
    user_id: int,
    reason: str | None = Body(None, embed=True),
    actor: User = Depends(admin_write),
    db: Session = Depends(get_db),
):
    reason = require_reason(reason, "revoking admin")
    g = (
        db.query(AdminGrant)
        .filter(AdminGrant.user_id == user_id, AdminGrant.revoked_at.is_(None))
        .one_or_none()
    )
    if g is None:
        raise HTTPException(404, f"user {user_id} is not an admin")

    live_admins = (
        db.query(AdminGrant)
        .filter(AdminGrant.revoked_at.is_(None), AdminGrant.read_only.is_(False))
        .count()
    )
    if not g.read_only and live_admins <= 1:
        # Locking everyone out of the admin surface would need a shell on the
        # database to undo. Refuse rather than require that recovery.
        raise HTTPException(
            409,
            "this is the last write-capable admin; grant another one before "
            "revoking this one, or the admin surface becomes unreachable",
        )

    target = db.get(User, user_id)
    g.revoked_at = _now()
    audit(
        db,
        actor,
        "grant.revoke",
        target_type="user",
        target_id=user_id,
        reason=reason,
        before={"email": target.email if target else None, "read_only": g.read_only},
    )
    db.commit()
    return {"success": True, "revoked": user_id}


@router.get("/audit/")
def read_audit(
    limit: int = Query(100, le=1000),
    action: str | None = Query(None),
    actor_id: int | None = Query(None),
    target_type: str | None = Query(None),
    target_id: str | None = Query(None),
    actor: User = Depends(admin),
    db: Session = Depends(get_db),
):
    """The record of what operators have done.

    Readable by any admin including read-only ones: oversight that only the
    powerful can perform is not oversight.
    """
    q = db.query(AdminAudit)
    if action:
        q = q.filter(AdminAudit.action == action)
    if actor_id:
        q = q.filter(AdminAudit.actor_id == actor_id)
    if target_type:
        q = q.filter(AdminAudit.target_type == target_type)
    if target_id:
        q = q.filter(AdminAudit.target_id == str(target_id))
    rows = q.order_by(AdminAudit.id.desc()).limit(limit).all()
    return {"entries": [audit_json(a) for a in rows], "count": len(rows)}


# ==================================================================== fleet ==
@router.get("/machines/")
def list_machines(
    actor: User = Depends(admin), db: Session = Depends(get_db)
):
    """Every machine on the platform, with the reason it is or is not selling.

    The host console shows a host their own machines. This shows all of them,
    and answers the question that actually gets asked — "why isn't it listed?"
    — instead of leaving an operator to infer it from five separate booleans.
    """
    out = []
    for m in db.query(Machine).order_by(Machine.id).all():
        host = db.get(User, m.host_id)
        gate = admin_ops.market_gate(db, m)
        hb = m.last_heartbeat
        out.append(
            {
                "id": m.id,
                "hostname": m.hostname,
                "host": host.email if host else None,
                "host_id": m.host_id,
                "gpu_name": m.gpu_name,
                "num_gpus": m.num_gpus,
                "gpus_rented": m.gpus_rented(),
                "online": m.online,
                "verified": m.verified,
                "listed": m.listed,
                "gpu_passthrough": m.gpu_passthrough,
                "passthrough_msg": m.passthrough_msg,
                "dph_base": _f(m.dph_base),
                "dlperf": m.dlperf,
                "reliability": m.reliability,
                "geolocation": m.geolocation,
                "public_ipaddr": m.public_ipaddr,
                "last_heartbeat": hb.isoformat() if hb else None,
                "sellable": gate["sellable"],
                "blocked_by": gate["blocked_by"],
            }
        )
    # Machines that are actually doing something first. A fleet accumulates
    # long-dead rows that are still flagged listed, and sorting by id buries
    # the four boxes anyone cares about under thirty that stopped answering
    # days ago.
    out.sort(key=lambda m: (m["online"], m["gpus_rented"] > 0, m["id"]), reverse=True)
    return {"machines": out, "count": len(out)}


@router.get("/machines/{machine_id}/")
def machine_detail(
    machine_id: int, actor: User = Depends(admin), db: Session = Depends(get_db)
):
    m = _machine(db, machine_id)
    host = db.get(User, m.host_id)
    live = (
        db.query(Instance)
        .filter(Instance.machine_id == m.id, Instance.destroyed_at.is_(None))
        .all()
    )
    return {
        "id": m.id,
        "hostname": m.hostname,
        "host": host.email if host else None,
        "gpu_name": m.gpu_name,
        "num_gpus": m.num_gpus,
        "gpu_ram_mb": m.gpu_ram_mb,
        "cpu_name": m.cpu_name,
        "cpu_arch": m.cpu_arch,
        "cpu_cores": m.cpu_cores,
        "cpu_ram_mb": m.cpu_ram_mb,
        "disk_space_gb": m.disk_space_gb,
        "driver_version": m.driver_version,
        "cuda_max_good": m.cuda_max_good,
        "inet_up_mbps": m.inet_up_mbps,
        "inet_down_mbps": m.inet_down_mbps,
        "gpu_passthrough": m.gpu_passthrough,
        "passthrough_msg": m.passthrough_msg,
        "verified": m.verified,
        "listed": m.listed,
        "online": m.online,
        "dph_base": _f(m.dph_base),
        "storage_cost": _f(m.storage_cost),
        "min_bid": _f(m.min_bid),
        "market": admin_ops.market_gate(db, m),
        "instances": [
            {
                "id": i.id,
                "renter_id": i.renter_id,
                "num_gpus": i.num_gpus,
                "gpu_idxs": i.gpu_idxs,
                "status": i.actual_status,
                "is_bid": i.is_bid,
                "label": i.label,
            }
            for i in live
        ],
        # Deliberately absent: machine_key. It is the credential the daemon
        # authenticates with, and an operator has no reason to hold it.
    }


class MachineFlagIn(BaseModel):
    listed: bool | None = None
    verified: bool | None = None
    reason: str | None = None


@router.post("/machines/{machine_id}/flags/")
def set_machine_flags(
    machine_id: int,
    body: MachineFlagIn,
    actor: User = Depends(admin_write),
    db: Session = Depends(get_db),
):
    """Force a machine on or off the market.

    Taking a machine off the market is the lever for a host whose hardware is
    misbehaving — it stops new rentals without touching the ones already
    running, which stay the renters' property.
    """
    reason = require_reason(body.reason, "changing machine flags")
    m = _machine(db, machine_id)
    before = {"listed": m.listed, "verified": m.verified}

    if body.listed is None and body.verified is None:
        raise HTTPException(400, "nothing to change: pass listed and/or verified")
    if body.listed is not None:
        m.listed = body.listed
    if body.verified is not None:
        m.verified = body.verified

    after = {"listed": m.listed, "verified": m.verified}
    audit(
        db,
        actor,
        "machine.flags",
        target_type="machine",
        target_id=m.id,
        reason=reason,
        before=before,
        after=after,
    )
    db.commit()
    return {"success": True, "machine": m.id, "before": before, "after": after}


@router.get("/ghosts/")
def ghosts(
    stale_seconds: int = Query(3600),
    actor: User = Depends(admin),
    db: Session = Depends(get_db),
):
    """Duplicate machine rows, grouped by the physical box they belong to."""
    return {"groups": admin_ops.ghost_machines(db, stale_seconds)}


@router.post("/machines/{machine_id}/retire/")
def retire_machine(
    machine_id: int,
    reason: str | None = Body(None, embed=True),
    actor: User = Depends(admin_write),
    db: Session = Depends(get_db),
):
    """Retire a stale duplicate row.

    A row that never carried a rental is deleted outright. A row that did is
    neutralised instead — unlisted, unverified, and its daemon credential
    rotated so a zombie agent cannot revive it — because deleting it would
    orphan the billing history that points at it.
    """
    reason = require_reason(reason, "retiring a machine")
    m = _machine(db, machine_id)

    if m.gpus_rented() > 0:
        raise HTTPException(
            409,
            f"machine {m.id} still holds {m.gpus_rented()} rented GPU(s); "
            "a row someone is renting from is not a ghost",
        )

    insts = db.query(Instance).filter(Instance.machine_id == m.id).count()
    vols = db.query(Volume).filter(Volume.machine_id == m.id).count()
    before = {
        "hostname": m.hostname,
        "listed": m.listed,
        "verified": m.verified,
        "instances_ever": insts,
        "volumes": vols,
    }

    if insts == 0 and vols == 0:
        audit(
            db,
            actor,
            "machine.delete",
            target_type="machine",
            target_id=m.id,
            reason=reason,
            before=before,
            detail="row had no history; deleted",
        )
        db.delete(m)
        db.commit()
        return {"success": True, "machine": machine_id, "action": "deleted"}

    from ..models import new_key

    m.listed = False
    m.verified = False
    m.machine_key = new_key("mk")  # the old agent can no longer report as this
    audit(
        db,
        actor,
        "machine.retire",
        target_type="machine",
        target_id=m.id,
        reason=reason,
        before=before,
        after={"listed": False, "verified": False, "machine_key": "rotated"},
        detail=f"row kept: {insts} instance(s) and {vols} volume(s) reference it",
    )
    db.commit()
    return {
        "success": True,
        "machine": machine_id,
        "action": "neutralised",
        "why": f"{insts} instance(s) and {vols} volume(s) still reference this row",
    }


# ========================================================== tenants & money ==
@router.get("/stats/")
def stats(actor: User = Depends(admin), db: Session = Depends(get_db)):
    return admin_ops.platform_stats(db)


@router.get("/users/")
def list_users(
    q: str | None = Query(None, description="substring match on email"),
    limit: int = Query(200, le=1000),
    actor: User = Depends(admin),
    db: Session = Depends(get_db),
):
    """Every account, with balances but never credentials."""
    query = db.query(User)
    if q:
        query = query.filter(User.email.ilike(f"%{q}%"))
    out = []
    for u in query.order_by(User.id).limit(limit).all():
        live = (
            db.query(Instance)
            .filter(Instance.renter_id == u.id, Instance.destroyed_at.is_(None))
            .count()
        )
        out.append(
            {
                "id": u.id,
                "email": u.email,
                "is_host": u.is_host,
                "credit": _f(u.credit),
                "earnings": _f(u.earnings),
                "live_instances": live,
                # No api_key. See the module docstring.
            }
        )
    return {"users": out, "count": len(out)}


@router.get("/users/{user_id}/")
def user_detail(
    user_id: int, actor: User = Depends(admin), db: Session = Depends(get_db)
):
    u = _user(db, user_id)
    detail = admin_ops.user_detail(db, u)
    recent = (
        db.query(Ledger)
        .filter(Ledger.user_id == u.id)
        .order_by(Ledger.id.desc())
        .limit(50)
        .all()
    )
    detail["recent_ledger"] = [
        {
            "id": e.id,
            "ts": e.ts.isoformat() if e.ts else None,
            "instance_id": e.instance_id,
            "party": e.party,
            "kind": e.kind,
            "amount": _f(e.amount),
            "note": e.note,
        }
        for e in recent
    ]
    return detail


class CreditIn(BaseModel):
    amount: str = Field(description="signed USD, as a decimal string")
    reason: str | None = None


@router.post("/users/{user_id}/credit/")
def adjust_credit(
    user_id: int,
    body: CreditIn,
    actor: User = Depends(admin_write),
    db: Session = Depends(get_db),
):
    """Move a tenant's balance, with a ledger row to match.

    Taken as a decimal string rather than a float: this is money, and JSON
    floats cannot represent it exactly. The adjustment is posted to the ledger
    as `kind="adjust"` so it shows up in reconciliation but is not counted as
    revenue — a goodwill credit is not a sale.
    """
    reason = require_reason(body.reason, "adjusting credit")
    try:
        amount = billing.q(Decimal(str(body.amount)))
    except (InvalidOperation, ValueError):
        raise HTTPException(400, f"{body.amount!r} is not a decimal amount")
    if amount == 0:
        raise HTTPException(400, "an adjustment of zero would change nothing")

    u = _user(db, user_id)
    before = _f(u.credit)
    after = billing.q(Decimal(u.credit) + amount)
    if after < 0:
        raise HTTPException(
            400,
            f"that would take {u.email} to {after}; credit cannot go negative, "
            "because a negative balance is an unbilled debt with no way to collect",
        )

    u.credit = after
    db.add(
        Ledger(
            user_id=u.id,
            instance_id=None,
            party="renter",
            kind="adjust",
            amount=amount,
            note=f"admin adjustment by {actor.email}: {reason}",
        )
    )
    audit(
        db,
        actor,
        "user.credit",
        target_type="user",
        target_id=u.id,
        reason=reason,
        before={"credit": before},
        after={"credit": float(after), "amount": float(amount)},
    )
    db.commit()
    return {
        "success": True,
        "user": u.email,
        "before": before,
        "after": float(after),
        "amount": float(amount),
    }


@router.get("/ledger/integrity/")
def ledger_integrity(actor: User = Depends(admin), db: Session = Depends(get_db)):
    """Prove the books still balance, against live data rather than fixtures."""
    return admin_ops.ledger_integrity(db)


# ======================================================= instances & abuse ==
@router.get("/instances/")
def list_instances(
    include_destroyed: bool = Query(False),
    limit: int = Query(200, le=1000),
    actor: User = Depends(admin),
    db: Session = Depends(get_db),
):
    q = db.query(Instance)
    if not include_destroyed:
        q = q.filter(Instance.destroyed_at.is_(None))
    out = []
    for i in q.order_by(Instance.id.desc()).limit(limit).all():
        renter = db.get(User, i.renter_id)
        m = db.get(Machine, i.machine_id)
        out.append(
            {
                "id": i.id,
                "renter": renter.email if renter else None,
                "renter_id": i.renter_id,
                "machine_id": i.machine_id,
                "hostname": m.hostname if m else None,
                "gpu_name": m.gpu_name if m else None,
                "num_gpus": i.num_gpus,
                "image": i.image,
                "label": i.label,
                "status": i.actual_status,
                "intended": i.intended_status,
                "is_bid": i.is_bid,
                "preempted": i.preempted,
                "dph": _f(i.dph_locked),
                "spent": _f(i.cost_compute) + _f(i.cost_storage) + _f(i.cost_bandwidth),
                "created_at": i.created_at.isoformat() if i.created_at else None,
                "destroyed_at": i.destroyed_at.isoformat() if i.destroyed_at else None,
                # Deliberately absent: ssh_keys. They are the renter's, and an
                # operator listing instances has no use for them.
            }
        )
    return {"instances": out, "count": len(out)}


@router.get("/idle/")
def idle(
    idle_for_seconds: int = Query(admin_ops.IDLE_FOR_SECONDS),
    actor: User = Depends(admin),
    db: Session = Depends(get_db),
):
    """Rentals whose GPU has been doing nothing long enough to mean it.

    `known_idle` requires measured, continuous idleness — any GPU activity
    resets the clock, so a twenty-minute install never qualifies. An instance
    with no reading is listed but never accused: "we cannot see it working" and
    "it is not working" are different claims and the API keeps them apart.
    """
    rows = admin_ops.idle_burn(db, idle_for_seconds)
    return {
        "instances": rows,
        "count": len(rows),
        "known_idle": sum(1 for r in rows if r["known_idle"]),
        "no_telemetry": sum(1 for r in rows if r["gpu_util_pct"] is None),
        "wasted_total": round(sum(r["wasted"] or 0 for r in rows), 6),
        "threshold_pct": admin_ops.IDLE_GPU_PERCENT,
        "idle_for_seconds": idle_for_seconds,
    }


@router.get("/orphans/")
def orphans(actor: User = Depends(admin), db: Session = Depends(get_db)):
    """Contracts billing with no live host behind them."""
    rows = admin_ops.orphans(db)
    return {"instances": rows, "count": len(rows)}


@router.get("/instances/{instance_id}/settlement/")
def settlement(
    instance_id: int, actor: User = Depends(admin), db: Session = Depends(get_db)
):
    """What destroying this instance would cost and lose. Changes nothing."""
    return admin_ops.settlement_preview(db, _instance(db, instance_id))


@router.delete("/instances/{instance_id}/")
def force_destroy(
    instance_id: int,
    reason: str | None = Body(None, embed=True),
    confirm: bool = Body(False, embed=True),
    actor: User = Depends(admin_write),
    db: Session = Depends(get_db),
):
    """Destroy someone else's rental.

    Two-step by construction: without `confirm`, this returns the settlement
    preview and a 409 rather than acting. An operator cannot destroy a rental
    without having been shown whose it is, what it was running, and what the
    renter gets back — which is exactly the check that was missing the day a
    running instance was destroyed on the strength of an `nvidia-smi` reading.
    """
    reason = require_reason(reason, "destroying someone else's instance")
    inst = _instance(db, instance_id)
    if inst.destroyed_at is not None:
        raise HTTPException(409, "instance is already destroyed")

    preview = admin_ops.settlement_preview(db, inst)
    if not confirm:
        raise HTTPException(
            409,
            {
                "confirmation_required": True,
                "settlement": preview,
                "message": (
                    "this destroys another account's rental; re-send with "
                    "confirm=true if the settlement above is what you intend"
                ),
            },
        )

    # Settle the final partial second before releasing the contract, so the
    # renter is billed for exactly what they used and not a tick more.
    billing.meter_instance(db, inst)

    # Escrow returns to the RENTER. Nothing about an admin performing the
    # destroy makes the refund theirs.
    renter = db.get(User, inst.renter_id)
    refund = Decimal(inst.reserved_balance or 0)
    if refund > 0 and renter is not None:
        renter.credit = billing.q(Decimal(renter.credit) + refund)
        inst.reserved_balance = Decimal(0)

    inst.intended_status = "destroyed"
    inst.destroyed_at = _now()
    inst.actual_status = None
    inst.status_msg = f"destroyed by operator {actor.email}: {reason}"

    audit(
        db,
        actor,
        "instance.destroy",
        target_type="instance",
        target_id=inst.id,
        reason=reason,
        before=preview,
        after={"refunded": float(refund), "renter": preview["renter"]},
    )
    db.flush()
    # Freeing capacity may let a preempted bid back in.
    scheduler.rebalance(db, db.get(Machine, inst.machine_id))
    db.commit()
    return {
        "success": True,
        "destroyed": inst.id,
        "refunded_to_renter": float(refund),
        "settlement": preview,
    }


class StopIn(BaseModel):
    reason: str | None = None


@router.post("/instances/{instance_id}/stop/")
def force_stop(
    instance_id: int,
    body: StopIn,
    actor: User = Depends(admin_write),
    db: Session = Depends(get_db),
):
    """Stop a rental without destroying it.

    The proportionate response to a runaway or abusive workload: compute stops
    billing immediately, the disk and its contents survive, and the renter can
    restart or copy their work off. Reach for this before force-destroy.
    """
    reason = require_reason(body.reason, "stopping someone else's instance")
    inst = _instance(db, instance_id)
    if inst.destroyed_at is not None:
        raise HTTPException(409, "instance is destroyed")
    if inst.intended_status == "stopped":
        raise HTTPException(409, "instance is already stopped")

    billing.meter_instance(db, inst)
    before = {"intended_status": inst.intended_status, "status": inst.actual_status}
    inst.intended_status = "stopped"
    inst.status_msg = f"stopped by operator {actor.email}: {reason}"
    audit(
        db,
        actor,
        "instance.stop",
        target_type="instance",
        target_id=inst.id,
        reason=reason,
        before=before,
        after={"intended_status": "stopped"},
    )
    db.commit()
    return {"success": True, "stopped": inst.id, "note": "disk and data are intact"}
