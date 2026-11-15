"""The operator admin surface.

Two things are being defended here.

**Invisibility.** A caller without a grant must not be able to tell that
/api/v0/admin/ exists. The test for that is not "does it return 403" but
"is the response byte-identical to an unrouted path".

**Blast radius.** Every mutation needs a reason, lands in the audit table, and
refunds the renter rather than the operator. The one time a running instance
was destroyed here for real, it was destroyed on a glance at nvidia-smi and it
belonged to someone else; the confirm-with-settlement gate is that mistake
written down as a test.
"""
import datetime as dt
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import admin_ops  # noqa: E402
from app.admin_auth import require_reason  # noqa: E402
from app.admin_models import AdminAudit, AdminGrant  # noqa: E402
from app.db import Base, get_db  # noqa: E402
from app.models import Instance, Ledger, Machine, User, Volume  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


def _now():
    return dt.datetime.now(dt.timezone.utc)


@pytest.fixture()
def env():
    """A small platform: one host with a machine, one renter renting it.

    TestClient serves the app on its own thread, and an in-memory SQLite
    connection belongs to the thread that opened it — hence StaticPool and the
    thread check off, so both threads share the one database.
    """
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()

    boss = User(email="boss@x", credit=Decimal(0))
    looker = User(email="looker@x", credit=Decimal(0))
    nobody = User(email="nobody@x", credit=Decimal(0))
    host = User(email="host@x", is_host=True)
    renter = User(email="renter@x", credit=Decimal("100"))
    db.add_all([boss, looker, nobody, host, renter])
    db.flush()

    db.add(AdminGrant(user_id=boss.id, read_only=False, note="write admin"))
    db.add(AdminGrant(user_id=looker.id, read_only=True, note="read-only admin"))

    machine = Machine(
        host_id=host.id, hostname="box1", gpu_name="RTX 4090", num_gpus=4,
        dph_base=Decimal("0.50"), min_bid=Decimal("0.10"),
        verified=True, listed=True, gpu_passthrough=True,
        last_heartbeat=_now(),
    )
    db.add(machine)
    db.flush()

    inst = Instance(
        renter_id=renter.id, machine_id=machine.id, num_gpus=1,
        image="pytorch/pytorch", label="training run",
        dph_locked=Decimal("0.50"), actual_status="running",
        started_at=_now() - dt.timedelta(hours=2),
        cost_compute=Decimal("1.00"),
    )
    db.add(inst)
    db.flush()
    return {
        "db": db, "boss": boss, "looker": looker, "nobody": nobody,
        "host": host, "renter": renter, "machine": machine, "inst": inst,
    }


@pytest.fixture()
def api(env):
    """The real application, with only the database swapped for sqlite.

    TestClient is used without its context manager on purpose: that skips the
    lifespan, so the metering loop never starts and startup never reaches for
    Postgres. Routing and dependencies are the real ones.
    """
    from fastapi.testclient import TestClient

    from app.main import app

    app.dependency_overrides[get_db] = lambda: env["db"]
    client = TestClient(app)
    yield client, env
    app.dependency_overrides.clear()


def key(user: User) -> dict:
    return {"Authorization": f"Bearer {user.api_key}"}


