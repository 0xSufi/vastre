"""The operational questions, as functions.

Each of these was answered by hand with psql at least once while building this
product. That is the test of whether a query belongs here: not "would an admin
panel usually have this" but "did someone actually need it and have to go
digging".

Kept out of the route layer so they can be tested against a session directly.
"""
import datetime as dt
from decimal import Decimal

from sqlalchemy import func

from .models import Instance, Ledger, Machine, User, Volume

# A rental is suspicious once it has been running long enough to have started
# doing something. Below this, low utilisation just means "still installing" —
# which is exactly the mistake that nearly cost a real proof run its GPU.
IDLE_GRACE_SECONDS = 15 * 60
IDLE_GPU_PERCENT = 5.0
# Heartbeats are ~10s apart. A utilisation reading older than this describes
# the past, so it is discarded rather than believed.
STALE_SAMPLE_SECONDS = 60


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _aware(t):
    if t is not None and t.tzinfo is None:
        return t.replace(tzinfo=dt.timezone.utc)
    return t


def _age(t) -> float | None:
    t = _aware(t)
    return None if t is None else (_now() - t).total_seconds()


def _f(x) -> float:
    return float(Decimal(x or 0))


def _ago(seconds: float | None) -> str:
    """A duration a person can read at a glance.

    "no heartbeat for 143565s" is technically the same fact as "no heartbeat
    for 40 hours" and useless at the speed this page is read.
    """
    if seconds is None:
        return "ever"
    s = int(seconds)
    if s < 120:
        return f"{s}s"
    if s < 5400:
        return f"{s // 60}m"
    if s < 172800:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


# ------------------------------------------------------ why is it not listed --
def market_gate(db, machine: Machine) -> dict:
    """Why this machine is or is not sellable, naming the failing check.

    'Not on the market' has five different causes with five different fixes,
    and the console previously showed none of them.
    """
    from .verification import unmet_requirements

    reasons = []
    if not machine.online:
        age = _age(machine.last_heartbeat)
        reasons.append(
            f"offline: no heartbeat for {_ago(age)}"
            if age is not None
            else "offline: never sent a heartbeat"
        )
    if not machine.verified:
        unmet = unmet_requirements(machine)
        reasons.append("unverified: " + ("; ".join(unmet) if unmet else "unknown"))
    if not machine.listed:
        reasons.append("unlisted: the host has not published a price")
    if machine.gpus_available() <= 0 and machine.num_gpus:
        reasons.append(
            f"no spare capacity: {machine.gpus_rented()}/{machine.num_gpus} GPUs rented"
        )
    if not machine.gpu_passthrough:
        reasons.append(
            f"passthrough broken: {machine.passthrough_msg or 'docker cannot reach the GPU'}"
        )
    return {"sellable": not reasons, "blocked_by": reasons}


