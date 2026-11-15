"""Endpoints the host daemon talks to.

The agent registers once, then heartbeats. Each heartbeat is also the agent's
work queue: the response carries every instance the control plane wants running
on that machine, and the agent reconciles reality against it. That keeps the
transport a plain request/response loop with no inbound connectivity to hosts,
which matters because hosts sit behind NAT.
"""
import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import current_machine, current_user
from ..db import get_db
from ..models import Instance, Machine, User, new_key

router = APIRouter(prefix="/api/v0", tags=["daemon"])


def _now():
    return dt.datetime.now(dt.timezone.utc)


# GPU utilisation at or below this reads as idle. Write-side source of truth;
# the admin console's detector compares against the same number.
IDLE_GPU_PERCENT = 5.0


def record_gpu_sample(inst: Instance, util: float | None, mem: int | None, now) -> None:
    """Store one utilisation sample and maintain the idle-run start.

    A single sample only says the GPU is quiet *now*. `idle_since` is the
    start of the unbroken run of quiet samples, so "idle for 40 minutes" is a
    measurement rather than a guess, and an install that touches CUDA every
    few minutes never reads as abandoned.
    """
    if util is None:
        return  # not sampled: unknown, not idle
    inst.gpu_util_pct = util
    inst.gpu_mem_mb = mem
    inst.util_at = now
    inst.idle_since = None if util > IDLE_GPU_PERCENT else (inst.idle_since or now)


class IdentifyIn(BaseModel):
    hostname: str | None = None
    machine_key: str | None = None


