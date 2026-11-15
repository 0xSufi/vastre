"""Host-facing API: list machines, set pricing, unlist."""
import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import current_host
from ..db import get_db
from ..models import Machine, User
from ..verification import unmet_requirements

router = APIRouter(prefix="/api/v0", tags=["host"])


def _f(x) -> float:
    return float(Decimal(x or 0))


def machine_json(m: Machine) -> dict:
    return {
        "id": m.id,
        "hostname": m.hostname,
        "gpu_name": m.gpu_name,
        "num_gpus": m.num_gpus,
        "gpus_rented": m.gpus_rented(),
        "gpus_available": m.gpus_available(),
        "gpu_ram_mb": m.gpu_ram_mb,
        "cpu_name": m.cpu_name,
        "cpu_arch": m.cpu_arch or "amd64",
        "cpu_cores": m.cpu_cores,
        "cpu_ram_mb": m.cpu_ram_mb,
        "disk_space_gb": m.disk_space_gb,
        "inet_down_mbps": m.inet_down_mbps,
        "inet_up_mbps": m.inet_up_mbps,
        "cuda_max_good": m.cuda_max_good,
        "driver_version": m.driver_version,
        "geolocation": m.geolocation,
        "public_ipaddr": m.public_ipaddr,
        "direct_port_count": m.direct_port_count,
        "dlperf": m.dlperf,
        "reliability": m.reliability,
        "verified": m.verified,
        "gpu_passthrough": m.gpu_passthrough,
        "passthrough_msg": m.passthrough_msg,
        "listed": m.listed,
        "online": m.online,
        "dph_base": _f(m.dph_base),
        "storage_cost": _f(m.storage_cost),
        "inet_up_cost": _f(m.inet_up_cost),
        "inet_down_cost": _f(m.inet_down_cost),
        "min_gpu": m.min_gpu,
        "min_bid": _f(m.min_bid),
        "last_heartbeat": m.last_heartbeat.isoformat() if m.last_heartbeat else None,
        "seconds_since_heartbeat": (
            None if m.last_heartbeat is None
            else int((dt.datetime.now(dt.timezone.utc) - (
                m.last_heartbeat if m.last_heartbeat.tzinfo
                else m.last_heartbeat.replace(tzinfo=dt.timezone.utc))).total_seconds())
        ),
        "unmet_requirements": unmet_requirements(m),
    }


@router.get("/machines/")
def show_machines(host: User = Depends(current_host), db: Session = Depends(get_db)):
    rows = db.query(Machine).filter(Machine.host_id == host.id).all()
    # Online first, then most-recently-seen. A host with a long history should
    # open on the machines that are actually earning, not on its oldest row.
    rows.sort(
        key=lambda m: (m.online, m.last_heartbeat or dt.datetime.min.replace(tzinfo=dt.timezone.utc)),
        reverse=True,
    )
    return {
        "success": True,
        "machines": [machine_json(m) for m in rows],
        "online": sum(1 for m in rows if m.online),
        "total": len(rows),
    }


class ListMachineIn(BaseModel):
    dph_base: float = Field(ge=0)
    storage_cost: float = Field(default=0.10, ge=0)  # USD per GB-month
    inet_up_cost: float = Field(default=0.0, ge=0)  # USD per TB
    inet_down_cost: float = Field(default=0.0, ge=0)  # USD per TB
    min_gpu: int = Field(default=1, ge=1)
    min_bid: float = Field(default=0.0, ge=0)  # floor for interruptible bids


def _owned(db, machine_id: int, host: User) -> Machine:
    m = db.get(Machine, machine_id)
    if m is None or m.host_id != host.id:
        raise HTTPException(404, "no such machine")
    return m


@router.put("/machines/{machine_id}/asks/")
def list_machine(
    machine_id: int,
    body: ListMachineIn,
    host: User = Depends(current_host),
    db: Session = Depends(get_db),
):
    """Publish an offer for this machine at the given price."""
    m = _owned(db, machine_id, host)
    if m.num_gpus <= 0:
        raise HTTPException(409, "machine has not reported hardware yet")
    if body.min_gpu > m.num_gpus:
        raise HTTPException(400, "min_gpu exceeds the machine's GPU count")

    # Refuse to publish an offer for GPUs the host cannot actually hand to a
    # container. Unlisting on the next hardware report is not enough on its own:
    # without this, a host can simply re-list and keep selling until the next
    # heartbeat lands.
    from ..verification import ALLOW_NO_PASSTHROUGH

    if not m.gpu_passthrough and not ALLOW_NO_PASSTHROUGH:
        raise HTTPException(
            409,
            "cannot list: GPU passthrough is not working on this machine "
            f"({m.passthrough_msg or 'unknown'}). Install the NVIDIA Container "
            "Toolkit and run `nvidia-ctk runtime configure --runtime=docker`.",
        )

    m.dph_base = Decimal(str(body.dph_base))
    m.storage_cost = Decimal(str(body.storage_cost))
    m.inet_up_cost = Decimal(str(body.inet_up_cost))
    m.inet_down_cost = Decimal(str(body.inet_down_cost))
    m.min_gpu = body.min_gpu
    m.min_bid = Decimal(str(body.min_bid))
    m.listed = True
    db.commit()
    return {"success": True, "machine": machine_json(m)}


@router.delete("/machines/{machine_id}/asks/")
def unlist_machine(
    machine_id: int, host: User = Depends(current_host), db: Session = Depends(get_db)
):
    """Stop accepting new rentals. Existing contracts are honoured to term."""
    m = _owned(db, machine_id, host)
    m.listed = False
    db.commit()
    return {"success": True, "machine_id": m.id, "active_contracts": m.gpus_rented()}


@router.get("/machines/{machine_id}/earnings/")
def machine_earnings(
    machine_id: int, host: User = Depends(current_host), db: Session = Depends(get_db)
):
    from ..models import Ledger

    m = _owned(db, machine_id, host)
    rows = (
        db.query(Ledger)
        .filter(Ledger.user_id == host.id, Ledger.party == "host")
        .order_by(Ledger.id.desc())
        .limit(200)
        .all()
    )
    return {
        "success": True,
        "machine_id": m.id,
        "earnings_total": _f(host.earnings),
        "entries": [
            {
                "ts": r.ts.isoformat(),
                "kind": r.kind,
                "amount": _f(r.amount),
                "instance_id": r.instance_id,
            }
            for r in rows
        ],
    }