# -------------------------------------------------------------- idle burn --
def idle_burn(db, grace_seconds: int = IDLE_GRACE_SECONDS) -> list[dict]:
    """Instances billing while their GPU does nothing.

    The meter charges a sleeping GPU exactly like a saturated one, so nothing
    else in the system surfaces this.

    Three states, and the distinction between them is the whole point:

      known_idle   the agent sampled recently and the GPU is at zero
      unknown      no sample, or one too old to stand for the present
      working      the agent sampled recently and saw load

    Absence of telemetry is never idleness. An older agent, a host without
    nvidia-smi, and a genuinely sleeping GPU all report nothing, and only one
    of them is doing something wrong.
    """
    rows = []
    live = (
        db.query(Instance)
        .filter(Instance.destroyed_at.is_(None), Instance.actual_status == "running")
        .all()
    )
    for inst in live:
        running_for = _age(inst.started_at)
        if running_for is None or running_for < grace_seconds:
            continue  # still booting or installing; not yet judgeable

        util = getattr(inst, "gpu_util_pct", None)
        mem_mb = getattr(inst, "gpu_mem_mb", None)
        sample_age = _age(getattr(inst, "util_at", None))
        # A reading has to be recent to describe the present. Heartbeats are
        # ~10s apart, so a minute of silence means the agent stopped sampling.
        stale = sample_age is None or sample_age > STALE_SAMPLE_SECONDS
        if stale:
            util = None

        machine = db.get(Machine, inst.machine_id)
        renter = db.get(User, inst.renter_id)
        rows.append(
            {
                "instance_id": inst.id,
                "renter": renter.email if renter else None,
                "machine_id": inst.machine_id,
                "gpu_name": machine.gpu_name if machine else None,
                "hostname": machine.hostname if machine else None,
                "label": inst.label,
                "image": inst.image,
                "running_seconds": int(running_for),
                "gpu_util_pct": util,
                "gpu_mem_mb": None if stale else mem_mb,
                "sample_age_seconds": None if sample_age is None else int(sample_age),
                "known_idle": util is not None and util <= IDLE_GPU_PERCENT,
                # A process holding GPU memory at 0% util is paused or blocked,
                # not absent. Worth telling apart from an empty GPU when
                # deciding whether to contact the renter or just stop it.
                "holds_gpu_memory": bool(mem_mb) and not stale,
                "dph": _f(inst.dph_locked),
                "spent": _f(inst.cost_compute) + _f(inst.cost_storage),
                # What an hour of continued idleness would cost, if it is
                # idle. Deliberately not "money already wasted": a single
                # sample says the GPU is quiet now, not that it has been quiet
                # since it started, and multiplying the whole uptime by the
                # rate would present a guess as a measurement.
                "cost_per_idle_hour": _f(inst.dph_locked),
            }
        )
    # Worst offenders first: known-idle before unknown, and among those the
    # expensive ones, since that is where an operator's attention is worth most.
    rows.sort(key=lambda r: (r["known_idle"], r["cost_per_idle_hour"]), reverse=True)
    return rows


# How long a rental may sit unacknowledged before it counts as stuck. Long
# enough to cover a cold multi-gigabyte image pull, which is normal and not a
# fault; short enough that a renter is not billing storage for an hour against
# a container that was never created.
UNACKNOWLEDGED_GRACE_SECONDS = 10 * 60


def orphans(db) -> list[dict]:
    """Contracts billing with nothing behind them.

    Four ways a rental ends up costing money with no container to show for it,
    ordered by how badly the renter is being treated. The first is the worst
    and was the one initially missed: an instance the host never acknowledged
    at all has `actual_status` of NULL, which matched none of the named states.
    """
    out = []
    for inst in db.query(Instance).filter(Instance.destroyed_at.is_(None)).all():
        machine = db.get(Machine, inst.machine_id)
        if machine is None:
            out.append(
                {
                    "instance_id": inst.id,
                    "machine_id": inst.machine_id,
                    "hostname": None,
                    "why": "the machine row this contract points at is gone",
                    "status": inst.actual_status,
                    "severity": "critical",
                    "spent": _f(inst.cost_compute) + _f(inst.cost_storage),
                }
            )
            continue

        age = _age(inst.created_at) or 0
        row = {
            "instance_id": inst.id,
            "machine_id": machine.id,
            "hostname": machine.hostname,
            "status": inst.actual_status,
            "age_seconds": int(age),
            "spent": _f(inst.cost_compute) + _f(inst.cost_storage),
        }

        if inst.actual_status is None and inst.intended_status == "running":
            # Never picked up. Before the grace period this is an image pull,
            # which is legitimate; after it, the host is not coming.
            if age > UNACKNOWLEDGED_GRACE_SECONDS:
                out.append({**row, "severity": "critical",
                            "why": "the host never acknowledged this rental, "
                                   "and it has been billing storage since"})
            elif not machine.online:
                out.append({**row, "severity": "watch",
                            "why": "being created; the host has gone quiet, "
                                   "which a long image pull also looks like"})
        elif not machine.online and inst.actual_status in ("running", "loading"):
            out.append({**row, "severity": "critical",
                        "why": "host offline but the contract still bills storage"})
        elif inst.actual_status in ("unknown", "exited") and inst.bills_storage:
            out.append({**row, "severity": "warn",
                        "why": f"status {inst.actual_status}, still accruing storage"})

    rank = {"critical": 0, "warn": 1, "watch": 2}
    out.sort(key=lambda r: (rank.get(r["severity"], 9), -r["spent"]))
    return out


