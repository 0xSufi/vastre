"""Reserved contracts: pre-pay for a term, get a discount, refund the rest."""
import datetime as dt
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import billing  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import Instance, Ledger, Machine, User  # noqa: E402
from app.routes.client import discount_for  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


@pytest.fixture()
def env():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    host = User(email="h@x", is_host=True, credit=0, earnings=0)
    renter = User(email="r@x", credit=Decimal("500"))
    db.add_all([host, renter])
    db.flush()
    m = Machine(host_id=host.id, gpu_name="RTX 4090", num_gpus=1, dph_base=Decimal("1.00"))
    db.add(m)
    db.flush()
    now = dt.datetime.now(dt.timezone.utc)
    inst = Instance(
        renter_id=renter.id, machine_id=m.id, num_gpus=1, image="x",
        dph_locked=Decimal("1.00"), storage_cost_locked=Decimal(0),
        actual_status="running", started_at=now, last_billed_at=now,
    )
    db.add(inst)
    db.flush()
    return db, inst, renter, host


# ---------------------------------------------------------------- discount --
@pytest.mark.parametrize(
    "days,expected", [(1, 0.0), (6, 0.0), (7, 0.10), (29, 0.10), (30, 0.25), (89, 0.25), (90, 0.50), (365, 0.50)]
)
def test_discount_tiers(days, expected):
    assert discount_for(days) == expected


def test_discount_never_exceeds_half_price():
    assert max(discount_for(d) for d in range(1, 1000)) == 0.50


# ----------------------------------------------------------------- escrow --
def reserve(db, inst, renter, days=30):
    """Mirror of the endpoint's arithmetic, without the HTTP layer."""
    rate = Decimal(str(discount_for(days)))
    owed = billing.q(Decimal(inst.dph_locked) * Decimal(days) * 24 * (Decimal(1) - rate))
    renter.credit = billing.q(Decimal(renter.credit) - owed)
    inst.reserved_balance = billing.q(Decimal(inst.reserved_balance) + owed)
    inst.reserved_discount = float(rate)
    inst.reserved_until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days)
    inst.dph_locked = billing.q(Decimal(inst.dph_locked) * (Decimal(1) - rate))
    db.flush()
    return owed


def test_prepay_costs_the_discounted_amount(env):
    db, inst, renter, host = env
    owed = reserve(db, inst, renter, days=30)
    # 30 days at $1.00/hr is $720 full price; 25% off is $540.
    assert owed == Decimal("540.00000000")
    assert Decimal(inst.dph_locked) == Decimal("0.75000000")


def test_prepay_leaves_the_spendable_balance(env):
    db, inst, renter, host = env
    reserve(db, inst, renter, days=7)
    assert Decimal(renter.credit) == Decimal("500") - Decimal(inst.reserved_balance)


def test_escrow_is_not_revenue_yet(env):
    """Pre-paying must not credit the host: the money is still the renter's."""
    db, inst, renter, host = env
    reserve(db, inst, renter, days=30)
    assert Decimal(host.earnings) == 0
    assert db.query(Ledger).count() == 0


def test_metering_draws_from_escrow_before_credit(env):
    db, inst, renter, host = env
    reserve(db, inst, renter, days=30)
    escrow_before = Decimal(inst.reserved_balance)
    credit_before = Decimal(renter.credit)

    billing.meter_instance(db, inst, now=inst.last_billed_at + dt.timedelta(seconds=3600))

    assert Decimal(inst.reserved_balance) < escrow_before, "escrow should be spent"
    assert Decimal(renter.credit) == credit_before, "credit must be untouched"


def test_metering_a_reserved_contract_still_balances(env):
    db, inst, renter, host = env
    reserve(db, inst, renter, days=30)
    billing.meter_instance(db, inst, now=inst.last_billed_at + dt.timedelta(seconds=3600))
    db.flush()
    rows = db.query(Ledger).filter(Ledger.instance_id == inst.id).all()
    assert sum(Decimal(r.amount) for r in rows) == Decimal(0)


def test_host_earns_at_the_discounted_rate(env):
    """The discount comes out of everyone's share, not the platform's alone."""
    db, inst, renter, host = env
    reserve(db, inst, renter, days=30)
    billing.meter_instance(db, inst, now=inst.last_billed_at + dt.timedelta(seconds=3600))
    # One hour at the discounted $0.75, of which the host keeps 80%.
    assert Decimal(host.earnings) == Decimal("0.60000000")


def test_falls_back_to_credit_once_escrow_runs_out(env):
    """An exhausted reservation degrades to on-demand, it does not just stop."""
    db, inst, renter, host = env
    reserve(db, inst, renter, days=7)
    inst.reserved_balance = Decimal("0.10")  # nearly spent
    db.flush()
    credit_before = Decimal(renter.credit)
    billing.meter_instance(db, inst, now=inst.last_billed_at + dt.timedelta(seconds=3600))
    assert Decimal(inst.reserved_balance) == 0
    assert Decimal(renter.credit) < credit_before


def test_unused_escrow_is_fully_refundable(env):
    db, inst, renter, host = env
    owed = reserve(db, inst, renter, days=30)
    billing.meter_instance(db, inst, now=inst.last_billed_at + dt.timedelta(seconds=3600))
    spent = owed - Decimal(inst.reserved_balance)

    refund = Decimal(inst.reserved_balance)
    renter.credit = billing.q(Decimal(renter.credit) + refund)
    inst.reserved_balance = Decimal(0)
    db.flush()

    # Everything not consumed comes back, so the renter is out exactly what ran.
    assert Decimal(renter.credit) == Decimal("500") - spent


def test_is_reserved_expires_with_the_term(env):
    db, inst, renter, host = env
    reserve(db, inst, renter, days=30)
    assert inst.is_reserved
    inst.reserved_until = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
    db.flush()
    assert not inst.is_reserved
