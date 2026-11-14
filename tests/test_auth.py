"""Scoped API keys and team roles."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.auth import WRITE_METHODS  # noqa: E402
from app.models import ROLE_RANK, ROLES, ApiKey  # noqa: E402


# ------------------------------------------------------------- key scoping --
def test_write_methods_cover_everything_that_changes_state():
    """A method missing here silently becomes writable with a read-only key."""
    assert WRITE_METHODS == {"POST", "PUT", "PATCH", "DELETE"}
    assert "GET" not in WRITE_METHODS
    assert "HEAD" not in WRITE_METHODS


def test_new_keys_are_live_and_full_scope_by_default():
    """Column defaults land at insert, not construction, so check through a session."""
    from app.db import Base
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    k = ApiKey(user_id=1)
    db.add(k)
    db.flush()
    assert k.scope == "full", "a key with no scope must not be more permissive"
    assert k.key.startswith("vk_")
    assert k.live
    db.close()


def test_revoking_a_key_kills_it():
    import datetime as dt

    k = ApiKey(user_id=1)
    k.revoked_at = dt.datetime.now(dt.timezone.utc)
    assert not k.live


def test_generated_keys_are_unguessable_and_prefixed():
    a, b = ApiKey(user_id=1), ApiKey(user_id=1)
    # Defaults are callables, so instantiate through the column default.
    from app.models import new_key

    ka, kb = new_key("vk"), new_key("vk")
    assert ka != kb
    assert ka.startswith("vk_")
    assert len(ka) > 24


# ------------------------------------------------------------- team roles --
def test_roles_are_ordered_from_least_to_most_privileged():
    assert ROLES == ("viewer", "member", "admin", "owner")
    assert ROLE_RANK["viewer"] < ROLE_RANK["member"] < ROLE_RANK["admin"] < ROLE_RANK["owner"]


@pytest.mark.parametrize(
    "role,minimum,allowed",
    [
        ("owner", "admin", True),
        ("admin", "admin", True),
        ("member", "admin", False),
        ("viewer", "admin", False),
        ("viewer", "viewer", True),
        ("member", "viewer", True),
        ("admin", "owner", False),
    ],
)
def test_role_comparison(role, minimum, allowed):
    assert (ROLE_RANK[role] >= ROLE_RANK[minimum]) is allowed


def test_owner_outranks_every_other_role():
    assert all(ROLE_RANK["owner"] >= ROLE_RANK[r] for r in ROLES)