# ----------------------------------------------------------------- ghosts --
def ghost_machines(db, stale_seconds: int = 3600) -> list[dict]:
    """Duplicate rows for one physical box.

    A wiped agent state dir used to mint a fresh machine row every time; at one
    point there were 34 rows for 4 machines and the live ones were buried.
    Grouped by (host account, hostname) because two different hosts may legally
    run boxes with the same name.
    """
    groups: dict[tuple, list[Machine]] = {}
    for m in db.query(Machine).all():
        groups.setdefault((m.host_id, m.hostname or f"<unnamed {m.id}>"), []).append(m)

    out = []
    for (host_id, hostname), rows in groups.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda m: (_aware(m.last_heartbeat) or dt.datetime.min.replace(
            tzinfo=dt.timezone.utc)), reverse=True)
        live = rows[0]
        out.append(
            {
                "host_id": host_id,
                "hostname": hostname,
                "count": len(rows),
                "keep": live.id,
                "duplicates": [
                    {
                        "machine_id": m.id,
                        "last_seen_seconds": (
                            None if _age(m.last_heartbeat) is None
                            else int(_age(m.last_heartbeat))
                        ),
                        "online": m.online,
                        "listed": m.listed,
                        "gpus_rented": m.gpus_rented(),
                        # Only a row nothing depends on can be retired safely.
                        "retirable": (
                            m.id != live.id
                            and m.gpus_rented() == 0
                            and (_age(m.last_heartbeat) or 1e9) > stale_seconds
                        ),
                    }
                    for m in rows
                ],
            }
        )
    out.sort(key=lambda g: g["count"], reverse=True)
    return out


# ------------------------------------------------------------------ money --
# Ledger kinds that move a balance without being a sale. A top-up is money
# arriving; an operator adjustment is a correction or a goodwill credit.
# Counting either as revenue would overstate what the platform actually sold.
NOT_REVENUE = ("topup", "adjust")


def ledger_integrity(db) -> dict:
    """Does every instance's ledger still sum to zero?

    The product's central claim. Asserting it in a test proves it for fixtures;
    asserting it here proves it for whatever actually happened in production.

    Summed in the database rather than in Python. This ledger passed a million
    rows during ordinary use, and pulling them all back to add them up took the
    request past a minute — the check that proves the books are sound must not
    be the thing that takes the site down. Postgres sums NUMERIC exactly, so
    nothing is given up by moving the arithmetic there.
    """
    rows = (
        db.query(Ledger.instance_id, func.sum(Ledger.amount).label("total"))
        .filter(Ledger.instance_id.isnot(None))
        .group_by(Ledger.instance_id)
        .all()
    )
    bad = {r.instance_id: float(r.total) for r in rows if Decimal(r.total or 0) != 0}
    return {
        "instances_checked": len(rows),
        "balanced": not bad,
        "imbalanced": bad,
    }


def _ledger_totals(db, user_id: int | None = None) -> dict[tuple[str, str], Decimal]:
    """Sum the ledger grouped by (party, kind), in the database.

    One row per group instead of one row per entry. Every caller here wants
    totals, and this ledger is large enough that the difference is the
    difference between a working page and a timeout.
    """
    q = db.query(Ledger.party, Ledger.kind, func.sum(Ledger.amount).label("total"))
    if user_id is not None:
        q = q.filter(Ledger.user_id == user_id)
    return {(r.party, r.kind): Decimal(r.total or 0) for r in q.group_by(Ledger.party, Ledger.kind)}


