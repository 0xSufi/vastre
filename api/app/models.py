"""Core data model.

Money is stored as Numeric(18, 8) USD. GPU rental is priced per-second at
sub-cent granularity, so cents are too coarse to accumulate in; balances are
rounded to cents only for display and payout.
"""
import datetime as dt
import secrets

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from .db import Base

MONEY = Numeric(18, 8)


def _now():
    return dt.datetime.now(dt.timezone.utc)


def new_key(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(24)}"


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, nullable=False)
    api_key = Column(String(64), unique=True, nullable=False, default=lambda: new_key("vk"))
    # Renter-side prepaid balance.
    credit = Column(MONEY, nullable=False, default=0)
    # Host-side accrued earnings, paid out separately.
    earnings = Column(MONEY, nullable=False, default=0)
    is_host = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    machines = relationship("Machine", back_populates="host", cascade="all, delete-orphan")
    instances = relationship("Instance", back_populates="renter")


# What a role may do. Ordered: a role implies every capability below it.
ROLES = ("viewer", "member", "admin", "owner")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}


class Team(Base):
    """Shared ownership of machines and instances.

    A team owns nothing itself; it grants its members access to the owner's
    resources at a role-limited level. That keeps billing unambiguous - there is
    always exactly one account the money comes from.
    """

    __tablename__ = "teams"

    id = Column(Integer, primary_key=True)
    name = Column(String(128), nullable=False)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class TeamMember(Base):
    __tablename__ = "team_members"

    id = Column(Integer, primary_key=True)
    team_id = Column(Integer, ForeignKey("teams.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    role = Column(String(16), nullable=False, default="member")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class ApiKey(Base):
    """A scoped credential.

    The account's primary key is unscoped. These exist so a CI job or a shared
    script can be given something that cannot spend money or destroy a rental,
    which the primary key inherently can.
    """

    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(128))
    key = Column(String(64), unique=True, nullable=False, default=lambda: new_key("vk"))
    # "readonly" may only GET; "full" behaves like the account's own key.
    scope = Column(String(16), nullable=False, default="full")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    last_used_at = Column(DateTime(timezone=True))
    revoked_at = Column(DateTime(timezone=True))

    @property
    def live(self) -> bool:
        return self.revoked_at is None


class SSHKey(Base):
    """An account-level public key.

    Only public keys ever reach the platform. Instances copy the key text at
    attach time rather than referencing this row, so revoking a key here does
    not silently change who can log into a container already running.
    """

    __tablename__ = "ssh_keys"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(128))
    public_key = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    @property
    def fingerprint(self) -> str:
        """OpenSSH-style SHA256 fingerprint of the key blob."""
        import base64
        import hashlib

        parts = (self.public_key or "").split()
        if len(parts) < 2:
            return ""
        try:
            blob = base64.b64decode(parts[1])
        except Exception:
            return ""
        digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        return f"SHA256:{digest}"