@router.post("/daemon/identify/")
def identify(
    body: IdentifyIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Claim or re-claim a machine for a host account.

    Called by the installer with the host's user API key. Returns a machine key
    that the daemon uses for every subsequent call, so the user's API key never
    has to live on a rented box.
    """
    if not user.is_host:
        user.is_host = True

    machine = None
    if body.machine_key:
        machine = (
            db.query(Machine).filter(Machine.machine_key == body.machine_key).one_or_none()
        )
        if machine and machine.host_id != user.id:
            raise HTTPException(403, "machine belongs to another host")

    if machine is None and body.hostname:
        # Reclaim rather than duplicate. An agent that lost its state dir — a
        # reinstall, a wiped /var/lib, a fresh container — is still the same
        # physical box, and minting a new row each time buries the live machine
        # under its own ghosts. Only rows with no live rental are reclaimable,
        # so an active contract can never be silently re-pointed at.
        candidate = (
            db.query(Machine)
            .filter(Machine.host_id == user.id, Machine.hostname == body.hostname)
            .order_by(Machine.id.desc())
            .first()
        )
        if candidate is not None and candidate.gpus_rented() == 0:
            machine = candidate
            # The old key is void: whoever held it can no longer drive this box.
            machine.machine_key = new_key("mk")

    if machine is None:
        machine = Machine(host_id=user.id, hostname=body.hostname)
        db.add(machine)

    machine.hostname = body.hostname or machine.hostname
    machine.last_heartbeat = _now()
    db.commit()
    db.refresh(machine)
    return {
        "success": True,
        "machine_id": machine.id,
        "machine_key": machine.machine_key,
    }


class HardwareIn(BaseModel):
    gpu_name: str
    num_gpus: int
    gpu_ram_mb: int
    gpu_arch: str = "nvidia"
    cuda_max_good: float = 0.0
    driver_version: str | None = None
    compute_cap: int = 0
    cpu_name: str | None = None
    cpu_arch: str = "amd64"
    cpu_cores: int = 0
    cpu_ram_mb: int = 0
    disk_name: str | None = None
    disk_space_gb: float = 0.0
    disk_bw_mbps: float = 0.0
    pcie_bw_gbps: float = 0.0
    inet_down_mbps: float = 0.0
    inet_up_mbps: float = 0.0
    geolocation: str | None = None
    public_ipaddr: str | None = None
    direct_port_count: int = 0
    dlperf: float = 0.0
    gpu_passthrough: bool = False
    passthrough_msg: str | None = None


@router.put("/daemon/hardware/")
def report_hardware(
    hw: HardwareIn,
    machine: Machine = Depends(current_machine),
    db: Session = Depends(get_db),
):
    """Agent reports what it found via nvidia-smi and its self-test."""
    for field, value in hw.model_dump().items():
        setattr(machine, field, value)
    machine.last_heartbeat = _now()

    from ..verification import evaluate

    reasons = evaluate(machine)
    # A machine that cannot pass GPUs through is pulled from the market
    # immediately rather than waiting for a renter to discover it.
    if reasons and machine.listed and not machine.gpu_passthrough:
        machine.listed = False
    db.commit()
    return {
        "success": True,
        "verified": machine.verified,
        "dlperf": machine.dlperf,
        "reliability": machine.reliability,
        "unmet_requirements": reasons,
    }


class InstanceReport(BaseModel):
    id: int
    actual_status: str
    container_id: str | None = None
    port_map: dict = Field(default_factory=dict)
    ssh_port: int | None = None
    status_msg: str | None = None
    bytes_up: int = 0
    bytes_down: int = 0
    logs: str | None = None
    # None means "not sampled" (no nvidia-smi, simulated GPU, older agent);
    # that is unknown, not idle.
    gpu_util_pct: float | None = None
    gpu_mem_mb: int | None = None


class HeartbeatIn(BaseModel):
    instances: list[InstanceReport] = Field(default_factory=list)


@router.post("/daemon/heartbeat/")
def heartbeat(
    body: HeartbeatIn,
    machine: Machine = Depends(current_machine),
    db: Session = Depends(get_db),
):
    """Agent pushes container state, and receives its desired state back."""
    machine.last_heartbeat = _now()

    reported = {r.id: r for r in body.instances}
    for inst in machine.instances:
        if inst.destroyed_at is not None:
            continue
        r = reported.get(inst.id)
        if r is None:
            continue
        inst.actual_status = r.actual_status
        # The control plane owns the explanation when it deliberately stopped an
        # instance. An agent report that raced that decision must not overwrite
        # "preempted" with a stale launch error the renter cannot act on.
        if not (inst.preempted and inst.intended_status == "stopped"):
            inst.status_msg = r.status_msg
        if r.container_id:
            inst.container_id = r.container_id
        if r.port_map:
            inst.port_map = r.port_map
        if r.ssh_port:
            inst.ssh_port = r.ssh_port
            inst.ssh_host = machine.public_ipaddr
        if r.bytes_up:
            inst.bytes_up = r.bytes_up
        if r.bytes_down:
            inst.bytes_down = r.bytes_down
        record_gpu_sample(inst, r.gpu_util_pct, r.gpu_mem_mb, _now())
        if r.logs is not None:
            inst.logs_text = r.logs[-40000:]
            inst.logs_at = _now()
            inst.logs_requested_at = None  # request satisfied
        if r.actual_status == "running" and inst.started_at is None:
            inst.started_at = _now()
            inst.last_billed_at = _now()

    # Anything the agent did not mention, but that we believe is live, is unknown.
    for inst in machine.instances:
        if (
            inst.destroyed_at is None
            and inst.id not in reported
            and inst.actual_status in ("running", "loading")
        ):
            inst.actual_status = "unknown"
            inst.status_msg = "no report from host agent"

    db.commit()

    desired = []
    for inst in machine.instances:
        if inst.destroyed_at is not None:
            continue
        asked = inst.start_requested_at or inst.created_at
        if asked is not None and asked.tzinfo is None:
            asked = asked.replace(tzinfo=dt.timezone.utc)
        desired.append(
            {
                "id": inst.id,
                "intended_status": inst.intended_status,
                # Unix time of the latest request to run. A container that
                # stopped after this did so on its own and stays stopped.
                "start_after": asked.timestamp() if asked else 0.0,
                "image": inst.image,
                "num_gpus": inst.num_gpus,
                "gpu_idxs": inst.gpu_idxs or [],
                "disk_gb": inst.disk_gb,
                "ram_gb": inst.ram_gb,
                "env": inst.env or {},
                "ports": inst.ports or [],
                "onstart": inst.onstart,
                "label": inst.label,
                "ssh_keys": inst.ssh_keys or [],
                "want_logs": inst.logs_requested_at is not None,
                "volume_id": inst.volume_id,
                "volume_mount": inst.volume_mount,
                "launch_mode": (inst.env or {}).get("VASTRE_LAUNCH_MODE", "entrypoint"),
            }
        )
    return {"success": True, "desired": desired, "machine_id": machine.id}