def platform_stats(db) -> dict:
    """GMV, take and burn rate across every tenant."""
    totals = _ledger_totals(db)
    gmv = -sum(
        (v for (party, kind), v in totals.items()
         if party == "renter" and kind not in NOT_REVENUE),
        Decimal(0),
    )
    take = sum(
        (v for (party, _), v in totals.items() if party == "platform"), Decimal(0)
    )

    live = (
        db.query(Instance)
        .filter(Instance.destroyed_at.is_(None), Instance.actual_status == "running")
        .all()
    )
    burn = sum(Decimal(i.dph_locked or 0) for i in live)

    machines = db.query(Machine).all()
    online = [m for m in machines if m.online]
    return {
        "gmv": float(round(gmv, 8)),
        "platform_take": float(round(take, 8)),
        "take_pct": float(round(take / gmv * 100, 2)) if gmv > 0 else 0.0,
        "active_rentals": len(live),
        "burn_rate_hourly": float(round(burn, 8)),
        "machines_total": len(machines),
        "machines_online": len(online),
        "gpus_online": sum(m.num_gpus or 0 for m in online),
        "gpus_rented": sum(m.gpus_rented() for m in online),
        "users": db.query(User).count(),
        "volumes": db.query(Volume).filter(Volume.deleted_at.is_(None)).count(),
    }


def user_detail(db, user: User) -> dict:
    """Everything about one tenant, including whether their books balance."""
    live = (
        db.query(Instance)
        .filter(Instance.renter_id == user.id, Instance.destroyed_at.is_(None))
        .all()
    )
    totals = _ledger_totals(db, user.id)
    spent = -sum(
        (v for (party, kind), v in totals.items()
         if party == "renter" and kind not in NOT_REVENUE),
        Decimal(0),
    )
    topped = sum((v for (_, kind), v in totals.items() if kind == "topup"), Decimal(0))
    adjusted = sum((v for (_, kind), v in totals.items() if kind == "adjust"), Decimal(0))
    earned = sum((v for (party, _), v in totals.items() if party == "host"), Decimal(0))
    return {
        "id": user.id,
        "email": user.email,
        "is_host": user.is_host,
        "credit": _f(user.credit),
        "earnings": _f(user.earnings),
        "lifetime_spend": float(round(spent, 8)),
        "lifetime_topups": float(round(topped, 8)),
        "lifetime_adjustments": float(round(adjusted, 8)),
        "lifetime_earned": float(round(earned, 8)),
        "burn_rate_hourly": float(
            round(sum(Decimal(i.dph_locked or 0) for i in live
                      if i.actual_status == "running"), 8)
        ),
        "live_instances": len(live),
        "machines_hosted": db.query(Machine).filter(Machine.host_id == user.id).count(),
        # Credit should equal what went in minus what went out. Showing the
        # arithmetic beats asserting it.
        "credit_reconciles": abs(
            Decimal(user.credit) - (topped + adjusted - spent)
        ) < Decimal("0.00000001"),
    }


def settlement_preview(db, inst: Instance) -> dict:
    """What destroying this instance would cost and lose.

    Shown before any force-destroy. The one time an instance was destroyed on a
    glance at nvidia-smi, it turned out to belong to someone else — a preview
    makes an operator look at what they are about to remove.
    """
    machine = db.get(Machine, inst.machine_id)
    renter = db.get(User, inst.renter_id)
    return {
        "instance_id": inst.id,
        "renter": renter.email if renter else None,
        "machine": f"{machine.gpu_name} on {machine.hostname}" if machine else None,
        "status": inst.actual_status,
        "running_seconds": int(_age(inst.started_at) or 0),
        "label": inst.label,
        "image": inst.image,
        "spent_so_far": _f(inst.cost_compute) + _f(inst.cost_storage) + _f(inst.cost_bandwidth),
        "reserved_refund": _f(inst.reserved_balance),
        "container_data_lost": inst.volume_id is None,
        "volume_kept": inst.volume_id,
        "frees_gpus": inst.num_gpus,
    }
