"""Capacity allocation and preemption.

The invariant that matters: a machine never has more GPUs claimed than it has,
and on-demand contracts are never displaced by a bid at any price.
"""
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import scheduler  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import Instance, Machine, User  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


@pytest.fixture()
def env():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    host = User(email="h@x", is_host=True)
    renter = User(email="r@x", credit=Decimal(100))
    db.add_all([host, renter])
    db.flush()
    machine = Machine(
        host_id=host.id, gpu_name="RTX 4090", num_gpus=4,
        dph_base=Decimal("0.50"), min_bid=Decimal("0.10"),
    )
    db.add(machine)
    db.flush()
    return db, machine, renter


def rent(db, machine, renter, n=1, bid=None):
    inst = Instance(
        renter_id=renter.id, machine_id=machine.id, num_gpus=n, image="x",
        is_bid=bid is not None, bid_price=Decimal(str(bid)) if bid else Decimal(0),
        dph_locked=Decimal(str(bid or 0)) * n, actual_status="running",
    )
    db.add(inst)
    db.flush()
    scheduler.rebalance(db, machine)
    return inst


# --------------------------------------------------------------- admission --
def test_on_demand_fills_the_machine(env):
    db, m, r = env
    assert scheduler.can_admit(db, m, 4, False, Decimal(0))
    rent(db, m, r, n=4)
    assert not scheduler.can_admit(db, m, 1, False, Decimal(0))


def test_cannot_admit_more_gpus_than_exist(env):
    db, m, r = env
    assert not scheduler.can_admit(db, m, 8, False, Decimal(0))


def test_a_bid_cannot_displace_on_demand(env):
    """On-demand sold exclusivity. No bid, however large, takes it."""
    db, m, r = env
    rent(db, m, r, n=4)
    assert not scheduler.can_admit(db, m, 1, True, Decimal("999"))


def test_on_demand_displaces_any_bid(env):
    db, m, r = env
    rent(db, m, r, n=4, bid=5.0)
    assert scheduler.can_admit(db, m, 4, False, Decimal(0))


def test_higher_bid_displaces_lower(env):
    db, m, r = env
    rent(db, m, r, n=4, bid=0.20)
    assert scheduler.can_admit(db, m, 4, True, Decimal("0.30"))
    assert not scheduler.can_admit(db, m, 4, True, Decimal("0.10"))


def test_equal_bid_does_not_displace(env):
    """Ties favour the incumbent, or rentals would churn on equal prices."""
    db, m, r = env
    rent(db, m, r, n=4, bid=0.20)
    assert not scheduler.can_admit(db, m, 4, True, Decimal("0.20"))


# -------------------------------------------------------------- preemption --
def test_low_bid_is_preempted_by_a_higher_one(env):
    db, m, r = env
    low = rent(db, m, r, n=4, bid=0.20)
    assert not low.preempted
    high = rent(db, m, r, n=4, bid=0.50)
    assert low.preempted is True
    assert low.intended_status == "stopped"
    assert "preempted" in (low.status_msg or "")
    assert high.preempted is False


def test_preempted_instance_releases_its_gpus_but_keeps_its_disk(env):
    db, m, r = env
    low = rent(db, m, r, n=4, bid=0.20)
    rent(db, m, r, n=4, bid=0.50)
    assert low.holds_capacity is False  # GPUs released
    assert low.destroyed_at is None  # data kept
    assert low.bills_storage is True  # and still billed for it


def test_preempted_instance_stops_billing_compute(env):
    db, m, r = env
    low = rent(db, m, r, n=4, bid=0.20)
    rent(db, m, r, n=4, bid=0.50)
    low.actual_status = "stopped"
    assert low.bills_compute is False


def test_preempted_instance_resumes_when_capacity_returns(env):
    db, m, r = env
    low = rent(db, m, r, n=4, bid=0.20)
    high = rent(db, m, r, n=4, bid=0.50)
    assert low.preempted

    import datetime as dt

    high.destroyed_at = dt.datetime.now(dt.timezone.utc)
    db.flush()
    out = scheduler.rebalance(db, m)
    assert low.id in out["resumed"]
    assert low.preempted is False
    assert low.intended_status == "running"


def test_never_overcommits_gpus(env):
    """The core invariant, checked against a pile of competing claims."""
    db, m, r = env
    for bid in (0.15, 0.25, 0.35, 0.45, 0.55):
        rent(db, m, r, n=2, bid=bid)
    out = scheduler.rebalance(db, m)
    assert out["gpus_used"] <= out["gpus_total"] == 4
    live = sum(i.num_gpus for i in scheduler.claimants(db, m) if i.holds_capacity)
    assert live <= 4


def test_on_demand_arriving_preempts_the_weakest_bids_only(env):
    db, m, r = env
    a = rent(db, m, r, n=2, bid=0.60)
    b = rent(db, m, r, n=2, bid=0.20)
    rent(db, m, r, n=2)  # on-demand needs 2 of the 4
    scheduler.rebalance(db, m)
    assert b.preempted is True, "the cheaper bid should lose"
    assert a.preempted is False, "the dearer bid should survive"


def test_free_indices_reuse_slots_left_by_a_preempted_bid(env):
    db, m, r = env
    low = rent(db, m, r, n=4, bid=0.20)
    low.gpu_idxs = [0, 1, 2, 3]
    rent(db, m, r, n=4, bid=0.50)
    db.flush()
    assert len(scheduler.free_gpu_indices(db, m, 4)) == 4
