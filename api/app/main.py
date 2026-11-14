"""API entrypoint, plus the background metering loop."""
import asyncio
import contextlib
import datetime as dt
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import billing
from .db import Base, SessionLocal, engine
from .models import User
from .routes import client, daemon, host

METER_INTERVAL = float(os.environ.get("METER_INTERVAL", "1.0"))

app = FastAPI(title="vast-re", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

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


@app.on_event("startup")
async def startup():
    Base.metadata.create_all(engine)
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


@app.on_event("shutdown")
async def shutdown():
    task = getattr(app.state, "meter_task", None)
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
