"""API entrypoint, plus the background metering loop."""
import asyncio
import contextlib
import datetime as dt
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import billing
from .db import Base, SessionLocal, engine
# Imported for its side effect: the admin tables have to be registered on Base
# before create_all() runs, or a fresh database comes up without them.
from . import admin_models  # noqa: F401
from .models import User
from .routes import admin, client, daemon, host

METER_INTERVAL = float(os.environ.get("METER_INTERVAL", "1.0"))
INVOICE_INTERVAL = float(os.environ.get("INVOICE_INTERVAL", "5.0"))

app = FastAPI(title="vast-re", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Admin goes first so its explicit /api/v0/admin prefix is matched before any
# parameterised path under /api/v0 gets a chance at it.
app.include_router(admin.router)
app.include_router(client.router)
app.include_router(host.router)
app.include_router(daemon.router)


async def _meter_loop():
    """Tick the meter continuously.

    Charges are computed from elapsed wall-clock, not from the tick count, so a
    slow or skipped tick bills the same total as a punctual one.
    """
    while True:
        try:
            db = SessionLocal()
            try:
                billing.meter_all(db)
            finally:
                db.close()
        except Exception as e:  # keep the loop alive across transient DB errors
            print(f"[meter] error: {e}", flush=True)
        await asyncio.sleep(METER_INTERVAL)


async def _invoice_loop():
    """Settle open crypto invoices even when nobody is watching.

    A user who closes the tab after sending funds must still get their credit,
    so confirmation cannot depend on the browser polling. Runs on its own
    cadence because invoices move on chain time, not per-second billing time.
    """
    from .models import CryptoInvoice
    from .routes.client import settle

    while True:
        try:
            db = SessionLocal()
            try:
                open_invoices = (
                    db.query(CryptoInvoice)
                    .filter(
                        CryptoInvoice.credited_at.is_(None),
                        CryptoInvoice.status.notin_(("expired", "cancelled")),
                    )
                    .all()
                )
                for inv in open_invoices:
                    if settle(db, inv):
                        print(
                            f"[credits] +${inv.amount_usd} from {inv.id} "
                            f"({inv.asset}/{inv.network})",
                            flush=True,
                        )
            finally:
                db.close()
        except Exception as e:
            print(f"[invoices] error: {e}", flush=True)
        await asyncio.sleep(INVOICE_INTERVAL)


# Columns added after a table first shipped. create_all() only creates missing
# tables, so a live database needs these applied by hand; there is no Alembic
# here and the list is short enough to keep inline. Idempotent on Postgres.
_ADDED_COLUMNS = [
    ("machines", "cpu_arch", "VARCHAR(16) DEFAULT 'amd64'"),
    ("instances", "ram_gb", "FLOAT"),
    ("instances", "start_requested_at", "TIMESTAMP WITH TIME ZONE"),
    ("instances", "gpu_util_pct", "FLOAT"),
    ("instances", "gpu_mem_mb", "INTEGER"),
    ("instances", "util_at", "TIMESTAMP WITH TIME ZONE"),
    ("instances", "idle_since", "TIMESTAMP WITH TIME ZONE"),
]


# Columns whose NOT NULL was dropped after the table shipped. create_all() will
# not relax a constraint on an existing table, and DROP NOT NULL is a no-op when
# the column is already nullable, so this is safe to run on every startup.
_RELAXED_COLUMNS = [
    # An admin action taken from a shell has no account behind it.
    ("admin_audit", "actor_id"),
]


def ensure_columns(bind):
    if bind.dialect.name != "postgresql":
        return
    from sqlalchemy import text

    with bind.begin() as conn:
        for table, column, ddl in _ADDED_COLUMNS:
            conn.execute(
                text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}")
            )
        for table, column in _RELAXED_COLUMNS:
            conn.execute(
                text(f"ALTER TABLE {table} ALTER COLUMN {column} DROP NOT NULL")
            )


@app.on_event("startup")
async def startup():
    Base.metadata.create_all(engine)
    ensure_columns(engine)
    # Seed the built-in stacks so a fresh install has something to rent.
    db = SessionLocal()
    try:
        from .templates_seed import seed

        n = seed(db)
        if n:
            print(f"[startup] seeded {n} templates", flush=True)
    except Exception as e:
        print(f"[startup] template seed failed: {e}", flush=True)
    finally:
        db.close()
    app.state.meter_task = asyncio.create_task(_meter_loop())
    app.state.invoice_task = asyncio.create_task(_invoice_loop())


@app.on_event("shutdown")
async def shutdown():
    for name in ("meter_task", "invoice_task"):
        task = getattr(app.state, name, None)
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


@app.get("/healthz")
def healthz():
    return {"ok": True, "ts": dt.datetime.now(dt.timezone.utc).isoformat()}


@app.post("/api/v0/users/")
def create_account(email: str, is_host: bool = False):
    """Open-signup helper. A real deployment would put auth and KYC in front."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).one_or_none()
        if user is None:
            user = User(email=email, is_host=is_host)
            db.add(user)
            db.commit()
            db.refresh(user)
        return {
            "success": True,
            "id": user.id,
            "email": user.email,
            "api_key": user.api_key,
            "is_host": user.is_host,
        }
    finally:
        db.close()
