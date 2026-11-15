"""Metering math.

The property that matters most is that every charge splits into rows summing to
exactly zero. Floating point would break that; these tests pin the Decimal path.
"""
import datetime as dt
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import billing  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import Instance, Ledger, Machine, User  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    yield session
    session.close()


_seq = iter(range(1, 10_000))


def make_rental(db, dph="1.00", storage="0.10", disk=10.0, credit="100.00"):
    n = next(_seq)
    host = User(email=f"h{n}@x", is_host=True, credit=0, earnings=0)
    renter = User(email=f"r{n}@x", credit=Decimal(credit), earnings=0)
    db.add_all([host, renter])
    db.flush()
    m = Machine(host_id=host.id, gpu_name="RTX 4090", num_gpus=1, dph_base=Decimal(dph))
    db.add(m)
    db.flush()
    now = dt.datetime.now(dt.timezone.utc)
    inst = Instance(
        renter_id=renter.id,
        machine_id=m.id,
        num_gpus=1,
        image="x",
        disk_gb=disk,
        actual_status="running",
        dph_locked=Decimal(dph),
        storage_cost_locked=Decimal(storage),
        inet_up_cost_locked=Decimal("4.0"),
        inet_down_cost_locked=Decimal("2.0"),
        started_at=now,
        last_billed_at=now,
    )
    db.add(inst)
    db.flush()
    return host, renter, inst


def ledger_sum(db, inst):
    rows = db.query(Ledger).filter(Ledger.instance_id == inst.id).all()
    return sum(Decimal(r.amount) for r in rows), rows


def test_ledger_sums_to_zero(db):
    host, renter, inst = make_rental(db)
    later = inst.last_billed_at + dt.timedelta(seconds=3600)
    billing.meter_instance(db, inst, now=later)
    total, rows = ledger_sum(db, inst)
    assert total == Decimal(0), f"ledger must balance, got {total}"
    assert len(rows) >= 3


def test_one_hour_at_one_dollar_costs_one_dollar(db):
    host, renter, inst = make_rental(db, dph="1.00", storage="0")
    later = inst.last_billed_at + dt.timedelta(seconds=3600)
    billing.meter_instance(db, inst, now=later)
    assert Decimal(inst.cost_compute) == Decimal("1.00000000")
    assert Decimal(renter.credit) == Decimal("99.00000000")


def test_take_rate_split_is_exact(db):
    host, renter, inst = make_rental(db, dph="1.00", storage="0")
    later = inst.last_billed_at + dt.timedelta(seconds=3600)
    billing.meter_instance(db, inst, now=later)
    rows = db.query(Ledger).filter(Ledger.instance_id == inst.id).all()
    by = {}
    for r in rows:
        by[r.party] = by.get(r.party, Decimal(0)) + Decimal(r.amount)
    assert by["renter"] == Decimal("-1.00000000")
    assert by["host"] == Decimal("0.80000000")
    assert by["platform"] == Decimal("0.20000000")
    assert Decimal(host.earnings) == Decimal("0.80000000")


def test_charges_scale_with_elapsed_not_tick_count(db):
    """Ten one-second ticks must cost the same as one ten-second tick."""
    _, renter_a, inst_a = make_rental(db, dph="3.60", storage="0")
    t = inst_a.last_billed_at
    for i in range(1, 11):
        billing.meter_instance(db, inst_a, now=t + dt.timedelta(seconds=i))
    _, renter_b, inst_b = make_rental(db, dph="3.60", storage="0")
    billing.meter_instance(db, inst_b, now=inst_b.last_billed_at + dt.timedelta(seconds=10))
    assert Decimal(inst_a.cost_compute) == Decimal(inst_b.cost_compute)


def test_storage_bills_while_stopped_but_compute_does_not(db):
    _, renter, inst = make_rental(db, dph="1.00", storage="7.30", disk=100.0)
    inst.actual_status = "stopped"
    later = inst.last_billed_at + dt.timedelta(seconds=3600)
    billing.meter_instance(db, inst, now=later)
    assert Decimal(inst.cost_compute) == 0, "stopped instances must not bill compute"
    # 100 GB at $7.30/GB-month over 1h of a 730h month = $1.00
    assert Decimal(inst.cost_storage) == Decimal("1.00000000")


def test_destroyed_instance_bills_nothing(db):
    _, renter, inst = make_rental(db, dph="1.00", storage="7.30", disk=100.0)
    inst.destroyed_at = dt.datetime.now(dt.timezone.utc)
    before = Decimal(renter.credit)
    billing.meter_instance(db, inst, now=inst.last_billed_at + dt.timedelta(seconds=3600))
    assert Decimal(renter.credit) == before


def test_credit_never_goes_negative_and_instance_is_stopped(db):
    _, renter, inst = make_rental(db, dph="100.00", storage="0", credit="0.05")
    later = inst.last_billed_at + dt.timedelta(seconds=3600)
    billing.meter_instance(db, inst, now=later)
    assert Decimal(renter.credit) == Decimal(0)
    assert Decimal(renter.credit) >= 0
    assert inst.intended_status == "stopped"
    assert "credit" in (inst.status_msg or "")
    total, _ = ledger_sum(db, inst)
    assert total == Decimal(0), "ledger must balance even when clipped"


def test_bandwidth_charges_on_delta_only(db):
    _, renter, inst = make_rental(db, dph="0", storage="0")
    inst.bytes_up = 10**12  # 1 TB at $4/TB
    later = inst.last_billed_at + dt.timedelta(seconds=1)
    billing.meter_instance(db, inst, now=later)
    assert Decimal(inst.cost_bandwidth) == Decimal("4.00000000")

    # A second tick with no new traffic must charge nothing.
    billing.meter_instance(db, inst, now=later + dt.timedelta(seconds=1))
    assert Decimal(inst.cost_bandwidth) == Decimal("4.00000000")


def test_topup_is_recorded_in_ledger(db):
    _, renter, _ = make_rental(db, credit="0")
    billing.topup(db, renter, Decimal("25.00"))
    db.flush()
    assert Decimal(renter.credit) == Decimal("25.00000000")
    rows = db.query(Ledger).filter(Ledger.kind == "topup").all()
    assert len(rows) == 1 and Decimal(rows[0].amount) == Decimal("25.00000000")


def test_exited_instance_bills_storage_but_not_compute(db):
    """A finished job stops the compute meter; its disk still costs until destroyed."""
    host, renter, inst = make_rental(db, storage="7.30", disk=100.0)
    inst.actual_status = "exited"
    later = inst.last_billed_at + dt.timedelta(seconds=3600)
    charges = billing.meter_instance(db, inst, now=later)
    assert charges["compute"] == Decimal(0)
    assert charges["storage"] == Decimal("1.00000000")