class Machine(Base):
    """A physical host offered by a provider.

    Offers are not stored: they are synthesised at search time from a machine's
    spare capacity, because a machine can carry several independent rental
    contracts at once (slicing).
    """

    __tablename__ = "machines"

    id = Column(Integer, primary_key=True)
    host_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    machine_key = Column(String(64), unique=True, nullable=False, default=lambda: new_key("mk"))
    hostname = Column(String(255))

    # --- hardware, as reported by the agent ---
    gpu_name = Column(String(64), nullable=False, default="UNKNOWN")
    num_gpus = Column(Integer, nullable=False, default=0)
    gpu_ram_mb = Column(Integer, nullable=False, default=0)
    gpu_arch = Column(String(16), default="nvidia")
    cuda_max_good = Column(Float, default=0.0)
    driver_version = Column(String(32))
    compute_cap = Column(Integer, default=0)
    cpu_name = Column(String(96))
    # amd64 or arm64. An image built for one will not start on the other, so
    # templates carry a cpu_arch filter the way Vast.ai's do.
    cpu_arch = Column(String(16), default="amd64")
    cpu_cores = Column(Integer, default=0)
    cpu_ram_mb = Column(Integer, default=0)
    disk_name = Column(String(96))
    disk_space_gb = Column(Float, default=0.0)
    disk_bw_mbps = Column(Float, default=0.0)
    pcie_bw_gbps = Column(Float, default=0.0)
    inet_down_mbps = Column(Float, default=0.0)
    inet_up_mbps = Column(Float, default=0.0)
    geolocation = Column(String(64))
    public_ipaddr = Column(String(64))
    direct_port_count = Column(Integer, default=0)
    # Whether `docker run --gpus` actually works here. A healthy driver does not
    # imply a working NVIDIA Container Toolkit, and only the latter is rentable.
    gpu_passthrough = Column(Boolean, nullable=False, default=False)
    passthrough_msg = Column(String(255))

    # --- scoring ---
    dlperf = Column(Float, nullable=False, default=0.0)
    reliability = Column(Float, nullable=False, default=1.0)
    verified = Column(Boolean, nullable=False, default=False)

    # --- host-set pricing ---
    dph_base = Column(MONEY, nullable=False, default=0)  # USD per GPU-hour
    storage_cost = Column(MONEY, nullable=False, default=0)  # USD per GB-month
    inet_up_cost = Column(MONEY, nullable=False, default=0)  # USD per TB
    inet_down_cost = Column(MONEY, nullable=False, default=0)  # USD per TB
    min_gpu = Column(Integer, nullable=False, default=1)  # slicing granularity
    # Floor for interruptible bids, per GPU-hour. Below dph_base by convention:
    # the host would rather earn something than idle.
    min_bid = Column(MONEY, nullable=False, default=0)

    listed = Column(Boolean, nullable=False, default=False)
    last_heartbeat = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    host = relationship("User", back_populates="machines")
    instances = relationship("Instance", back_populates="machine")

    HEARTBEAT_TIMEOUT = 60  # seconds before a machine counts as offline

    @property
    def online(self) -> bool:
        if self.last_heartbeat is None:
            return False
        hb = self.last_heartbeat
        if hb.tzinfo is None:
            hb = hb.replace(tzinfo=dt.timezone.utc)
        return (_now() - hb).total_seconds() < self.HEARTBEAT_TIMEOUT

    def gpus_rented(self) -> int:
        return sum(i.num_gpus for i in self.instances if i.holds_capacity)

    def gpus_available(self) -> int:
        return max(0, self.num_gpus - self.gpus_rented())


# How a renter gets into the instance. This is a first-class choice on Vast.ai,
# not a pair of checkboxes, because it decides what the container runs as PID 1
# and which ports have to be open before the rental is useful.
LAUNCH_MODES = ("jupyter", "ssh", "entrypoint")


class Template(Base):
    """A saved stack: what to run, how to reach it, and where it can run.

    Templates also narrow the machine search (`extra_filters`) — an arm64-only
    image should never be offered an amd64 host.
    """

    __tablename__ = "templates"

    id = Column(Integer, primary_key=True)
    name = Column(String(128), nullable=False)
    description = Column(String(255))
    image = Column(String(255), nullable=False)
    onstart = Column(Text)
    ports = Column(JSON, default=list)  # ["8080/tcp", ...]
    env = Column(JSON, default=dict)
    launch_mode = Column(String(16), nullable=False, default="ssh")
    recommended_disk_gb = Column(Float, default=10.0)
    # Search predicates in the same grammar as offer search, applied on top of
    # whatever the renter typed.
    extra_filters = Column(JSON, default=dict)
    recommended = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    @property
    def use_ssh(self) -> bool:
        return self.launch_mode in ("ssh", "jupyter")

    @property
    def use_jupyter(self) -> bool:
        return self.launch_mode == "jupyter"


# Instance lifecycle, mirroring the states the real API exposes.
#   None -> "loading" -> "running"
#   plus "exited" (container died), "unknown" (no heartbeat), "offline" (host gone)
ACTIVE_STATUSES = ("loading", "running", "exited", "unknown", "offline", "stopped")


