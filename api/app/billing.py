"""Per-second metering.

Every tick, each live instance accrues:
  compute   = dph_locked * elapsed_hours          (only while actually running)
  storage   = storage_cost * disk_gb * elapsed/730h  (while the instance exists)
  bandwidth = per-TB rates against agent-reported byte counters

Each charge is written as three ledger rows that sum to exactly zero: the renter
is debited, the host is credited its share, and the platform keeps the take. The
demo asserts that sum, so the split must be exact rather than merely close.
"""
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from .models import Instance, Ledger, Machine, User, Volume

TAKE_RATE = Decimal("0.20")  # platform commission on host earnings
CENT = Decimal("0.01")
PREC = Decimal("0.00000001")  # 8dp, the ledger's storage precision
HOURS_PER_MONTH = Decimal(730)
BYTES_PER_TB = Decimal(10) ** 12


def q(x: Decimal) -> Decimal:
    return Decimal(x).quantize(PREC, rounding=ROUND_HALF_UP)


def to_cents(x) -> Decimal:
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _aware(t):
    if t is not None and t.tzinfo is None:
        return t.replace(tzinfo=dt.timezone.utc)
    return t


def post_charge(db, inst: Instance, kind: str, amount: Decimal, note: str = "") -> Decimal:
    """Write the three-row split for a single charge. Returns the amount posted."""
    amount = q(amount)
    if amount <= 0:
        return Decimal(0)

    host_share = q(amount * (Decimal(1) - TAKE_RATE))
    platform_share = amount - host_share  # exact remainder, never re-rounded

    machine = db.get(Machine, inst.machine_id)
    db.add_all(
        [
            Ledger(
                user_id=inst.renter_id,
                instance_id=inst.id,
                party="renter",
                kind=kind,
                amount=-amount,
                note=note,
            ),
            Ledger(
                user_id=machine.host_id,
                instance_id=inst.id,
                party="host",
                kind=kind,
                amount=host_share,
                note=note,
            ),
            Ledger(
                user_id=None,
                instance_id=inst.id,
                party="platform",
                kind=kind,
                amount=platform_share,
                note=note,
            ),
        ]
    )

    renter = db.get(User, inst.renter_id)
    host = db.get(User, machine.host_id)

    # Escrow is drawn down before account credit.
    from_reserve = min(Decimal(inst.reserved_balance or 0), amount)
    if from_reserve > 0:
        inst.reserved_balance = q(Decimal(inst.reserved_balance) - from_reserve)
    remainder = amount - from_reserve
    if remainder > 0:
        renter.credit = q(Decimal(renter.credit) - remainder)

    host.earnings = q(Decimal(host.earnings) + host_share)
    return amount


def meter_instance(db, inst: Instance, now=None) -> dict:
    """Accrue one interval of charges against a single instance."""
    now = now or _now()
    last = _aware(inst.last_billed_at) or _aware(inst.started_at) or _aware(inst.created_at)
    elapsed = Decimal(str(max(0.0, (now - last).total_seconds())))
    if elapsed <= 0:
        return {"compute": Decimal(0), "storage": Decimal(0), "bandwidth": Decimal(0)}

    hours = elapsed / Decimal(3600)
    renter = db.get(User, inst.renter_id)
    # A reserved contract spends its escrow first. Only once that is exhausted
    # does it fall back to the account balance, which is what makes an expired
    # reservation degrade to ordinary on-demand rather than simply stopping.
    reserve = Decimal(inst.reserved_balance or 0)
    budget = reserve + Decimal(renter.credit)

    charges = {}

    # --- compute: only while the container is actually running ---
    compute = q(Decimal(inst.dph_locked) * hours) if inst.bills_compute else Decimal(0)

    # --- storage: while the instance exists at all, running or stopped ---
    storage = (
        q(
            Decimal(inst.storage_cost_locked)
            * Decimal(str(inst.disk_gb))
            * (hours / HOURS_PER_MONTH)
        )
        if inst.bills_storage
        else Decimal(0)
    )

    # --- bandwidth: charged on the delta since the last billed high-water mark ---
    bandwidth = Decimal(0)
    d_up = max(Decimal(0), Decimal(inst.bytes_up or 0) - Decimal(inst.billed_bytes_up or 0))
    d_down = max(
        Decimal(0), Decimal(inst.bytes_down or 0) - Decimal(inst.billed_bytes_down or 0)
    )
    if d_up or d_down:
        bandwidth = q(
            (d_up / BYTES_PER_TB) * Decimal(inst.inet_up_cost_locked)
            + (d_down / BYTES_PER_TB) * Decimal(inst.inet_down_cost_locked)
        )

    # Never let a renter go negative: clip to the remaining balance, cheapest
    # component last, and flag the instance for shutdown.
    total = compute + storage + bandwidth
    if total > budget:
        scale = (budget / total) if total > 0 else Decimal(0)
        compute = q(compute * scale)
        storage = q(storage * scale)
        bandwidth = q(bandwidth * scale)
        inst.intended_status = "stopped"
        inst.status_msg = "stopped: prepaid credit exhausted"

    for kind, amount in (
        ("compute", compute),
        ("storage", storage),
        ("bandwidth", bandwidth),
    ):
        posted = post_charge(db, inst, kind, amount, note=f"{elapsed:.3f}s")
        charges[kind] = posted

    inst.cost_compute = q(Decimal(inst.cost_compute) + charges["compute"])
    inst.cost_storage = q(Decimal(inst.cost_storage) + charges["storage"])
    inst.cost_bandwidth = q(Decimal(inst.cost_bandwidth) + charges["bandwidth"])
    # Advance the billed high-water mark. If the charge was clipped because the
    # renter ran out of credit, the shortfall is written off rather than carried:
    # the instance is being stopped, and there is no balance left to collect from.
    inst.billed_bytes_up = inst.bytes_up or 0
    inst.billed_bytes_down = inst.bytes_down or 0
    inst.last_billed_at = now
    return charges


