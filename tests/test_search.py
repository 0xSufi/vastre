"""Offer search: the filter grammar and slice synthesis."""
import datetime as dt
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import search  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import Machine, User  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, future=True)()
    host = User(email="h@x", is_host=True)
    s.add(host)
    s.flush()

    def add(**kw):
        base = dict(
            host_id=host.id,
            num_gpus=1,
            gpu_ram_mb=24576,
            cpu_cores=16,
            cpu_ram_mb=64000,
            disk_space_gb=500,
            dph_base=Decimal("0.30"),
            storage_cost=Decimal("0.10"),
            dlperf=27.0,
            reliability=0.99,
            verified=True,
            listed=True,
            gpu_passthrough=True,
            last_heartbeat=dt.datetime.now(dt.timezone.utc),
        )
        base.update(kw)
        m = Machine(**base)
        s.add(m)
        s.flush()
        return m

    s.add_machine = add
    add(gpu_name="RTX 4090", geolocation="Texas, US")
    add(gpu_name="RTX 3090", dph_base=Decimal("0.12"), dlperf=17.0, geolocation="Lab, US")
    add(
        gpu_name="H100 SXM",
        num_gpus=8,
        min_gpu=2,
        dph_base=Decimal("2.00"),
        dlperf=62.0,
        gpu_ram_mb=81559,
        geolocation="Rack, DE",
    )
    yield s
    s.close()


def names(offers):
    return sorted({o["gpu_name"] for o in offers})


def test_no_query_returns_everything_rentable(db):
    offers = search.search_offers(db)
    assert names(offers) == ["H100 SXM", "RTX 3090", "RTX 4090"]


def test_bare_scalar_is_shorthand_for_eq(db):
    assert names(search.search_offers(db, {"gpu_name": "RTX 4090"})) == ["RTX 4090"]


def test_comparison_operators(db):
    cheap = search.search_offers(db, {"dph_total": {"lte": 0.2}})
    assert names(cheap) == ["RTX 3090"]
    fast = search.search_offers(db, {"dlperf": {"gt": 20}})
    assert names(fast) == ["H100 SXM", "RTX 4090"]


def test_in_operator(db):
    got = search.search_offers(db, {"gpu_name": {"in": ["RTX 3090", "H100 SXM"]}})
    assert names(got) == ["H100 SXM", "RTX 3090"]


def test_gpu_ram_uses_gb_multiplier(db):
    """Callers pass GB; storage is MB. 40 must mean 40000 MB, not 40 MB."""
    got = search.search_offers(db, {"gpu_ram": {"gte": 40}})
    assert names(got) == ["H100 SXM"]


def test_unknown_field_is_rejected(db):
    with pytest.raises(search.QueryError):
        search.search_offers(db, {"nonsense": {"eq": 1}})


def test_unknown_operator_is_rejected(db):
    with pytest.raises(search.QueryError):
        search.search_offers(db, {"dlperf": {"approximately": 20}})


def test_min_gpu_controls_slice_sizes(db):
    """An 8-GPU machine with min_gpu=2 offers 2,4,6,8 - never an odd count."""
    offers = search.search_offers(db, {"gpu_name": "H100 SXM"}, limit=100)
    assert sorted(o["num_gpus"] for o in offers) == [2, 4, 6, 8]


def test_slice_price_scales_with_gpu_count(db):
    offers = {
        o["num_gpus"]: o
        for o in search.search_offers(db, {"gpu_name": "H100 SXM"}, limit=100)
    }
    assert offers[4]["dph_base"] == pytest.approx(offers[2]["dph_base"] * 2)
    assert offers[8]["dlperf"] == pytest.approx(offers[2]["dlperf"] * 4)


def test_offline_machines_are_not_rentable(db):
    m = db.query(Machine).filter(Machine.gpu_name == "RTX 4090").one()
    m.last_heartbeat = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
    db.flush()
    assert "RTX 4090" not in names(search.search_offers(db))


def test_unlisted_machines_are_hidden(db):
    m = db.query(Machine).filter(Machine.gpu_name == "RTX 3090").one()
    m.listed = False
    db.flush()
    assert "RTX 3090" not in names(search.search_offers(db))


def test_default_order_is_best_value_first(db):
    offers = search.search_offers(db)
    values = [o["dlperf_per_dphtotal"] for o in offers]
    assert values == sorted(values, reverse=True)


def test_explicit_order_ascending(db):
    offers = search.search_offers(db, order=[["dph_total", "asc"]])
    prices = [o["dph_total"] for o in offers]
    assert prices == sorted(prices)


def test_string_field_filters(db):
    assert names(search.search_offers(db, {"geolocation": "Rack, DE"})) == ["H100 SXM"]


def test_limit_is_respected(db):
    assert len(search.search_offers(db, limit=2)) == 2


def test_cpu_arch_filter_keeps_x86_images_off_arm_hosts(db):
    db.add_machine(gpu_name="GB10", cpu_arch="arm64", geolocation="Lab, US")
    amd = search.search_offers(db, {"cpu_arch": {"in": ["amd64"]}})
    assert "GB10" not in names(amd)
    assert "RTX 4090" in names(amd)
    arm = search.search_offers(db, {"cpu_arch": "arm64"})
    assert names(arm) == ["GB10"]
    assert all(o["cpu_arch"] == "arm64" for o in arm)