# ================================================================ invisible ==
def test_a_normal_key_cannot_tell_the_admin_api_exists(api):
    """404, and the *same* 404 an unrouted path gives.

    A 403 would confirm the endpoint is real and tell an attacker where to
    aim. Comparing against a path that genuinely does not exist is the only
    way to prove the two are indistinguishable.
    """
    client, env = api
    hidden = client.get("/api/v0/admin/stats/", headers=key(env["nobody"]))
    unrouted = client.get("/api/v0/there-is-no-such-thing/", headers=key(env["nobody"]))

    assert hidden.status_code == 404 == unrouted.status_code
    assert hidden.json() == unrouted.json(), (
        "the admin 404 must be byte-identical to an unrouted 404, or its "
        "shape becomes a way to discover the surface"
    )


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/v0/admin/whoami/"),
        ("get", "/api/v0/admin/machines/"),
        ("get", "/api/v0/admin/users/"),
        ("get", "/api/v0/admin/stats/"),
        ("get", "/api/v0/admin/idle/"),
        ("get", "/api/v0/admin/orphans/"),
        ("get", "/api/v0/admin/ghosts/"),
        ("get", "/api/v0/admin/audit/"),
        ("get", "/api/v0/admin/grants/"),
        ("get", "/api/v0/admin/ledger/integrity/"),
        ("post", "/api/v0/admin/grants/"),
        ("delete", "/api/v0/admin/instances/1/"),
        ("post", "/api/v0/admin/instances/1/stop/"),
        ("post", "/api/v0/admin/users/1/credit/"),
        ("post", "/api/v0/admin/machines/1/flags/"),
        ("post", "/api/v0/admin/machines/1/retire/"),
    ],
)
def test_every_admin_route_is_hidden_from_non_admins(api, method, path):
    """Parametrised over the whole surface: one unguarded route is a leak.

    A new endpoint added without a dependency would pass every other test in
    this file and fail only this one.
    """
    client, env = api
    r = client.request(method.upper(), path, headers=key(env["nobody"]))
    assert r.status_code == 404, f"{method.upper()} {path} leaked {r.status_code}"


def test_an_unauthenticated_caller_gets_401_not_a_hint(api):
    client, _ = api
    assert client.get("/api/v0/admin/stats/").status_code == 401


def test_a_revoked_admin_is_a_stranger_again(api):
    client, env = api
    db = env["db"]
    g = db.query(AdminGrant).filter(AdminGrant.user_id == env["boss"].id).one()
    assert client.get("/api/v0/admin/stats/", headers=key(env["boss"])).status_code == 200
    g.revoked_at = _now()
    db.flush()
    assert client.get("/api/v0/admin/stats/", headers=key(env["boss"])).status_code == 404


# ============================================================== read-only ==
def test_read_only_admin_can_look(api):
    client, env = api
    r = client.get("/api/v0/admin/stats/", headers=key(env["looker"]))
    assert r.status_code == 200
    assert r.json()["active_rentals"] == 1


def test_read_only_admin_cannot_touch(api):
    """403 here, not 404: they already proved they are an admin.

    Hiding the reason from someone who has passed the door only makes them
    file a bug. The secrecy exists to stop discovery, not to confuse staff.
    """
    client, env = api
    r = client.post(
        f"/api/v0/admin/users/{env['renter'].id}/credit/",
        headers=key(env["looker"]),
        json={"amount": "5.00", "reason": "a perfectly good reason"},
    )
    assert r.status_code == 403
    assert "read-only" in r.json()["detail"]


def test_new_grants_default_to_read_only():
    """The safe default for the most dangerous surface in the product."""
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    g = AdminGrant(user_id=1)
    db.add(g)
    db.flush()
    assert g.read_only is True
    assert g.live
    db.close()


# ============================================================ credentials ==
def test_admin_never_sees_another_users_api_key(api):
    """The hard line: an operator can watch a tenant, never become one."""
    client, env = api
    listing = client.get("/api/v0/admin/users/", headers=key(env["boss"])).json()
    detail = client.get(
        f"/api/v0/admin/users/{env['renter'].id}/", headers=key(env["boss"])
    ).json()

    secret = env["renter"].api_key
    assert secret not in str(listing), "a renter's API key leaked into the user list"
    assert secret not in str(detail), "a renter's API key leaked into user detail"
    for row in listing["users"]:
        assert "api_key" not in row


def test_admin_never_sees_a_machine_key(api):
    """The daemon credential is how a host proves it is that host."""
    client, env = api
    body = client.get(
        f"/api/v0/admin/machines/{env['machine'].id}/", headers=key(env["boss"])
    ).json()
    assert env["machine"].machine_key not in str(body)
    assert "machine_key" not in body


def test_admin_never_sees_renter_ssh_keys(api):
    client, env = api
    env["inst"].ssh_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 renter@laptop"]
    env["db"].flush()
    body = client.get("/api/v0/admin/instances/", headers=key(env["boss"])).json()
    assert "ssh-ed25519" not in str(body)


