"""Capacity allocation and preemption.

A machine's GPUs are claimed by contracts of two kinds. On-demand rentals are a
promise: once made, the renter owns that capacity until they release it.
Interruptible rentals are an auction: they run only while nobody outbids them
and no on-demand renter wants the hardware.

`rebalance` is the single place that decides who runs. Everything that can
change the answer — a new rental, a destroy, a bid change, a machine growing or
shrinking — calls it, so there is exactly one implementation of the priority
rule rather than one per call site.
"""
import datetime as dt
from decimal import Decimal

from .models import Instance, Machine


def _now():
    return dt.datetime.now(dt.timezone.utc)


def claimants(db, machine: Machine) -> list[Instance]:
    """Live contracts on this machine, best claim first.

    Queried rather than read off `machine.instances`: that collection is cached
    by the session and will not include a row added in the current transaction,
    which silently makes a brand-new rental invisible to the very rebalance it
    triggered.
    """
    live = (
        db.query(Instance)
        .filter(Instance.machine_id == machine.id, Instance.destroyed_at.is_(None))
        .all()
    )
    return sorted(live, key=lambda i: i.priority, reverse=True)


def rebalance(db, machine: Machine) -> dict:
    """Decide which contracts hold this machine's GPUs.

    Walks claims in priority order, granting capacity while it lasts. Anything
    that no longer fits is preempted; anything preempted that now fits is
    resumed. Returns what changed, for logging and tests.
    """
    total = machine.num_gpus or 0
    used = 0
    preempted, resumed = [], []

    for inst in claimants(db, machine):
        wants = inst.num_gpus or 0

        if not inst.is_bid:
            # On-demand always keeps its allocation, even while stopped: the
            # contract sold exclusivity, not best-effort.
            used += wants
            continue

        if used + wants <= total:
            used += wants
            if inst.preempted:
                inst.preempted = False
                inst.intended_status = "running"
                inst.start_requested_at = _now()
                inst.status_msg = "resumed: capacity available again"
                resumed.append(inst.id)
        else:
            if not inst.preempted:
                inst.preempted = True
                inst.intended_status = "stopped"
                inst.status_msg = (
                    "preempted: outbid or capacity taken by an on-demand rental. "
                    "Data is preserved and the instance resumes automatically."
                )
                preempted.append(inst.id)

    if preempted or resumed:
        db.flush()
    return {"preempted": preempted, "resumed": resumed, "gpus_used": used, "gpus_total": total}


def can_admit(db, machine: Machine, num_gpus: int, is_bid: bool, bid_price: Decimal) -> bool:
    """Would a new contract of this shape find room, possibly by preempting?

    On-demand can displace any interruptible rental. A bid can only displace
    interruptible rentals priced strictly below it.
    """
    total = machine.num_gpus or 0
    if num_gpus > total:
        return False

    protected = 0
    for inst in claimants(db, machine):
        if not inst.holds_capacity:
            continue
        if not inst.is_bid:
            protected += inst.num_gpus or 0
        elif is_bid and Decimal(inst.bid_price or 0) >= Decimal(bid_price or 0):
            # An equal or higher existing bid is not displaced by this one.
            protected += inst.num_gpus or 0
        elif not is_bid:
            continue  # on-demand displaces any bid
    return num_gpus <= total - protected


def free_gpu_indices(db, machine: Machine, n: int) -> list[int]:
    """Pick GPU indices for a new contract, reusing those a preempted one left."""
    taken = {
        idx
        for other in claimants(db, machine)
        if other.holds_capacity
        for idx in (other.gpu_idxs or [])
    }
    return [i for i in range(machine.num_gpus or 0) if i not in taken][:n]


def rebalance_all(db) -> list[dict]:
    """Sweep every machine. Used by the background loop after billing changes."""
    out = []
    for machine in db.query(Machine).all():
        result = rebalance(db, machine)
        if result["preempted"] or result["resumed"]:
            result["machine_id"] = machine.id
            out.append(result)
    if out:
        db.commit()
    return out
