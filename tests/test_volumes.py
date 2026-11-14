"""Volumes: storage that outlives the instance that mounted it."""
import datetime as dt
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import billing  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import Ledger, Machine, User, Volume  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


@pytest.fixture()
def env():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    host = User(email="h@x", is_host=True, credit=0, earnings=0)
    owner = User(email="o@x", credit=Decimal("10"))
    db.add_all([host, owner])
    db.flush()
    machine = Machine(
        host_id=host.id, gpu_name="RTX 4090", num_gpus=1,
        storage_cost=Decimal("7.30"), disk_space_gb=500,
    )
    db.add(machine)
    db.flush()
    return db, machine, owner, host


def make_volume(db, machine, owner, size=100.0):
    now = dt.datetime.now(dt.timezone.utc)
    v = Volume(
        owner_id=owner.id, machine_id=machine.id, name="data", size_gb=size,
        storage_cost_locked=Decimal(machine.storage_cost), last_billed_at=now,
    )
    db.add(v)
    db.flush()
    return v


def test_volume_bills_independently_of_any_instance(env):
    """100 GB at $7.30/GB-month for one hour of a 730h month is $1.00."""
    db, m, owner, host = env
    v = make_volume(db, m, owner)
    later = v.last_billed_at + dt.timedelta(seconds=3600)
    amount = billing.meter_volume(db, v, now=later)
    assert amount == Decimal("1.00000000")
    assert Decimal(v.cost_accrued) == Decimal("1.00000000")


def test_volume_ledger_balances(env):
    db, m, owner, host = env
    v = make_volume(db, m, owner)
    billing.meter_volume(db, v, now=v.last_billed_at + dt.timedelta(seconds=3600))
    db.flush()
    rows = db.query(Ledger).filter(Ledger.note == f"volume {v.id}").all()
    assert len(rows) == 3
    assert sum(Decimal(r.amount) for r in rows) == Decimal(0)


def test_volume_take_rate_matches_compute(env):
    db, m, owner, host = env
    v = make_volume(db, m, owner)
    billing.meter_volume(db, v, now=v.last_billed_at + dt.timedelta(seconds=3600))
    db.flush()
    by = {}
    for r in db.query(Ledger).filter(Ledger.note == f"volume {v.id}").all():
        by[r.party] = by.get(r.party, Decimal(0)) + Decimal(r.amount)
    assert by["host"] == Decimal("0.80000000")
    assert by["platform"] == Decimal("0.20000000")


def test_price_is_locked_at_creation(env):
    """A host cannot reprice storage a renter already committed to."""
    db, m, owner, host = env
    v = make_volume(db, m, owner)
    m.storage_cost = Decimal("99.00")  # host hikes the rate
    db.flush()
    amount = billing.meter_volume(db, v, now=v.last_billed_at + dt.timedelta(seconds=3600))
    assert amount == Decimal("1.00000000"), "billed at the locked rate, not the new one"


def test_deleted_volume_stops_billing(env):
    db, m, owner, host = env
    v = make_volume(db, m, owner)
    v.deleted_at = dt.datetime.now(dt.timezone.utc)
    db.flush()
    assert billing.meter_volume(db, v, now=v.last_billed_at + dt.timedelta(hours=5)) == 0


def test_charge_clips_to_available_credit_and_never_goes_negative(env):
    """Nothing to stop when a volume outruns its credit, so write off the rest."""
    db, m, owner, host = env
    owner.credit = Decimal("0.10")
    v = make_volume(db, m, owner)
    billing.meter_volume(db, v, now=v.last_billed_at + dt.timedelta(seconds=3600))
    assert Decimal(owner.credit) == Decimal("0.00000000")
    assert Decimal(owner.credit) >= 0
    rows = db.query(Ledger).filter(Ledger.note == f"volume {v.id}").all()
    assert sum(Decimal(r.amount) for r in rows) == Decimal(0), "clipped charge must still balance"


def test_zero_elapsed_bills_nothing(env):
    db, m, owner, host = env
    v = make_volume(db, m, owner)
    assert billing.meter_volume(db, v, now=v.last_billed_at) == 0


def test_billing_is_proportional_to_elapsed_time(env):
    db, m, owner, host = env
    a = make_volume(db, m, owner)
    b = make_volume(db, m, owner)
    billing.meter_volume(db, a, now=a.last_billed_at + dt.timedelta(seconds=1800))
    billing.meter_volume(db, b, now=b.last_billed_at + dt.timedelta(seconds=3600))
    assert Decimal(b.cost_accrued) == Decimal(a.cost_accrued) * 2
