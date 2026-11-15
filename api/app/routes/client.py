"""Renter-facing API: search, instances, templates, billing."""
import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import billing, crypto, scheduler, search
from ..auth import current_user
from ..db import get_db
from ..models import ApiKey, CryptoInvoice, Instance, Ledger, Machine, ROLE_RANK, ROLES, SSHKey, Team, TeamMember, Template, User, Volume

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


# ------------------------------------------------------------ crypto top-up --
PROVIDER = crypto.MockProvider()


def invoice_json(inv: CryptoInvoice) -> dict:
    return {
        "id": inv.id,
        "asset": inv.asset,
        "network": inv.network,
        "amount_usd": _f(inv.amount_usd),
        "amount_asset": inv.amount_asset,
        "rate_usd": _f(inv.rate_usd),
        "rate_source": inv.rate_source,
        "address": inv.address,
        "uri": inv.uri,
        "status": inv.status,
        "confirmations": inv.confirmations,
        "required_confirmations": inv.required_confirmations,
        "txid": inv.txid,
        "credited": inv.credited_at is not None,
        "expires_at": inv.expires_at.isoformat() if inv.expires_at else None,
        "seconds_remaining": inv.seconds_remaining,
    }


def settle(db, inv: CryptoInvoice) -> bool:
    """Advance an invoice and apply credit if the provider confirmed it.

    This is the ONLY path that mints credit, and it is idempotent twice over:
    the provider reports a terminal state repeatedly, and `credited_at` means
    a second attempt is a no-op. A client can ask for an invoice; it can never
    assert that one was paid.
    """
    PROVIDER.advance(inv, _now())
    if inv.status != "paid" or inv.credited_at is not None:
        db.commit()
        return False

    user = db.get(User, inv.user_id)
    amount = billing.q(Decimal(inv.amount_usd))
    user.credit = billing.q(Decimal(user.credit) + amount)
    inv.credited_at = _now()
    db.add(
        Ledger(
            user_id=user.id,
            instance_id=None,
            party="renter",
            kind="topup",
            amount=amount,
            note=f"crypto {inv.amount_asset} {inv.asset} on {inv.network} ({inv.id})",
        )
    )
    db.commit()
    return True


@router.get("/crypto/assets/")
def crypto_assets():
    """Asset catalogue. Pick an asset, then a network underneath it."""
    return {
        "success": True,
        "assets": crypto.ASSETS,
        "rates": {k: float(v) for k, v in crypto.STATIC_RATES.items()},
        "rates_as_of": crypto.STATIC_RATES_AS_OF,
        "rates_are_live": False,
        "note": (
            "Rates are a static table, not a live feed. A real deployment must "
            "plug in a live source: a stale quote loses money on a volatile rail."
        ),
    }


class CryptoInvoiceIn(BaseModel):
    amount_usd: float = Field(gt=0, le=100000)
    asset: str
    network: str