class Instance(Base):
    __tablename__ = "instances"

    id = Column(Integer, primary_key=True)
    renter_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    machine_id = Column(Integer, ForeignKey("machines.id"), nullable=False)

    num_gpus = Column(Integer, nullable=False, default=1)
    gpu_idxs = Column(JSON, default=list)
    image = Column(String(255), nullable=False)
    disk_gb = Column(Float, nullable=False, default=10.0)
    # Host RAM ceiling for the container, in GB. None means unlimited, which
    # is how a single runaway tenant takes a shared host down with it.
    ram_gb = Column(Float)
    onstart = Column(Text)
    env = Column(JSON, default=dict)
    label = Column(String(128))

    # Requested internal ports, e.g. ["22/tcp", "8080/tcp"].
    ports = Column(JSON, default=list)
    # Realised mapping {"22/tcp": 41022}, filled in by the agent.
    port_map = Column(JSON, default=dict)
    ssh_host = Column(String(64))
    ssh_port = Column(Integer)
    container_id = Column(String(80))
    # Public keys copied in at rental/attach time. The agent writes these to
    # authorized_keys inside the container.
    ssh_keys = Column(JSON, default=list)
    # Log capture is request/response through the heartbeat: the renter asks,
    # the agent attaches the tail on its next tick. There is no inbound path to
    # a host to stream from.
    logs_requested_at = Column(DateTime(timezone=True))
    logs_text = Column(Text)
    logs_at = Column(DateTime(timezone=True))
    # Latest GPU sample from the host agent. NULL = never sampled, which is
    # not the same as idle: an older agent or a simulated GPU reports nothing.
    gpu_util_pct = Column(Float)
    gpu_mem_mb = Column(Integer)
    util_at = Column(DateTime(timezone=True))
    # Start of the current run of samples at or below the idle threshold.
    # NULL = not idle (or never sampled). Turns "quiet at this instant" into
    # "has done nothing for 40 minutes", which is the question that matters.
    idle_since = Column(DateTime(timezone=True))
    volume_id = Column(Integer, ForeignKey("volumes.id"))
    volume_mount = Column(String(255))

    # Interruptible rentals hold their GPUs only while nobody outbids them and
    # no on-demand renter wants the capacity.
    # Reserved contracts pre-pay for a term in exchange for a discount. The
    # prepaid money is escrow, not revenue: it stays the renter's until metered
    # away, so it is held here rather than posted to the ledger up front.
    reserved_until = Column(DateTime(timezone=True))
    reserved_balance = Column(MONEY, nullable=False, default=0)
    reserved_discount = Column(Float, nullable=False, default=0.0)

    is_bid = Column(Boolean, nullable=False, default=False)
    bid_price = Column(MONEY, nullable=False, default=0)  # per GPU-hour
    preempted = Column(Boolean, nullable=False, default=False)

    intended_status = Column(String(16), nullable=False, default="running")
    # When the renter (or the scheduler, on resume) last asked for this to
    # run. The agent compares it with a stopped container's exit time to tell
    # "start it again" apart from "it finished; leave it and stop the meter".
    start_requested_at = Column(DateTime(timezone=True), default=_now)
    actual_status = Column(String(16))
    status_msg = Column(Text)

    # Contract terms are locked at rental time and never re-read from the machine.
    dph_locked = Column(MONEY, nullable=False, default=0)
    storage_cost_locked = Column(MONEY, nullable=False, default=0)
    inet_up_cost_locked = Column(MONEY, nullable=False, default=0)
    inet_down_cost_locked = Column(MONEY, nullable=False, default=0)

    # Metered totals, for reporting.
    cost_compute = Column(MONEY, nullable=False, default=0)
    cost_storage = Column(MONEY, nullable=False, default=0)
    cost_bandwidth = Column(MONEY, nullable=False, default=0)
    # Cumulative counters reported by the agent, and the high-water mark that
    # has already been billed. Bandwidth is charged on the delta between them.
    bytes_up = Column(Numeric(20, 0), nullable=False, default=0)
    bytes_down = Column(Numeric(20, 0), nullable=False, default=0)
    billed_bytes_up = Column(Numeric(20, 0), nullable=False, default=0)
    billed_bytes_down = Column(Numeric(20, 0), nullable=False, default=0)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    started_at = Column(DateTime(timezone=True))
    last_billed_at = Column(DateTime(timezone=True))
    destroyed_at = Column(DateTime(timezone=True))

    renter = relationship("User", back_populates="instances")
    machine = relationship("Machine", back_populates="instances")

    @property
    def holds_capacity(self) -> bool:
        """Does this contract still occupy GPUs?

        A stopped on-demand instance does: the renter paid for exclusivity and
        can restart. A preempted interruptible one does not - releasing its GPUs
        is the whole point of losing the auction - though it keeps its disk, and
        keeps being billed for that storage.
        """
        if self.destroyed_at is not None:
            return False
        return not (self.is_bid and self.preempted)

    @property
    def is_reserved(self) -> bool:
        if self.reserved_until is None:
            return False
        until = self.reserved_until
        if until.tzinfo is None:
            until = until.replace(tzinfo=dt.timezone.utc)
        return until > _now()

    @property
    def priority(self) -> tuple:
        """Ordering for capacity. Higher sorts first.

        On-demand outranks every bid, and among bids the higher price wins;
        ties break by age so an established rental is not churned by a newcomer
        matching its price exactly.
        """
        from decimal import Decimal as _D

        on_demand = 0 if self.is_bid else 1
        return (on_demand, _D(self.bid_price or 0), -(self.id or 0))

    @property
    def bills_compute(self) -> bool:
        """Compute bills only while the container is actually running.

        A preempted interruptible instance is not running, so it stops costing
        compute the moment it loses the auction - that is what the renter is
        buying by accepting interruption.
        """
        return self.destroyed_at is None and self.actual_status == "running"

    @property
    def bills_storage(self) -> bool:
        """Storage bills while the instance exists, running or not."""
        return self.destroyed_at is None


