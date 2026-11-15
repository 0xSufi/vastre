"""Offer search.

Offers are not a table. A machine with spare GPUs yields one synthetic offer per
legal slice size, because a single machine can carry several independent rental
contracts. This mirrors how the real marketplace bundles capacity.

The query grammar is the one the real CLI uses:

    {"gpu_name": {"eq": "RTX 4090"}, "num_gpus": {"gte": 2}, "dph_total": {"lte": 0.5}}

Bare scalars are shorthand for `eq`. Postgres does the machine-level filtering;
slice-level predicates (num_gpus, dph_total) are applied to the synthesised rows.
"""
from decimal import Decimal

from sqlalchemy import select

from .models import Machine

# field -> (source, type). "machine" fields filter in SQL; "slice" fields filter
# after synthesis because they depend on how many GPUs the slice contains.
FIELDS = {
    "gpu_name": ("machine", str),
    "gpu_arch": ("machine", str),
    "cpu_arch": ("machine", str),
    "gpu_ram": ("machine", float),
    "num_gpus": ("slice", int),
    "dph_total": ("slice", float),
    "dph_base": ("machine", float),
    "dlperf": ("machine", float),
    "dlperf_per_dphtotal": ("slice", float),
    "reliability": ("machine", float),
    "disk_space": ("machine", float),
    "disk_bw": ("machine", float),
    "inet_down": ("machine", float),
    "inet_up": ("machine", float),
    "cuda_max_good": ("machine", float),
    "compute_cap": ("machine", float),
    "cpu_cores": ("machine", float),
    "cpu_ram": ("machine", float),
    "pcie_bw": ("machine", float),
    "direct_port_count": ("machine", float),
    "geolocation": ("machine", str),
    "verified": ("machine", bool),
    "rentable": ("slice", bool),
    "machine_id": ("machine", int),
    "host_id": ("machine", int),
    "storage_cost": ("machine", float),
    "min_bid": ("slice", float),
}

# Search field -> ORM column, where the names differ.
_COLUMN = {
    "gpu_ram": Machine.gpu_ram_mb,
    "disk_space": Machine.disk_space_gb,
    "disk_bw": Machine.disk_bw_mbps,
    "inet_down": Machine.inet_down_mbps,
    "inet_up": Machine.inet_up_mbps,
    "cpu_ram": Machine.cpu_ram_mb,
    "pcie_bw": Machine.pcie_bw_gbps,
    "machine_id": Machine.id,
}

# Values the caller supplies in friendlier units than we store.
MULTIPLIER = {"gpu_ram": 1000.0, "cpu_ram": 1000.0}

OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "notin")


class QueryError(ValueError):
    pass


def normalise(query: dict | None) -> dict:
    """Expand shorthand and validate field/op names."""
    out: dict[str, dict] = {}
    for field, cond in (query or {}).items():
        if field in ("limit", "order", "type"):
            continue
        if field not in FIELDS:
            raise QueryError(f"unknown search field: {field}")
        if not isinstance(cond, dict):
            cond = {"eq": cond}
        clean = {}
        for op, val in cond.items():
            if op not in OPS:
                raise QueryError(f"unknown operator {op!r} on field {field!r}")
            mult = MULTIPLIER.get(field)
            if mult and isinstance(val, (int, float)):
                val = val * mult
            clean[op] = val
        out[field] = clean
    return out


def _apply(value, cond: dict) -> bool:
    for op, want in cond.items():
        if value is None:
            return False
        if op == "eq" and not value == want:
            return False
        if op == "neq" and not value != want:
            return False
        if op == "gt" and not value > want:
            return False
        if op == "gte" and not value >= want:
            return False
        if op == "lt" and not value < want:
            return False
        if op == "lte" and not value <= want:
            return False
        if op == "in" and value not in want:
            return False
        if op == "notin" and value in want:
            return False
    return True


def _sql_filters(stmt, query: dict):
    for field, cond in query.items():
        source, _ = FIELDS[field]
        if source != "machine":
            continue
        col = _COLUMN.get(field, getattr(Machine, field, None))
        if col is None:
            continue
        for op, val in cond.items():
            if op == "eq":
                stmt = stmt.where(col == val)
            elif op == "neq":
                stmt = stmt.where(col != val)
            elif op == "gt":
                stmt = stmt.where(col > val)
            elif op == "gte":
                stmt = stmt.where(col >= val)
            elif op == "lt":
                stmt = stmt.where(col < val)
            elif op == "lte":
                stmt = stmt.where(col <= val)
            elif op == "in":
                stmt = stmt.where(col.in_(val))
            elif op == "notin":
                stmt = stmt.where(~col.in_(val))
    return stmt