# ================================================================== reasons ==
def test_a_reason_is_required_and_must_say_something():
    for bad in (None, "", "   ", "oops", "n/a"):
        with pytest.raises(HTTPException) as e:
            require_reason(bad, "testing")
        assert e.value.status_code == 400
    assert require_reason("cleaning up a stale row", "testing") == "cleaning up a stale row"


def test_mutations_without_a_reason_are_refused(api):
    client, env = api
    r = client.post(
        f"/api/v0/admin/machines/{env['machine'].id}/flags/",
        headers=key(env["boss"]),
        json={"listed": False},
    )
    assert r.status_code == 400
    assert "reason" in r.json()["detail"]


# ==================================================================== audit ==
def test_every_mutation_writes_an_audit_row(api):
    client, env = api
    db = env["db"]
    before = db.query(AdminAudit).count()

    client.post(
        f"/api/v0/admin/machines/{env['machine'].id}/flags/",
        headers=key(env["boss"]),
        json={"listed": False, "reason": "host reports thermal throttling"},
    )
    rows = db.query(AdminAudit).all()
    assert len(rows) == before + 1
    row = rows[-1]
    assert row.action == "machine.flags"
    assert row.actor_email == "boss@x"
    assert row.reason == "host reports thermal throttling"
    assert row.before["listed"] is True and row.after["listed"] is False


def test_a_refused_mutation_leaves_no_audit_row(api):
    """The audit table records what happened, not what was attempted.

    Both are worth having, but conflating them makes the log unreadable: an
    operator scanning for "who unlisted this machine" must not have to filter
    out attempts that never took effect.
    """
    client, env = api
    db = env["db"]
    before = db.query(AdminAudit).count()
    client.post(
        f"/api/v0/admin/machines/{env['machine'].id}/flags/",
        headers=key(env["boss"]),
        json={"listed": False},  # no reason
    )
    assert db.query(AdminAudit).count() == before


def test_audit_is_readable_by_read_only_admins(api):
    """Oversight only the powerful can perform is not oversight."""
    client, env = api
    client.post(
        f"/api/v0/admin/machines/{env['machine'].id}/flags/",
        headers=key(env["boss"]),
        json={"listed": False, "reason": "taking it off sale for maintenance"},
    )
    r = client.get("/api/v0/admin/audit/", headers=key(env["looker"]))
    assert r.status_code == 200
    assert r.json()["entries"][0]["actor"] == "boss@x"


def test_granting_admin_is_itself_audited(api):
    client, env = api
    r = client.post(
        "/api/v0/admin/grants/",
        headers=key(env["boss"]),
        json={"email": "nobody@x", "reason": "joining the on-call rotation"},
    )
    assert r.status_code == 200
    assert r.json()["grant"]["read_only"] is True
    row = env["db"].query(AdminAudit).order_by(AdminAudit.id.desc()).first()
    assert row.action == "grant.create"


def test_the_last_write_admin_cannot_revoke_themselves(api):
    """Otherwise recovery needs a shell on the database."""
    client, env = api
    r = client.request(
        "DELETE",
        f"/api/v0/admin/grants/{env['boss'].id}/",
        headers=key(env["boss"]),
        json={"reason": "no longer on the team"},
    )
    assert r.status_code == 409
    assert "last write-capable admin" in r.json()["detail"]


