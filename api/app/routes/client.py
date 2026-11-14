"""Renter-facing API: search, instances, templates, billing."""
import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import billing, search
from ..auth import current_user
from ..db import get_db
from ..models import Instance, Ledger, Machine, Template, User

router = APIRouter(prefix="/api/v0", tags=["client"])

MAX_PORTS_PER_INSTANCE = 64  # matches the real per-container limit


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _f(x) -> float:
    return float(Decimal(x or 0))


# ----------------------------------------------------------------- accounts --
@router.get("/users/current/")
def show_user(user: User = Depends(current_user)):
    return {
        "id": user.id,
        "email": user.email,
        "credit": _f(user.credit),
        "earnings": _f(user.earnings),
        "is_host": user.is_host,
        "api_key": user.api_key,
    }


class TopupIn(BaseModel):
    amount: float = Field(gt=0, le=100000)
    # Stripe test mode: a real integration would confirm a PaymentIntent here.
    payment_intent: str | None = None


@router.post("/users/current/credit/")
def add_credit(
    body: TopupIn, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    amount = billing.topup(
        db, user, Decimal(str(body.amount)), note=body.payment_intent or "test-mode top-up"
    )
    db.commit()
    return {"success": True, "added": float(amount), "credit": _f(user.credit)}


# ------------------------------------------------------------------- offers --
@router.post("/bundles/")
@router.get("/bundles/")
def search_offers(
    q: dict | None = Body(default=None),
    limit: int = Query(default=64, ge=1, le=1000),
    disk: float = Query(default=10.0, gt=0),
    db: Session = Depends(get_db),
):
    """Search available offers. Body is the same query grammar the CLI uses."""
    query = dict(q or {})
    order = query.pop("order", None)
    limit = int(query.pop("limit", limit) or limit)
    try:
        offers = search.search_offers(db, query, order=order, limit=limit, disk_gb=disk)
    except search.QueryError as e:
        raise HTTPException(400, str(e))
    return {"success": True, "offers": offers}


@router.get("/gpu_names/unique/")
def gpu_names(db: Session = Depends(get_db)):
    names = sorted(
        {m.gpu_name for m in db.query(Machine).filter(Machine.listed.is_(True)).all()}
    )
    return {"success": True, "gpu_names": names}


# ---------------------------------------------------------------- templates --
@router.get("/template/")
def list_templates(db: Session = Depends(get_db)):
    rows = db.query(Template).all()
    return {
        "success": True,
        "templates": [
            {
                "id": t.id,
                "name": t.name,
                "image": t.image,
                "onstart": t.onstart,
                "ports": t.ports or [],
                "env": t.env or {},
                "description": t.description,
                "launch_mode": t.launch_mode,
                "use_ssh": t.use_ssh,
                "use_jupyter": t.use_jupyter,
                "extra_filters": t.extra_filters or {},
                "recommended": t.recommended,
                "recommended_disk_gb": t.recommended_disk_gb,
            }
            for t in rows
        ],
    }


# ---------------------------------------------------------------- instances --
class CreateInstanceIn(BaseModel):
    machine_id: int
    num_gpus: int = 1
    image: str | None = None
    template_id: int | None = None
    disk_gb: float = 10.0
    onstart: str | None = None
    env: dict = Field(default_factory=dict)
    ports: list[str] = Field(default_factory=list)
    label: str | None = None
    ssh: bool = True
    jupyter: bool = False


def instance_json(inst: Instance, machine: Machine | None = None) -> dict:
    m = machine or inst.machine
    return {
        "id": inst.id,
        "machine_id": inst.machine_id,
        "actual_status": inst.actual_status,
        "intended_status": inst.intended_status,
        "status_msg": inst.status_msg,
        "num_gpus": inst.num_gpus,
        "gpu_idxs": inst.gpu_idxs or [],
        "gpu_name": m.gpu_name if m else None,
        "image": inst.image,
        "disk_gb": inst.disk_gb,
        "label": inst.label,
        "ports": inst.ports or [],
        "port_map": inst.port_map or {},
        "ssh_host": inst.ssh_host,
        "ssh_port": inst.ssh_port,
        "dph_total": _f(inst.dph_locked),
        "storage_cost": _f(inst.storage_cost_locked),
        "cost_compute": _f(inst.cost_compute),
        "cost_storage": _f(inst.cost_storage),
        "cost_bandwidth": _f(inst.cost_bandwidth),
        "cost_total": _f(
            Decimal(inst.cost_compute) + Decimal(inst.cost_storage) + Decimal(inst.cost_bandwidth)
        ),
        "created_at": inst.created_at.isoformat() if inst.created_at else None,
        "started_at": inst.started_at.isoformat() if inst.started_at else None,
        "destroyed_at": inst.destroyed_at.isoformat() if inst.destroyed_at else None,
    }


@router.put("/instances/")
def create_instance(
    body: CreateInstanceIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    machine = db.get(Machine, body.machine_id)
    if machine is None or not machine.listed:
        raise HTTPException(404, "no such offer")
    if not machine.online:
        raise HTTPException(409, "machine is offline")

    template = db.get(Template, body.template_id) if body.template_id else None
    image = body.image or (template.image if template else None)
    if not image:
        raise HTTPException(400, "an image or template_id is required")

    n = int(body.num_gpus)
    if n <= 0:
        raise HTTPException(400, "num_gpus must be positive")
    if n % max(1, machine.min_gpu) != 0:
        raise HTTPException(
            400, f"machine rents in multiples of {machine.min_gpu} GPUs"
        )
    if n > machine.gpus_available():
        raise HTTPException(409, f"only {machine.gpus_available()} GPUs free")

    if Decimal(user.credit) <= 0:
        raise HTTPException(402, "no prepaid credit; top up before renting")

    # Ports: template ports, plus explicit ones, plus 22 when SSH is requested.
    ports = list(template.ports or []) if template else []
    ports += list(body.ports or [])
    if body.ssh or (template.use_ssh if template else False):
        ports.append("22/tcp")
    if body.jupyter or (template.use_jupyter if template else False):
        ports.append("8080/tcp")
    ports = sorted({p if "/" in p else f"{p}/tcp" for p in ports})
    if len(ports) > MAX_PORTS_PER_INSTANCE:
        raise HTTPException(400, f"at most {MAX_PORTS_PER_INSTANCE} ports per instance")

    env = dict(template.env or {}) if template else {}
    env.update(body.env or {})
    if template:
        env.setdefault("VASTRE_LAUNCH_MODE", template.launch_mode)

    # Allocate specific GPU indices so the agent can pin them.
    taken = {
        idx
        for other in machine.instances
        if other.holds_capacity
        for idx in (other.gpu_idxs or [])
    }
    free = [i for i in range(machine.num_gpus) if i not in taken][:n]
    if len(free) < n:
        raise HTTPException(409, "GPU capacity changed; retry")

    disk_gb = float(body.disk_gb or (template.recommended_disk_gb if template else 10.0))

    inst = Instance(
        renter_id=user.id,
        machine_id=machine.id,
        num_gpus=n,
        gpu_idxs=free,
        image=image,
        disk_gb=disk_gb,
        onstart=body.onstart or (template.onstart if template else None),
        env=env,
        ports=ports,
        label=body.label,
        intended_status="running",
        actual_status=None,
        # Terms are locked here and never re-read from the machine afterwards.
        dph_locked=Decimal(machine.dph_base) * n,
        storage_cost_locked=Decimal(machine.storage_cost),
        inet_up_cost_locked=Decimal(machine.inet_up_cost),
        inet_down_cost_locked=Decimal(machine.inet_down_cost),
        ssh_host=machine.public_ipaddr,
    )
    db.add(inst)
    db.commit()
    db.refresh(inst)
    return {"success": True, "new_contract": inst.id, "instance": instance_json(inst, machine)}


@router.get("/instances/")
def list_instances(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(Instance)
        .filter(Instance.renter_id == user.id, Instance.destroyed_at.is_(None))
        .order_by(Instance.id.desc())
        .all()
    )
    return {"success": True, "instances": [instance_json(i) for i in rows]}


def _owned(db, instance_id: int, user: User) -> Instance:
    inst = db.get(Instance, instance_id)
    if inst is None or inst.renter_id != user.id:
        raise HTTPException(404, "no such instance")
    return inst


@router.get("/instances/{instance_id}/")
def show_instance(
    instance_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    return {"success": True, "instances": instance_json(_owned(db, instance_id, user))}


class ManageIn(BaseModel):
    state: str  # running | stopped


@router.put("/instances/{instance_id}/")
def manage_instance(
    instance_id: int,
    body: ManageIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    inst = _owned(db, instance_id, user)
    if inst.destroyed_at is not None:
        raise HTTPException(409, "instance is destroyed")
    if body.state not in ("running", "stopped"):
        raise HTTPException(400, "state must be 'running' or 'stopped'")
    if body.state == "running" and Decimal(user.credit) <= 0:
        raise HTTPException(402, "no prepaid credit")
    inst.intended_status = body.state
    inst.status_msg = None
    db.commit()
    return {"success": True, "instance": instance_json(inst)}


@router.delete("/instances/{instance_id}/")
def destroy_instance(
    instance_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    inst = _owned(db, instance_id, user)
    if inst.destroyed_at is None:
        # Settle the final partial second before releasing the contract.
        billing.meter_instance(db, inst)
        inst.intended_status = "destroyed"
        inst.destroyed_at = _now()
        inst.actual_status = None
        db.commit()
    return {"success": True, "destroyed": inst.id}


# ------------------------------------------------------------------ billing --
@router.get("/instances/{instance_id}/connect/")
def connect_info(
    instance_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Everything needed to actually get into a running instance.

    A port table is not a connection. This returns the command to paste and the
    URLs to click, which is the difference between an instance a renter can use
    and one they can only look at.
    """
    inst = _owned(db, instance_id, user)
    machine = db.get(Machine, inst.machine_id)
    port_map = inst.port_map or {}
    host = inst.ssh_host or machine.public_ipaddr

    apps = []
    for internal, external in sorted(port_map.items()):
        port = internal.split("/")[0]
        if port == "22":
            continue
        label = {
            "8080": "Jupyter",
            "6006": "TensorBoard",
            "1111": "Instance Portal",
            "8000": "vLLM (OpenAI API)",
            "11434": "Ollama API",
        }.get(port, f"Port {port}")
        apps.append(
            {
                "name": label,
                "internal_port": internal,
                "external_port": external,
                "url": f"http://{host}:{external}",
            }
        )

    ssh_port = inst.ssh_port
    ssh_command = None
    ssh_with_tunnel = None
    if ssh_port:
        ssh_command = f"ssh -p {ssh_port} root@{host}"
        # Pre-bake a tunnel for the first web app so it works on connect, the
        # way Vast.ai's "Proxy SSH Connect" string does.
        web = next((a for a in apps if a["internal_port"].endswith("/tcp")), None)
        if web:
            wp = web["internal_port"].split("/")[0]
            ssh_with_tunnel = f"{ssh_command} -L {wp}:localhost:{wp}"

    ready = inst.actual_status == "running"
    return {
        "success": True,
        "instance_id": inst.id,
        "status": inst.actual_status,
        "ready": ready,
        "launch_mode": (inst.env or {}).get("VASTRE_LAUNCH_MODE", "entrypoint"),
        "host": host,
        "ssh_port": ssh_port,
        "ssh_command": ssh_command,
        "ssh_command_with_tunnel": ssh_with_tunnel,
        "apps": apps,
        "note": (
            None
            if ready
            else "The instance is not running yet; ports appear once the agent starts it."
        ),
    }


@router.get("/instances/{instance_id}/charges/")
def instance_charges(
    instance_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    inst = _owned(db, instance_id, user)
    rows = (
        db.query(Ledger)
        .filter(Ledger.instance_id == inst.id)
        .order_by(Ledger.id)
        .all()
    )
    return {
        "success": True,
        "charges": [
            {
                "ts": r.ts.isoformat(),
                "party": r.party,
                "kind": r.kind,
                "amount": _f(r.amount),
                "note": r.note,
            }
            for r in rows
        ],
    }


@router.get("/billing/")
def billing_summary(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(Ledger)
        .filter(Ledger.user_id == user.id)
        .order_by(Ledger.id.desc())
        .limit(200)
        .all()
    )
    spend = sum(
        Decimal(r.amount) for r in rows if r.party == "renter" and r.kind != "topup"
    )
    return {
        "success": True,
        "credit": _f(user.credit),
        "earnings": _f(user.earnings),
        "recent_spend": _f(-spend),
        "entries": [
            {
                "ts": r.ts.isoformat(),
                "kind": r.kind,
                "party": r.party,
                "amount": _f(r.amount),
                "instance_id": r.instance_id,
                "note": r.note,
            }
            for r in rows
        ],
    }