def slice_sizes(machine: Machine) -> list[int]:
    """Legal rental sizes for a machine's spare capacity.

    min_gpu is the slicing granularity: min_gpu == num_gpus means whole-machine
    only, min_gpu == 1 means any count is rentable.
    """
    avail = machine.gpus_available()
    if avail <= 0:
        return []
    step = max(1, machine.min_gpu)
    sizes = [n for n in range(step, avail + 1, step)]
    if not sizes and avail >= step:
        sizes = [step]
    return sizes


def offer_from(machine: Machine, n_gpus: int, disk_gb: float = 10.0) -> dict:
    """Synthesise one offer row. Prices are for the whole slice, per hour."""
    dph_base = Decimal(machine.dph_base or 0) * n_gpus
    storage_hr = (
        Decimal(machine.storage_cost or 0) * Decimal(str(disk_gb)) / Decimal(730)
    )
    dph_total = dph_base + storage_hr
    dlperf = (machine.dlperf or 0.0) * n_gpus
    return {
        "id": machine.id * 1000 + n_gpus,
        "machine_id": machine.id,
        "host_id": machine.host_id,
        "num_gpus": n_gpus,
        "gpu_name": machine.gpu_name,
        "gpu_arch": machine.gpu_arch,
        "gpu_ram": machine.gpu_ram_mb,
        "gpu_total_ram": (machine.gpu_ram_mb or 0) * n_gpus,
        "cuda_max_good": machine.cuda_max_good,
        "driver_version": machine.driver_version,
        "compute_cap": machine.compute_cap,
        "cpu_name": machine.cpu_name,
        "cpu_arch": machine.cpu_arch or "amd64",
        "cpu_cores": machine.cpu_cores,
        "cpu_ram": machine.cpu_ram_mb,
        "disk_name": machine.disk_name,
        "disk_space": machine.disk_space_gb,
        "disk_bw": machine.disk_bw_mbps,
        "pcie_bw": machine.pcie_bw_gbps,
        "inet_down": machine.inet_down_mbps,
        "inet_up": machine.inet_up_mbps,
        "inet_down_cost": float(machine.inet_down_cost or 0),
        "inet_up_cost": float(machine.inet_up_cost or 0),
        "geolocation": machine.geolocation,
        "public_ipaddr": machine.public_ipaddr,
        "direct_port_count": machine.direct_port_count,
        "dlperf": round(dlperf, 4),
        "dph_base": float(round(dph_base, 6)),
        "storage_cost": float(machine.storage_cost or 0),
        "dph_total": float(round(dph_total, 6)),
        "dlperf_per_dphtotal": (
            round(dlperf / float(dph_total), 3) if dph_total > 0 else 0.0
        ),
        "reliability": round(machine.reliability or 0.0, 6),
        "verified": bool(machine.verified),
        "rentable": bool(machine.listed and machine.online),
        "min_gpu": machine.min_gpu,
        "min_bid": float(round(Decimal(machine.min_bid or 0) * n_gpus, 6)),
        "hostname": machine.hostname,
    }


DEFAULT_ORDER = [["dlperf_per_dphtotal", "desc"]]


def search_offers(
    db,
    query: dict | None = None,
    order: list | None = None,
    limit: int = 64,
    disk_gb: float = 10.0,
    include_unrentable: bool = False,
) -> list[dict]:
    q = normalise(query)

    stmt = select(Machine)
    if not include_unrentable:
        stmt = stmt.where(Machine.listed.is_(True))
    stmt = _sql_filters(stmt, q)

    offers: list[dict] = []
    for machine in db.execute(stmt).scalars().all():
        if not include_unrentable and not machine.online:
            continue
        for n in slice_sizes(machine):
            offer = offer_from(machine, n, disk_gb=disk_gb)
            if not include_unrentable and not offer["rentable"]:
                continue
            if all(
                _apply(offer.get(f), cond)
                for f, cond in q.items()
                if FIELDS[f][0] == "slice"
            ):
                offers.append(offer)

    for key, direction in reversed(order or DEFAULT_ORDER):
        offers.sort(
            key=lambda o: (o.get(key) is None, o.get(key) or 0),
            reverse=(direction or "desc").lower().startswith("desc"),
        )
    return offers[: max(1, min(limit, 1000))]
