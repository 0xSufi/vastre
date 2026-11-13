"""Integration test: the whole rental loop against a live stack.

Skipped unless a control plane is reachable, so `pytest tests/` stays fast and
hermetic by default. Run the full thing with:

    make up && make demo          # or
    VASTRE_SERVER=http://localhost:8000 pytest tests/test_integration.py
"""
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = os.environ.get("VASTRE_SERVER", "http://localhost:8000")


def control_plane_up() -> bool:
    try:
        with urllib.request.urlopen(f"{API}/healthz", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not control_plane_up(),
    reason=f"no control plane at {API}; run `make up` first",
)


def test_full_rental_loop():
    """Drives all eight steps. demo.py exits non-zero if the ledger is off."""
    proc = subprocess.run(
        [sys.executable, "scripts/demo.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=900,
        env={**os.environ, "PYTHON": sys.executable, "VASTRE_SERVER": API},
    )
    output = proc.stdout + proc.stderr
    print(output)
    assert proc.returncode == 0, f"demo failed:\n{output[-3000:]}"
    assert "PASS" in output
    assert "SUM" in output


def test_ledger_balances_for_every_instance():
    """Independent check: no instance anywhere may have a non-zero ledger sum."""
    from decimal import Decimal

    key_file = ROOT / ".demo" / "renter.key"
    if not key_file.exists():
        pytest.skip("no renter key; run the demo first")
    key = key_file.read_text().strip()

    def get(path):
        req = urllib.request.Request(
            f"{API}{path}", headers={"Authorization": f"Bearer {key}"}
        )
        import json

        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    entries = get("/api/v0/billing/")["entries"]
    by_instance = {}
    for e in entries:
        if e["instance_id"] is None:
            continue
        by_instance.setdefault(e["instance_id"], []).append(e)

    assert by_instance, "expected at least one billed instance"
    for iid in by_instance:
        charges = get(f"/api/v0/instances/{iid}/charges/")["charges"]
        total = sum(Decimal(str(c["amount"])) for c in charges)
        assert total == Decimal(0), f"instance {iid} ledger sums to {total}"