class Volume(Base):
    """Persistent storage that outlives the instance that mounted it.

    Volumes are machine-local, like the real product's: the bytes live on one
    host's disk, so a volume can only be attached to instances on that machine.
    Making them portable would mean a network filesystem and a different
    performance story entirely.
    """

    __tablename__ = "volumes"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    machine_id = Column(Integer, ForeignKey("machines.id"), nullable=False)
    name = Column(String(128))
    size_gb = Column(Float, nullable=False, default=10.0)
    # Locked when the volume is created, like a rental contract: the host cannot
    # reprice storage you have already committed to.
    storage_cost_locked = Column(MONEY, nullable=False, default=0)
    cost_accrued = Column(MONEY, nullable=False, default=0)
    last_billed_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    deleted_at = Column(DateTime(timezone=True))

    @property
    def live(self) -> bool:
        return self.deleted_at is None


class CryptoInvoice(Base):
    """A request to pay. Never, on its own, evidence that payment happened.

    `credited_at` is the idempotency latch: the poller may see a provider
    report "paid" many times, and a webhook may be retried, but credit is
    applied exactly once because the row is only ever credited when this is
    null.
    """

    __tablename__ = "crypto_invoices"

    id = Column(String(40), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    asset = Column(String(8), nullable=False)
    network = Column(String(24), nullable=False)

    amount_usd = Column(MONEY, nullable=False)
    # Amount to send, in the asset's own units, already rate-converted and
    # rounded up. Stored as text: it is a quoted string a wallet must match.
    amount_asset = Column(String(40), nullable=False)
    rate_usd = Column(MONEY, nullable=False)
    rate_source = Column(String(40))

    address = Column(String(120), nullable=False)
    uri = Column(Text, nullable=False)

    status = Column(String(16), nullable=False, default="pending")
    confirmations = Column(Integer, nullable=False, default=0)
    required_confirmations = Column(Integer, nullable=False, default=1)
    txid = Column(String(80))
    received_amount = Column(String(40))

    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    credited_at = Column(DateTime(timezone=True))

    @property
    def expired(self) -> bool:
        exp = self.expires_at
        if exp is None:
            return False
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=dt.timezone.utc)
        return _now() > exp

    @property
    def seconds_remaining(self) -> int:
        exp = self.expires_at
        if exp is None:
            return 0
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=dt.timezone.utc)
        return max(0, int((exp - _now()).total_seconds()))


class Ledger(Base):
    """Double-entry-ish audit trail. Every metering tick writes matching rows.

    A compute charge of $X writes: renter -X, host +X*(1-take), platform +X*take.
    Summing `amount` over all rows for an instance must be zero.
    """

    __tablename__ = "ledger"

    id = Column(Integer, primary_key=True)
    ts = Column(DateTime(timezone=True), nullable=False, default=_now)
    user_id = Column(Integer, ForeignKey("users.id"))
    instance_id = Column(Integer, ForeignKey("instances.id"))
    party = Column(String(16), nullable=False)  # renter | host | platform
    kind = Column(String(16), nullable=False)  # compute|storage|bandwidth|topup|payout
    amount = Column(MONEY, nullable=False)  # signed USD
    note = Column(Text)


Index("ix_ledger_instance", Ledger.instance_id)
Index("ix_ledger_user", Ledger.user_id)
Index("ix_instances_renter", Instance.renter_id)
Index("ix_machines_listed", Machine.listed)