def meter_volume(db, vol: Volume, now=None) -> Decimal:
    """Bill a volume for the interval since it was last metered.

    Volumes are billed whether or not anything has them mounted — that is the
    point of paying for persistence. Unlike an instance there is nothing to stop
    when credit runs out, so the balance is allowed to clip to zero and the
    shortfall is written off rather than accruing a debt we cannot collect.
    """
    now = now or _now()
    last = _aware(vol.last_billed_at) or _aware(vol.created_at)
    elapsed = Decimal(str(max(0.0, (now - last).total_seconds())))
    if elapsed <= 0 or not vol.live:
        return Decimal(0)

    hours = elapsed / Decimal(3600)
    amount = q(
        Decimal(vol.storage_cost_locked)
        * Decimal(str(vol.size_gb))
        * (hours / HOURS_PER_MONTH)
    )

    owner = db.get(User, vol.owner_id)
    machine = db.get(Machine, vol.machine_id)
    budget = Decimal(owner.credit)
    if amount > budget:
        amount = q(budget)
    if amount <= 0:
        vol.last_billed_at = now
        return Decimal(0)

    host_share = q(amount * (Decimal(1) - TAKE_RATE))
    platform_share = amount - host_share
    db.add_all(
        [
            Ledger(user_id=owner.id, instance_id=None, party="renter",
                   kind="storage", amount=-amount, note=f"volume {vol.id}"),
            Ledger(user_id=machine.host_id, instance_id=None, party="host",
                   kind="storage", amount=host_share, note=f"volume {vol.id}"),
            Ledger(user_id=None, instance_id=None, party="platform",
                   kind="storage", amount=platform_share, note=f"volume {vol.id}"),
        ]
    )
    owner.credit = q(Decimal(owner.credit) - amount)
    host = db.get(User, machine.host_id)
    host.earnings = q(Decimal(host.earnings) + host_share)
    vol.cost_accrued = q(Decimal(vol.cost_accrued) + amount)
    vol.last_billed_at = now
    return amount


def meter_all(db, now=None) -> dict:
    """One metering sweep across every live instance."""
    now = now or _now()
    live = (
        db.query(Instance)
        .filter(Instance.destroyed_at.is_(None))
        .all()
    )
    totals = {"compute": Decimal(0), "storage": Decimal(0), "bandwidth": Decimal(0)}
    for inst in live:
        c = meter_instance(db, inst, now=now)
        for k in totals:
            totals[k] += c.get(k, Decimal(0))

    for vol in db.query(Volume).filter(Volume.deleted_at.is_(None)).all():
        totals["storage"] += meter_volume(db, vol, now=now)

    db.commit()
    return totals


def topup(db, user: User, amount: Decimal, note: str = "stripe test-mode top-up"):
    amount = q(Decimal(amount))
    user.credit = q(Decimal(user.credit) + amount)
    db.add(
        Ledger(
            user_id=user.id,
            instance_id=None,
            party="renter",
            kind="topup",
            amount=amount,
            note=note,
        )
    )
    return amount