# ================================================================ settlement ==
def test_destroy_refuses_without_confirmation_and_shows_the_damage(api):
    """The gate that was missing the day a stranger's instance was destroyed."""
    client, env = api
    r = client.request(
        "DELETE",
        f"/api/v0/admin/instances/{env['inst'].id}/",
        headers=key(env["boss"]),
        json={"reason": "suspected abuse, ticket 41"},
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["confirmation_required"] is True
    # The operator is shown whose it is and what it was doing before they act.
    assert detail["settlement"]["renter"] == "renter@x"
    assert detail["settlement"]["label"] == "training run"
    assert env["inst"].destroyed_at is None, "the unconfirmed call must not act"


def test_destroy_refunds_the_renter_not_the_admin(api):
    """A naive copy of the renter-facing destroy path credits the caller."""
    client, env = api
    db = env["db"]
    inst, renter, boss = env["inst"], env["renter"], env["boss"]
    inst.reserved_balance = Decimal("25.00")
    inst.last_billed_at = _now()
    db.flush()
    renter_before = Decimal(renter.credit)
    boss_before = Decimal(boss.credit)

    r = client.request(
        "DELETE",
        f"/api/v0/admin/instances/{inst.id}/",
        headers=key(boss),
        json={"reason": "suspected abuse, ticket 41", "confirm": True},
    )
    assert r.status_code == 200

    # The escrow pays for the final partial second first, and only what is left
    # is refunded — so the figure is just under $25, not exactly $25. The
    # renter held the GPU right up to the moment it was taken and is billed for
    # precisely that.
    refunded = Decimal(str(r.json()["refunded_to_renter"]))
    assert Decimal("24.99") < refunded < Decimal("25.00")
    assert Decimal(inst.cost_compute) > Decimal("1.00"), "final tick was not billed"

    # Every cent of it reached the renter, and none of it reached the operator.
    assert Decimal(renter.credit) - renter_before == refunded
    assert Decimal(boss.credit) == boss_before, "the operator was paid the refund"
    assert inst.destroyed_at is not None
    assert Decimal(inst.reserved_balance) == 0, "escrow could be refunded twice"


def test_destroy_records_the_settlement_it_showed(api):
    client, env = api
    client.request(
        "DELETE",
        f"/api/v0/admin/instances/{env['inst'].id}/",
        headers=key(env["boss"]),
        json={"reason": "suspected abuse, ticket 41", "confirm": True},
    )
    row = env["db"].query(AdminAudit).order_by(AdminAudit.id.desc()).first()
    assert row.action == "instance.destroy"
    assert row.before["renter"] == "renter@x"
    assert row.reason == "suspected abuse, ticket 41"


def test_settlement_preview_changes_nothing(api):
    client, env = api
    r = client.get(
        f"/api/v0/admin/instances/{env['inst'].id}/settlement/", headers=key(env["boss"])
    )
    assert r.status_code == 200
    assert r.json()["frees_gpus"] == 1
    assert env["inst"].destroyed_at is None


def test_stop_keeps_the_data(api):
    """The proportionate response, and it must be reachable without destroying."""
    client, env = api
    env["inst"].last_billed_at = _now()
    env["db"].flush()
    r = client.post(
        f"/api/v0/admin/instances/{env['inst'].id}/stop/",
        headers=key(env["boss"]),
        json={"reason": "runaway process, renter contacted"},
    )
    assert r.status_code == 200
    assert env["inst"].intended_status == "stopped"
    assert env["inst"].destroyed_at is None


# ===================================================================== money ==
def test_credit_adjustment_is_taken_as_a_string(api):
    """Money is never a JSON float; 0.1 + 0.2 is not 0.3 in binary floating point."""
    client, env = api
    r = client.post(
        f"/api/v0/admin/users/{env['renter'].id}/credit/",
        headers=key(env["boss"]),
        json={"amount": "0.30000000", "reason": "goodwill for the outage"},
    )
    assert r.status_code == 200
    assert Decimal(env["renter"].credit) == Decimal("100.30000000")


def test_credit_adjustment_writes_a_ledger_row(api):
    client, env = api
    client.post(
        f"/api/v0/admin/users/{env['renter'].id}/credit/",
        headers=key(env["boss"]),
        json={"amount": "5.00", "reason": "goodwill for the outage"},
    )
    row = env["db"].query(Ledger).order_by(Ledger.id.desc()).first()
    assert row.kind == "adjust"
    assert Decimal(row.amount) == Decimal("5.00")
    assert "boss@x" in row.note


def test_credit_cannot_go_negative(api):
    client, env = api
    r = client.post(
        f"/api/v0/admin/users/{env['renter'].id}/credit/",
        headers=key(env["boss"]),
        json={"amount": "-500.00", "reason": "clawing back a mistaken credit"},
    )
    assert r.status_code == 400
    assert Decimal(env["renter"].credit) == Decimal("100")


def test_adjustments_are_not_counted_as_revenue(env):
    """A goodwill credit is not a sale, and must not inflate GMV."""
    db = env["db"]
    db.add(Ledger(user_id=env["renter"].id, party="renter", kind="adjust",
                  amount=Decimal("-50.00"), note="admin adjustment"))
    db.flush()
    assert admin_ops.platform_stats(db)["gmv"] == 0.0


def test_credit_reconciles_across_topups_spend_and_adjustments(env):
    db, renter = env["db"], env["renter"]
    renter.credit = Decimal("0")
    db.add_all([
        Ledger(user_id=renter.id, party="renter", kind="topup", amount=Decimal("100")),
        Ledger(user_id=renter.id, party="renter", kind="compute", amount=Decimal("-30")),
        Ledger(user_id=renter.id, party="renter", kind="adjust", amount=Decimal("5")),
    ])
    renter.credit = Decimal("75")
    db.flush()
    detail = admin_ops.user_detail(db, renter)
    assert detail["credit_reconciles"] is True
    assert detail["lifetime_spend"] == 30.0
    assert detail["lifetime_adjustments"] == 5.0


def test_ledger_integrity_catches_an_unbalanced_instance(env):
    db, inst = env["db"], env["inst"]
    assert admin_ops.ledger_integrity(db)["balanced"] is True
    db.add_all([
        Ledger(instance_id=inst.id, user_id=env["renter"].id, party="renter",
               kind="compute", amount=Decimal("-1.00")),
        Ledger(instance_id=inst.id, user_id=env["host"].id, party="host",
               kind="compute", amount=Decimal("0.80")),
        # platform's 0.20 is missing: the books no longer close
    ])
    db.flush()
    report = admin_ops.ledger_integrity(db)
    assert report["balanced"] is False
    assert report["imbalanced"][inst.id] == pytest.approx(-0.20)


# ================================================================ idle burn ==
def _sample(inst, util, *, idle_minutes=None, mem=None, at=None):
    """Write what the daemon route would have written for a GPU sample."""
    inst.gpu_util_pct = util
    inst.gpu_mem_mb = mem
    inst.util_at = at or _now()
    inst.idle_since = (
        None if idle_minutes is None else _now() - dt.timedelta(minutes=idle_minutes)
    )


def test_a_long_install_is_never_called_idle(env):
    """The case that made this rewrite necessary.

    A FieldForge bootstrap spends twenty minutes on apt and pip with the GPU at
    zero. A live rental was flagged as idle for exactly that reason, with a
    Destroy button beside it. Any GPU activity resets `idle_since`, so an
    install that occasionally touches CUDA reads as barely idle no matter how
    long it has been running.
    """
    db, inst = env["db"], env["inst"]
    inst.started_at = _now() - dt.timedelta(minutes=45)
    _sample(inst, 1.0, idle_minutes=2)  # quiet right now, but only just
    db.flush()
    row = admin_ops.idle_burn(db)[0]
    assert row["quiet_now"] is True
    assert row["known_idle"] is False, "45 minutes of uptime is not 45 minutes idle"
    assert row["idle_seconds"] < 200


def test_a_genuinely_abandoned_rental_is_found(env):
    db, inst = env["db"], env["inst"]
    _sample(inst, 0.0, idle_minutes=90)
    db.flush()
    row = admin_ops.idle_burn(db)[0]
    assert row["known_idle"] is True
    assert row["renter"] == "renter@x"
    assert row["idle_seconds"] == pytest.approx(5400, abs=30)
    # 90 minutes at $0.50/hr, and this figure is now measured rather than
    # inferred from uptime, so it is safe to state.
    assert row["wasted"] == pytest.approx(0.75, abs=0.01)


def test_idleness_is_measured_not_inferred_from_uptime(env):
    """Two instances, same uptime, opposite verdicts.

    Nothing about how long a rental has existed says whether it is working.
    """
    db = env["db"]
    busy, abandoned = env["inst"], Instance(
        renter_id=env["renter"].id, machine_id=env["machine"].id, num_gpus=1,
        image="x", dph_locked=Decimal("0.50"), actual_status="running",
        started_at=_now() - dt.timedelta(hours=2),
    )
    db.add(abandoned)
    _sample(busy, 96.0)                          # working
    db.flush()
    _sample(abandoned, 0.0, idle_minutes=115)    # not
    db.flush()

    rows = {r["instance_id"]: r for r in admin_ops.idle_burn(db)}
    assert busy.id not in rows, "a busy GPU should not be listed at all"
    assert rows[abandoned.id]["known_idle"] is True


def test_quiet_but_not_yet_long_enough_is_listed_without_accusation(env):
    """Visible, so an operator can watch it; not accused, so nobody acts."""
    db, inst = env["db"], env["inst"]
    _sample(inst, 0.0, idle_minutes=5)
    db.flush()
    row = admin_ops.idle_burn(db)[0]
    assert row["quiet_now"] is True
    assert row["known_idle"] is False


def test_no_telemetry_is_unknown_not_idle(env):
    """An older agent and a sleeping GPU both report nothing."""
    db, inst = env["db"], env["inst"]
    inst.gpu_util_pct = None
    inst.util_at = None
    inst.idle_since = None
    db.flush()
    row = admin_ops.idle_burn(db)[0]
    assert row["gpu_util_pct"] is None
    assert row["known_idle"] is False, "absence of data is not evidence of idleness"
    assert row["wasted"] is None


def test_a_stale_reading_is_discarded(env):
    """A reading from ten minutes ago does not describe the present."""
    db, inst = env["db"], env["inst"]
    _sample(inst, 0.0, idle_minutes=90, at=_now() - dt.timedelta(minutes=10))
    db.flush()
    row = admin_ops.idle_burn(db)[0]
    assert row["known_idle"] is False, "a stale sample cannot convict"
    assert row["gpu_util_pct"] is None
    assert row["sample_age_seconds"] >= 600


def test_a_freshly_started_instance_is_never_judged(env):
    db, inst = env["db"], env["inst"]
    inst.started_at = _now() - dt.timedelta(seconds=30)
    _sample(inst, 0.0, idle_minutes=0)
    db.flush()
    assert admin_ops.idle_burn(db) == []


def test_memory_held_at_zero_percent_is_distinguished(env):
    """A blocked process and an empty GPU need different responses."""
    db, inst = env["db"], env["inst"]
    _sample(inst, 0.0, idle_minutes=90, mem=18000)
    db.flush()
    row = admin_ops.idle_burn(db)[0]
    assert row["known_idle"] is True
    assert row["holds_gpu_memory"] is True


def test_driver_overhead_is_not_a_held_process(env):
    """A live idle rental reported 1 MB. That is the driver, not a tenant."""
    db, inst = env["db"], env["inst"]
    _sample(inst, 0.0, idle_minutes=90, mem=1)
    db.flush()
    assert admin_ops.idle_burn(db)[0]["holds_gpu_memory"] is False


def test_unknown_status_is_not_idle(env):
    """An agent restart left a live instance in 'unknown'. It was working."""
    db, inst = env["db"], env["inst"]
    inst.actual_status = "unknown"
    _sample(inst, 0.0, idle_minutes=90)
    db.flush()
    assert admin_ops.idle_burn(db) == []


def test_threshold_matches_the_write_side(env):
    """`idle_since` is maintained in routes/daemon.py against its own constant.

    The two are duplicated deliberately — a route importing the admin package
    would point the dependency the wrong way — so something has to notice if
    they drift apart.
    """
    from app.routes import daemon

    assert daemon.IDLE_GPU_PERCENT == admin_ops.IDLE_GPU_PERCENT


# =================================================================== orphans ==
def test_an_offline_host_still_billing_is_an_orphan(env):
    db = env["db"]
    assert admin_ops.orphans(db) == []
    env["machine"].last_heartbeat = _now() - dt.timedelta(hours=1)
    db.flush()
    rows = admin_ops.orphans(db)
    assert len(rows) == 1
    assert "host offline" in rows[0]["why"]
    assert rows[0]["severity"] == "critical"


def test_a_rental_the_host_never_acknowledged_is_the_worst_orphan(env):
    """Taken from a live one: instance 38 on spark, status NULL for 5 minutes.

    NULL matched none of the named statuses, so the first version of this
    detector reported nothing while a renter was billing storage against a
    container that did not exist.
    """
    db, inst = env["db"], env["inst"]
    inst.actual_status = None
    inst.intended_status = "running"
    inst.created_at = _now() - dt.timedelta(minutes=30)
    db.flush()
    rows = admin_ops.orphans(db)
    assert len(rows) == 1
    assert rows[0]["severity"] == "critical"
    assert "never acknowledged" in rows[0]["why"]


def test_a_cold_image_pull_is_not_yet_an_orphan(env):
    """A multi-gigabyte pull looks exactly like a host that never answered.

    Accusing it would mean an operator killing rentals that were about to work.
    """
    db, inst = env["db"], env["inst"]
    inst.actual_status = None
    inst.intended_status = "running"
    inst.created_at = _now() - dt.timedelta(minutes=3)
    db.flush()
    assert admin_ops.orphans(db) == []


def test_a_quiet_host_mid_creation_is_flagged_to_watch_not_to_act(env):
    """The state that hid a real bug: the agent blocks on docker run, so the
    heartbeat stops for the whole pull and the host reads as offline."""
    db, inst = env["db"], env["inst"]
    inst.actual_status = None
    inst.intended_status = "running"
    inst.created_at = _now() - dt.timedelta(minutes=3)
    env["machine"].last_heartbeat = _now() - dt.timedelta(minutes=3)
    db.flush()
    rows = admin_ops.orphans(db)
    assert len(rows) == 1
    assert rows[0]["severity"] == "watch", "a pull in progress is not yet a fault"


def test_orphans_are_ordered_worst_first(env):
    db, host = env["db"], env["host"]
    other = Machine(host_id=host.id, hostname="box2", gpu_name="RTX 4090",
                    num_gpus=1, last_heartbeat=_now())
    db.add(other)
    db.flush()
    db.add(Instance(renter_id=env["renter"].id, machine_id=other.id, num_gpus=1,
                    image="x", actual_status="exited", intended_status="running",
                    created_at=_now() - dt.timedelta(hours=1),
                    cost_storage=Decimal("0.10")))
    env["inst"].actual_status = None
    env["inst"].created_at = _now() - dt.timedelta(hours=1)
    db.flush()
    rows = admin_ops.orphans(db)
    assert [r["severity"] for r in rows] == ["critical", "warn"]


# ============================================================ market gating ==
def test_market_gate_names_every_failing_check(env):
    db, m = env["db"], env["machine"]
    assert admin_ops.market_gate(db, m)["sellable"] is True

    m.listed = False
    m.gpu_passthrough = False
    m.last_heartbeat = _now() - dt.timedelta(hours=1)
    db.flush()
    gate = admin_ops.market_gate(db, m)
    assert gate["sellable"] is False
    blocked = " ".join(gate["blocked_by"])
    # All three causes at once, because they occur at once and an operator who
    # fixes one and re-checks has wasted a round trip.
    assert "offline" in blocked and "unlisted" in blocked and "passthrough" in blocked


def test_a_full_machine_is_not_broken_just_sold_out(env):
    """'No capacity' must not read as a fault; it is the good outcome."""
    db, m = env["db"], env["machine"]
    env["inst"].num_gpus = 4
    db.flush()
    gate = admin_ops.market_gate(db, m)
    assert gate["sellable"] is False
    assert any("no spare capacity" in r for r in gate["blocked_by"])


# ==================================================================== ghosts ==
def test_duplicate_rows_group_under_one_box(env):
    """34 rows for 4 machines once buried the live ones."""
    db, host = env["db"], env["host"]
    live = env["machine"]
    for _ in range(3):
        db.add(Machine(host_id=host.id, hostname="box1", gpu_name="RTX 4090",
                       num_gpus=4, last_heartbeat=_now() - dt.timedelta(days=1)))
    db.flush()

    groups = admin_ops.ghost_machines(db)
    assert len(groups) == 1
    g = groups[0]
    assert g["count"] == 4
    assert g["keep"] == live.id, "the most recently seen row is the real one"
    assert sum(1 for d in g["duplicates"] if d["retirable"]) == 3


def test_a_rented_row_is_never_retirable(env):
    """The live row carries a rental, so it can never be proposed for retiring."""
    db, host = env["db"], env["host"]
    db.add(Machine(host_id=host.id, hostname="box1", gpu_name="RTX 4090",
                   num_gpus=4, last_heartbeat=_now() - dt.timedelta(days=1)))
    db.flush()
    g = admin_ops.ghost_machines(db)[0]
    entry = next(d for d in g["duplicates"] if d["machine_id"] == env["machine"].id)
    assert entry["retirable"] is False


def test_same_hostname_under_different_hosts_is_not_a_duplicate(env):
    """Two tenants may both run a box called 'server'."""
    db = env["db"]
    other = User(email="other@x", is_host=True)
    db.add(other)
    db.flush()
    db.add(Machine(host_id=other.id, hostname="box1", gpu_name="RTX 3090",
                   num_gpus=1, last_heartbeat=_now()))
    db.flush()
    assert admin_ops.ghost_machines(db) == []


def test_retiring_a_row_with_history_keeps_it(api):
    """Deleting it would orphan the billing rows that point at it."""
    client, env = api
    db = env["db"]
    old_key = env["machine"].machine_key
    env["inst"].destroyed_at = _now()  # frees capacity, leaves history
    db.flush()

    r = client.post(
        f"/api/v0/admin/machines/{env['machine'].id}/retire/",
        headers=key(env["boss"]),
        json={"reason": "duplicate row for box1, superseded"},
    )
    assert r.status_code == 200
    assert r.json()["action"] == "neutralised"
    assert db.get(Machine, env["machine"].id) is not None
    assert env["machine"].listed is False
    assert env["machine"].machine_key != old_key, "a zombie agent could revive it"


def test_retiring_a_row_with_no_history_deletes_it(api):
    client, env = api
    db = env["db"]
    ghost = Machine(host_id=env["host"].id, hostname="box1", gpu_name="RTX 4090",
                    num_gpus=4, last_heartbeat=_now() - dt.timedelta(days=1))
    db.add(ghost)
    db.flush()
    ghost_id = ghost.id

    r = client.post(
        f"/api/v0/admin/machines/{ghost_id}/retire/",
        headers=key(env["boss"]),
        json={"reason": "pure ghost row, never rented"},
    )
    assert r.status_code == 200
    assert r.json()["action"] == "deleted"
    assert db.get(Machine, ghost_id) is None


def test_a_machine_holding_rentals_cannot_be_retired(api):
    client, env = api
    r = client.post(
        f"/api/v0/admin/machines/{env['machine'].id}/retire/",
        headers=key(env["boss"]),
        json={"reason": "trying to retire a machine someone is renting"},
    )
    assert r.status_code == 409
    assert "rented GPU" in r.json()["detail"]


# ===================================================================== stats ==
def test_platform_stats_report_live_burn(api):
    client, env = api
    body = client.get("/api/v0/admin/stats/", headers=key(env["boss"])).json()
    assert body["active_rentals"] == 1
    assert body["burn_rate_hourly"] == 0.5
    assert body["machines_online"] == 1
    assert body["gpus_rented"] == 1


def test_waste_is_only_reported_when_idleness_was_actually_measured(env):
    """The distinction the first version of this got wrong.

    It multiplied total uptime by the hourly rate and called the product
    "burned while idle" — a guess presented as a measurement, which flagged a
    live rental twenty minutes into an install. A waste figure is only
    honest when it comes from measured continuous idleness, so when there is
    no such measurement there is no figure.
    """
    db, inst = env["db"], env["inst"]

    # No telemetry: nothing is claimed.
    inst.gpu_util_pct = None
    inst.util_at = None
    inst.idle_since = None
    db.flush()
    assert admin_ops.idle_burn(db)[0]["wasted"] is None

    # Measured: the figure is the rate times the measured idle time, and
    # nothing to do with how long the instance has been running.
    _sample(inst, 0.0, idle_minutes=30)
    db.flush()
    row = admin_ops.idle_burn(db)[0]
    assert row["running_seconds"] == pytest.approx(7200, abs=30)  # 2h uptime
    assert row["wasted"] == pytest.approx(0.25, abs=0.01)         # 30m × $0.50/hr