@router.post("/users/current/payment-crypto/")
def create_crypto_invoice(
    body: CryptoInvoiceIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    asset = crypto.find_asset(body.asset)
    if asset is None:
        raise HTTPException(400, f"unknown asset {body.asset!r}")
    net = crypto.find_network(asset, body.network)
    if net is None:
        raise HTTPException(
            400,
            f"{body.asset} is not available on {body.network!r}; "
            f"try one of {', '.join(n['id'] for n in asset['networks'])}",
        )

    rate = crypto.usd_per_unit(body.asset)
    usd = Decimal(str(body.amount_usd))
    amount_asset = crypto.quote_amount(usd, rate, body.asset)
    iid = crypto.new_invoice_id()
    address = crypto.mock_address(body.asset, body.network, iid)

    inv = CryptoInvoice(
        id=iid,
        user_id=user.id,
        asset=body.asset,
        network=body.network,
        amount_usd=usd,
        amount_asset=amount_asset,
        rate_usd=rate,
        rate_source=f"static({crypto.STATIC_RATES_AS_OF})",
        address=address,
        uri=crypto.payment_uri(body.asset, body.network, address, amount_asset),
        status="pending",
        required_confirmations=net["confirmations"],
        expires_at=_now() + dt.timedelta(minutes=crypto.INVOICE_TTL_MINUTES),
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)
    return {"success": True, "invoice": invoice_json(inv), "network": net}


@router.get("/users/current/payment-crypto/")
def list_crypto_invoices(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(CryptoInvoice)
        .filter(CryptoInvoice.user_id == user.id)
        .order_by(CryptoInvoice.created_at.desc())
        .limit(25)
        .all()
    )
    for inv in rows:
        settle(db, inv)
    return {"success": True, "invoices": [invoice_json(i) for i in rows]}


@router.get("/users/current/payment-crypto/{invoice_id}/")
def show_crypto_invoice(
    invoice_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    inv = db.get(CryptoInvoice, invoice_id)
    if inv is None or inv.user_id != user.id:
        raise HTTPException(404, "no such invoice")
    settle(db, inv)
    db.refresh(inv)
    return {"success": True, "invoice": invoice_json(inv), "credit": _f(user.credit)}


@router.delete("/users/current/payment-crypto/{invoice_id}/")
def cancel_crypto_invoice(
    invoice_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    inv = db.get(CryptoInvoice, invoice_id)
    if inv is None or inv.user_id != user.id:
        raise HTTPException(404, "no such invoice")
    if inv.status == "paid":
        raise HTTPException(409, "already paid; it cannot be cancelled")
    inv.status = "cancelled"
    db.commit()
    return {"success": True, "cancelled": invoice_id}


# -------------------------------------------------------------- api keys --
class ApiKeyIn(BaseModel):
    name: str | None = None
    scope: str = "full"


@router.get("/auth/apikeys/")
def list_api_keys(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(ApiKey)
        .filter(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .order_by(ApiKey.id)
        .all()
    )
    return {
        "success": True,
        "api_keys": [
            {
                "id": k.id,
                "name": k.name,
                "scope": k.scope,
                # Never echo a key after creation; show enough to identify it.
                "key_preview": f"{k.key[:11]}…{k.key[-4:]}",
                "created_at": k.created_at.isoformat() if k.created_at else None,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            }
            for k in rows
        ],
    }


@router.post("/auth/apikeys/")
def create_api_key(
    body: ApiKeyIn, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Mint a scoped key. This is the only time its value is returned."""
    if body.scope not in ("full", "readonly"):
        raise HTTPException(400, "scope must be 'full' or 'readonly'")
    key = ApiKey(user_id=user.id, name=body.name, scope=body.scope)
    db.add(key)
    db.commit()
    db.refresh(key)
    return {
        "success": True,
        "api_key": {"id": key.id, "name": key.name, "scope": key.scope, "key": key.key},
        "note": "Store this now. It is not shown again.",
    }


@router.delete("/auth/apikeys/{key_id}/")
def revoke_api_key(
    key_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    key = db.get(ApiKey, key_id)
    if key is None or key.user_id != user.id or not key.live:
        raise HTTPException(404, "no such key")
    key.revoked_at = _now()
    db.commit()
    return {"success": True, "revoked": key_id}


# ----------------------------------------------------------------- teams --
class TeamIn(BaseModel):
    name: str


class MemberIn(BaseModel):
    email: str
    role: str = "member"


def _team_role(db, team_id: int, user_id: int) -> str | None:
    team = db.get(Team, team_id)
    if team is None:
        return None
    if team.owner_id == user_id:
        return "owner"
    m = (
        db.query(TeamMember)
        .filter(TeamMember.team_id == team_id, TeamMember.user_id == user_id)
        .one_or_none()
    )
    return m.role if m else None


def _require_role(db, team_id: int, user: User, minimum: str) -> Team:
    role = _team_role(db, team_id, user.id)
    if role is None:
        raise HTTPException(404, "no such team")
    if ROLE_RANK[role] < ROLE_RANK[minimum]:
        raise HTTPException(
            403, f"this action needs the {minimum} role or higher; you are {role}"
        )
    return db.get(Team, team_id)


@router.get("/team/")
def list_teams(user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned = db.query(Team).filter(Team.owner_id == user.id).all()
    joined = (
        db.query(Team)
        .join(TeamMember, TeamMember.team_id == Team.id)
        .filter(TeamMember.user_id == user.id)
        .all()
    )
    seen, out = set(), []
    for t in owned + joined:
        if t.id in seen:
            continue
        seen.add(t.id)
        out.append({"id": t.id, "name": t.name, "role": _team_role(db, t.id, user.id)})
    return {"success": True, "teams": out}


@router.post("/team/")
def create_team(
    body: TeamIn, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    team = Team(name=body.name, owner_id=user.id)
    db.add(team)
    db.commit()
    db.refresh(team)
    return {"success": True, "team": {"id": team.id, "name": team.name, "role": "owner"}}


@router.get("/team/{team_id}/members/")
def list_members(
    team_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    _require_role(db, team_id, user, "viewer")
    team = db.get(Team, team_id)
    rows = db.query(TeamMember).filter(TeamMember.team_id == team_id).all()
    owner = db.get(User, team.owner_id)
    members = [{"email": owner.email, "role": "owner", "id": None}]
    for m in rows:
        u = db.get(User, m.user_id)
        members.append({"id": m.id, "email": u.email if u else "?", "role": m.role})
    return {"success": True, "members": members}


@router.post("/team/{team_id}/members/")
def add_member(
    team_id: int,
    body: MemberIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    _require_role(db, team_id, user, "admin")
    if body.role not in ROLES or body.role == "owner":
        raise HTTPException(400, f"role must be one of {', '.join(r for r in ROLES if r != 'owner')}")
    target = db.query(User).filter(User.email == body.email).one_or_none()
    if target is None:
        raise HTTPException(404, "no account with that email")
    existing = (
        db.query(TeamMember)
        .filter(TeamMember.team_id == team_id, TeamMember.user_id == target.id)
        .one_or_none()
    )
    if existing:
        existing.role = body.role
    else:
        db.add(TeamMember(team_id=team_id, user_id=target.id, role=body.role))
    db.commit()
    return {"success": True, "email": target.email, "role": body.role}


@router.delete("/team/{team_id}/members/{member_id}/")
def remove_member(
    team_id: int,
    member_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    _require_role(db, team_id, user, "admin")
    m = db.get(TeamMember, member_id)
    if m is None or m.team_id != team_id:
        raise HTTPException(404, "no such member")
    db.delete(m)
    db.commit()
    return {"success": True, "removed": member_id}


# ---------------------------------------------------------------- ssh keys --
class SSHKeyIn(BaseModel):
    public_key: str
    name: str | None = None


def _valid_public_key(text: str) -> bool:
    parts = (text or "").strip().split()
    return (
        len(parts) >= 2
        and parts[0].startswith(("ssh-", "ecdsa-", "sk-"))
        and len(parts[1]) > 20
    )


def ssh_key_json(k: SSHKey) -> dict:
    return {
        "id": k.id,
        "name": k.name,
        "public_key": k.public_key,
        "fingerprint": k.fingerprint,
        "created_at": k.created_at.isoformat() if k.created_at else None,
    }


@router.get("/ssh/")
def list_ssh_keys(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.query(SSHKey).filter(SSHKey.user_id == user.id).order_by(SSHKey.id).all()
    return {"success": True, "ssh_keys": [ssh_key_json(k) for k in rows]}


@router.post("/ssh/")
def add_ssh_key(
    body: SSHKeyIn, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    text = (body.public_key or "").strip()
    if not _valid_public_key(text):
        raise HTTPException(
            400,
            "that does not look like an OpenSSH public key; paste the contents "
            "of a .pub file (starts with ssh-ed25519 or ssh-rsa)",
        )
    if "PRIVATE KEY" in text:
        raise HTTPException(400, "that is a PRIVATE key - never share it. Paste the .pub file.")
    existing = (
        db.query(SSHKey)
        .filter(SSHKey.user_id == user.id, SSHKey.public_key == text)
        .one_or_none()
    )
    if existing:
        return {"success": True, "ssh_key": ssh_key_json(existing)}
    key = SSHKey(user_id=user.id, name=body.name, public_key=text)
    db.add(key)
    db.commit()
    db.refresh(key)
    return {"success": True, "ssh_key": ssh_key_json(key)}


@router.delete("/ssh/{key_id}/")
def delete_ssh_key(
    key_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    key = db.get(SSHKey, key_id)
    if key is None or key.user_id != user.id:
        raise HTTPException(404, "no such key")
    db.delete(key)
    db.commit()
    return {"success": True, "deleted": key_id}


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


# ------------------------------------------------------------------ volumes --
class VolumeIn(BaseModel):
    machine_id: int
    size_gb: float = Field(gt=0, le=10000)
    name: str | None = None


def volume_json(v: Volume, machine: Machine | None = None) -> dict:
    return {
        "id": v.id,
        "name": v.name,
        "machine_id": v.machine_id,
        "gpu_name": machine.gpu_name if machine else None,
        "size_gb": v.size_gb,
        "storage_cost": _f(v.storage_cost_locked),
        "cost_accrued": _f(v.cost_accrued),
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "live": v.live,
    }


@router.get("/volumes/")
def list_volumes(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(Volume)
        .filter(Volume.owner_id == user.id, Volume.deleted_at.is_(None))
        .order_by(Volume.id)
        .all()
    )
    return {
        "success": True,
        "volumes": [volume_json(v, db.get(Machine, v.machine_id)) for v in rows],
    }


@router.post("/volumes/")
def create_volume(
    body: VolumeIn, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    machine = db.get(Machine, body.machine_id)
    if machine is None or not machine.listed:
        raise HTTPException(404, "no such machine")
    if body.size_gb > (machine.disk_space_gb or 0):
        raise HTTPException(
            400, f"machine has only {machine.disk_space_gb:.1f} GB free"
        )
    vol = Volume(
        owner_id=user.id,
        machine_id=machine.id,
        name=body.name,
        size_gb=body.size_gb,
        # Locked at creation: a host cannot reprice storage you already hold.
        storage_cost_locked=Decimal(machine.storage_cost or 0),
        last_billed_at=_now(),
    )
    db.add(vol)
    db.commit()
    db.refresh(vol)
    return {"success": True, "volume": volume_json(vol, machine)}


@router.delete("/volumes/{volume_id}/")
def delete_volume(
    volume_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    vol = db.get(Volume, volume_id)
    if vol is None or vol.owner_id != user.id or not vol.live:
        raise HTTPException(404, "no such volume")
    attached = (
        db.query(Instance)
        .filter(Instance.volume_id == vol.id, Instance.destroyed_at.is_(None))
        .count()
    )
    if attached:
        raise HTTPException(
            409, f"{attached} live instance(s) still mount this volume; destroy them first"
        )
    billing.meter_volume(db, vol)
    vol.deleted_at = _now()
    db.commit()
    return {"success": True, "deleted": vol.id}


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
    # Host RAM ceiling in GB; None leaves the container unlimited.
    ram_gb: float | None = Field(default=None, gt=0)
    onstart: str | None = None
    env: dict = Field(default_factory=dict)
    ports: list[str] = Field(default_factory=list)
    label: str | None = None
    volume_id: int | None = None
    volume_mount: str = "/workspace"
    # None means "follow the template's launch mode". Defaulting this to True
    # opened port 22 on entrypoint templates that have no sshd, so the console
    # advertised an ssh command pointing at nothing listening.
    ssh: bool | None = None
    jupyter: bool | None = None
    # Bid price per GPU-hour. Set it to rent interruptibly: cheaper, but the
    # instance stops when outbid or when an on-demand renter wants the GPUs.
    bid_price: float | None = None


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
        "ram_gb": inst.ram_gb,
        "label": inst.label,
        "volume_id": inst.volume_id,
        "volume_mount": inst.volume_mount,
        "is_reserved": inst.is_reserved,
        "reserved_until": inst.reserved_until.isoformat() if inst.reserved_until else None,
        "reserved_balance": _f(inst.reserved_balance),
        "reserved_discount": inst.reserved_discount,
        "is_bid": inst.is_bid,
        "bid_price": _f(inst.bid_price),
        "preempted": inst.preempted,
        "ports": inst.ports or [],
        "port_map": inst.port_map or {},
        "ssh_host": inst.ssh_host,
        "ssh_port": inst.ssh_port,
        "gpu_util_pct": inst.gpu_util_pct,
        "gpu_mem_mb": inst.gpu_mem_mb,
        "util_at": inst.util_at.isoformat() if inst.util_at else None,
        "idle_since": inst.idle_since.isoformat() if inst.idle_since else None,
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


def resolve_launch_mode(template_mode: str | None, ssh: bool, jupyter: bool) -> str:
    """Which bootstrap the agent should run as PID 1.

    A template says so explicitly. A bare image says it through the ssh and
    jupyter flags: asking for ssh and getting port 22 mapped to nothing
    listening is a connection that cannot work, so the flag has to imply the
    mode that installs sshd.
    """
    if template_mode:
        return template_mode
    if jupyter:
        return "jupyter"
    if ssh:
        return "ssh"
    return "entrypoint"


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
    is_bid = body.bid_price is not None
    bid = Decimal(str(body.bid_price)) if is_bid else Decimal(0)
    if is_bid:
        floor = Decimal(machine.min_bid or 0)
        if bid < floor:
            raise HTTPException(
                400, f"bid must be at least the host's minimum of {float(floor):.4f}/GPU-hr"
            )
    if not scheduler.can_admit(db, machine, n, is_bid, bid):
        free = machine.gpus_available()
        raise HTTPException(
            409,
            f"only {free} GPUs free; a higher bid or an on-demand rental would be needed"
            if is_bid
            else f"only {free} GPUs free",
        )

    if Decimal(user.credit) <= 0:
        raise HTTPException(402, "no prepaid credit; top up before renting")

    # Ports: template ports, plus explicit ones, plus 22 when SSH is requested.
    ports = list(template.ports or []) if template else []
    ports += list(body.ports or [])
    wants_ssh = body.ssh if body.ssh is not None else (template.use_ssh if template else True)
    wants_jup = (
        body.jupyter if body.jupyter is not None else (template.use_jupyter if template else False)
    )
    if wants_ssh:
        ports.append("22/tcp")
    if wants_jup:
        ports.append("8080/tcp")
    ports = sorted({p if "/" in p else f"{p}/tcp" for p in ports})
    if len(ports) > MAX_PORTS_PER_INSTANCE:
        raise HTTPException(400, f"at most {MAX_PORTS_PER_INSTANCE} ports per instance")

    env = dict(template.env or {}) if template else {}
    env.update(body.env or {})
    env.setdefault(
        "VASTRE_LAUNCH_MODE",
        resolve_launch_mode(template.launch_mode if template else None, wants_ssh, wants_jup),
    )

    # Allocate specific GPU indices so the agent can pin them.
    free = scheduler.free_gpu_indices(db, machine, n)
    if len(free) < n:
        # Room exists only by displacing a lower bid; take those GPUs and let
        # rebalance() move the loser out below.
        free = list(range(machine.num_gpus))[:n]

    volume = None
    if body.volume_id is not None:
        volume = db.get(Volume, body.volume_id)
        if volume is None or volume.owner_id != user.id or not volume.live:
            raise HTTPException(404, "no such volume")
        if volume.machine_id != machine.id:
            raise HTTPException(
                400,
                "that volume lives on another machine; volumes are machine-local "
                "and cannot follow an instance",
            )

    disk_gb = float(body.disk_gb or (template.recommended_disk_gb if template else 10.0))

    # Snapshot the renter's public keys onto the contract. Copying rather than
    # referencing means revoking a key later cannot silently change who can log
    # into a container that is already running.
    wants_ssh = "22/tcp" in ports
    key_texts = []
    if wants_ssh:
        key_texts = [
            k.public_key
            for k in db.query(SSHKey).filter(SSHKey.user_id == user.id).all()
        ]

    inst = Instance(
        renter_id=user.id,
        machine_id=machine.id,
        num_gpus=n,
        gpu_idxs=free,
        image=image,
        disk_gb=disk_gb,
        ram_gb=body.ram_gb,
        onstart=body.onstart or (template.onstart if template else None),
        env=env,
        ports=ports,
        label=body.label,
        ssh_keys=key_texts,
        volume_id=volume.id if volume else None,
        volume_mount=body.volume_mount if volume else None,
        intended_status="running",
        actual_status=None,
        # Terms are locked here and never re-read from the machine afterwards.
        is_bid=is_bid,
        bid_price=bid,
        dph_locked=(bid if is_bid else Decimal(machine.dph_base)) * n,
        storage_cost_locked=Decimal(machine.storage_cost),
        inet_up_cost_locked=Decimal(machine.inet_up_cost),
        inet_down_cost_locked=Decimal(machine.inet_down_cost),
        ssh_host=machine.public_ipaddr,
    )
    db.add(inst)
    db.flush()
    # A new claim can displace a weaker one; decide it in one place.
    outcome = scheduler.rebalance(db, machine)
    db.commit()
    db.refresh(inst)
    return {
        "success": True,
        "new_contract": inst.id,
        "instance": instance_json(inst, machine),
        "preempted": outcome["preempted"],
    }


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
    if body.state == "running":
        # A fresh request to run: the agent will restart a container that
        # finished before this moment, and leave alone one that exits after.
        inst.start_requested_at = _now()
    db.commit()
    return {"success": True, "instance": instance_json(inst)}


@router.delete("/instances/{instance_id}/")
def destroy_instance(
    instance_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    inst = _owned(db, instance_id, user)
    refund = Decimal(0)
    if inst.destroyed_at is None:
        # Settle the final partial second before releasing the contract.
        billing.meter_instance(db, inst)
        # Unused escrow goes back to the renter. It was never revenue, so no
        # ledger entry is needed - the money simply returns to the balance it
        # came from.
        refund = Decimal(inst.reserved_balance or 0)
        if refund > 0:
            user.credit = billing.q(Decimal(user.credit) + refund)
            inst.reserved_balance = Decimal(0)
        inst.intended_status = "destroyed"
        inst.destroyed_at = _now()
        inst.actual_status = None
        db.flush()
        # Releasing capacity may let a preempted bid come back.
        scheduler.rebalance(db, db.get(Machine, inst.machine_id))
        db.commit()
    return {"success": True, "destroyed": inst.id, "refunded": float(refund)}


# ------------------------------------------------------------------ billing --
# Longer commitments earn a bigger discount, capped at half price like the real
# product's. These are marketplace policy, not physics.
RESERVE_TIERS = [(7, 0.10), (30, 0.25), (90, 0.50)]


class ReserveIn(BaseModel):
    days: int = Field(ge=1, le=365)


def discount_for(days: int) -> float:
    rate = 0.0
    for threshold, pct in RESERVE_TIERS:
        if days >= threshold:
            rate = pct
    return rate


@router.post("/instances/{instance_id}/reserve/")
def reserve_instance(
    instance_id: int,
    body: ReserveIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Pre-pay for a term in exchange for a discounted rate.

    The money becomes escrow held against this contract, not revenue: it is
    still the renter's until metered away, which is what makes an early
    cancellation refundable.
    """
    inst = _owned(db, instance_id, user)
    if inst.destroyed_at is not None:
        raise HTTPException(409, "instance is destroyed")
    if inst.is_bid:
        raise HTTPException(400, "interruptible contracts cannot be reserved")
    if inst.is_reserved:
        raise HTTPException(409, "already reserved; wait for the term to end")

    rate = discount_for(body.days)
    hours = Decimal(body.days) * 24
    full = Decimal(inst.dph_locked) * hours
    owed = billing.q(full * (Decimal(1) - Decimal(str(rate))))

    if Decimal(user.credit) < owed:
        raise HTTPException(
            402,
            f"reserving {body.days} days costs {float(owed):.2f} at a "
            f"{int(rate * 100)}% discount; balance is {float(user.credit):.2f}",
        )

    # Escrow: leaves the spendable balance, but is not yet anyone's revenue.
    user.credit = billing.q(Decimal(user.credit) - owed)
    inst.reserved_balance = billing.q(Decimal(inst.reserved_balance) + owed)
    inst.reserved_discount = rate
    inst.reserved_until = _now() + dt.timedelta(days=body.days)
    # The discount applies to the rate from here on.
    inst.dph_locked = billing.q(Decimal(inst.dph_locked) * (Decimal(1) - Decimal(str(rate))))
    db.commit()
    return {
        "success": True,
        "days": body.days,
        "discount": rate,
        "prepaid": float(owed),
        "reserved_until": inst.reserved_until.isoformat(),
        "instance": instance_json(inst),
    }


class ChangeBidIn(BaseModel):
    bid_price: float


@router.put("/instances/{instance_id}/bid/")
def change_bid(
    instance_id: int,
    body: ChangeBidIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Raise or lower a bid. Raising can reclaim capacity; lowering can lose it."""
    inst = _owned(db, instance_id, user)
    if not inst.is_bid:
        raise HTTPException(400, "this is an on-demand contract; its price is fixed")
    if inst.destroyed_at is not None:
        raise HTTPException(409, "instance is destroyed")

    machine = db.get(Machine, inst.machine_id)
    new_bid = Decimal(str(body.bid_price))
    if new_bid < Decimal(machine.min_bid or 0):
        raise HTTPException(400, "below the host's minimum bid")

    # Settle at the old rate before the new one applies, so the ledger never
    # bills past time at a price that was not in force.
    billing.meter_instance(db, inst)
    inst.bid_price = new_bid
    inst.dph_locked = new_bid * (inst.num_gpus or 1)
    db.flush()
    outcome = scheduler.rebalance(db, machine)
    db.commit()
    return {"success": True, "instance": instance_json(inst), **outcome}


class AttachKeyIn(BaseModel):
    public_key: str


@router.post("/instances/{instance_id}/ssh/")
def attach_ssh_key(
    instance_id: int,
    body: AttachKeyIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Attach a key to a running instance. The agent applies it on next tick."""
    inst = _owned(db, instance_id, user)
    text = (body.public_key or "").strip()
    if not _valid_public_key(text):
        raise HTTPException(400, "that does not look like an OpenSSH public key")
    keys = list(inst.ssh_keys or [])
    if text not in keys:
        keys.append(text)
        inst.ssh_keys = keys
        db.commit()
    return {"success": True, "ssh_keys": inst.ssh_keys}


@router.delete("/instances/{instance_id}/ssh/")
def detach_ssh_key(
    instance_id: int,
    body: AttachKeyIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    inst = _owned(db, instance_id, user)
    keys = [k for k in (inst.ssh_keys or []) if k.strip() != (body.public_key or "").strip()]
    inst.ssh_keys = keys
    db.commit()
    return {"success": True, "ssh_keys": keys}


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

    # The template declares what it runs via PORTAL_CONFIG, in the same
    # pipe-separated `host:port:external:path:Name` form Vast.ai uses. Naming an
    # app after its port number is a guess, and a wrong one the moment a
    # template puts something other than Jupyter on 8080.
    declared = {}
    for entry in str((inst.env or {}).get("PORTAL_CONFIG", "")).split("|"):
        bits = entry.strip().split(":")
        if len(bits) >= 5 and bits[1].isdigit():
            declared[bits[1]] = {"path": bits[3] or "/", "name": ":".join(bits[4:]).strip()}

    apps = []
    for internal, external in sorted(port_map.items(), key=lambda kv: int(kv[0].split("/")[0])):
        port = internal.split("/")[0]
        if port == "22":
            continue
        spec = declared.get(port)
        name = spec["name"] if spec else f"Port {port}"
        path = spec["path"] if spec else "/"
        apps.append(
            {
                "name": name,
                "declared": bool(spec),
                "internal_port": internal,
                "external_port": external,
                "url": f"http://{host}:{external}{path}",
            }
        )

    ssh_port = inst.ssh_port
    ssh_command = None
    ssh_with_tunnel = None
    mode = (inst.env or {}).get("VASTRE_LAUNCH_MODE", "entrypoint")
    # Entrypoint containers run the image untouched: no sshd is installed, so
    # showing an ssh command would be advertising something that cannot work.
    if ssh_port and mode in ("ssh", "jupyter"):
        ssh_command = f"ssh -p {ssh_port} root@{host}"
        # Pre-bake a tunnel for the first web app so it works on connect, the
        # way Vast.ai's "Proxy SSH Connect" string does.
        web = next((a for a in apps if a["internal_port"].endswith("/tcp")), None)
        if web:
            wp = web["internal_port"].split("/")[0]
            ssh_with_tunnel = f"{ssh_command} -L {wp}:localhost:{wp}"

    ready = inst.actual_status == "running"
    # "running" means the container started, not that the apps inside are
    # serving. A jupyter template installs JupyterLab on first boot and can take
    # a minute, during which these URLs will refuse the connection.
    import datetime as _dt

    warming = False
    if ready and inst.started_at:
        started = inst.started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=_dt.timezone.utc)
        warming = (_now() - started).total_seconds() < 120 and bool(apps)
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
        "warming_up": warming,
        "note": (
            "The instance is not running yet; ports appear once the agent starts it."
            if not ready
            else (
                "Container is up. Applications may still be installing — give "
                "them a minute before the links respond."
                if warming
                else None
            )
        ),
    }


@router.put("/instances/{instance_id}/logs/")
def request_logs(
    instance_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Ask the host for this instance's recent output."""
    inst = _owned(db, instance_id, user)
    if inst.destroyed_at is not None:
        raise HTTPException(409, "instance is destroyed")
    inst.logs_requested_at = _now()
    db.commit()
    return {"success": True, "requested": True}


@router.get("/instances/{instance_id}/logs/")
def show_logs(
    instance_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Return the last captured output, and queue a refresh if it is stale.

    Logs arrive on the agent's next heartbeat rather than streaming, because the
    control plane has no inbound path to a host. The first call therefore
    usually returns nothing and the second returns the tail.
    """
    inst = _owned(db, instance_id, user)
    age = None
    if inst.logs_at:
        at = inst.logs_at
        if at.tzinfo is None:
            at = at.replace(tzinfo=dt.timezone.utc)
        age = (_now() - at).total_seconds()
    if inst.destroyed_at is None and (age is None or age > 10):
        inst.logs_requested_at = _now()
        db.commit()
    return {
        "success": True,
        "instance_id": inst.id,
        "logs": inst.logs_text or "",
        "captured_at": inst.logs_at.isoformat() if inst.logs_at else None,
        "age_seconds": age,
        "pending": inst.logs_requested_at is not None,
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
