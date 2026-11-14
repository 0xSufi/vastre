#!/usr/bin/env python3
"""Interruptible rentals: bid, preempt, resume — with the ledger still balanced.

Runs against a live stack and a real verified machine. Proves the property that
matters: a higher bid takes the capacity, the loser stops with its data intact
and stops paying for compute, and when the winner leaves the loser comes back on
its own. Both ledgers must still sum to zero, because a preemption bug that
loses a fraction of a cent is a preemption bug that loses money.

    python scripts/preempt_demo.py [--machine-id N]
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal

API = os.environ.get("VASTRE_SERVER", "http://localhost:8000")
BOLD, DIM, GREEN, RED, RESET = "\033[1m", "\033[2m", "\033[32m", "\033[31m", "\033[0m"


def call(method, path, body=None, key=None):
    req = urllib.request.Request(
        f"{API}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {key}"} if key else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or "{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"{RED}{method} {path} -> {e.code}: {e.read().decode()[:300]}{RESET}")


def fail(msg):
    sys.exit(f"{RED}FAIL — {msg}{RESET}")


def wait_until(fn, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(3)
    fail(f"timed out after {timeout}s waiting for {what}")


def state(iid, key):
    return call("GET", f"/api/v0/instances/{iid}/", key=key)["instances"]


def ledger_sum(iid, key):
    rows = call("GET", f"/api/v0/instances/{iid}/charges/", key=key)["charges"]
    return len(rows), sum(Decimal(str(c["amount"])) for c in rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine-id", type=int, default=None)
    args = ap.parse_args()

    host_key = open(".demo/host.key").read().strip()
    machines = call("GET", "/api/v0/machines/", key=host_key)["machines"]
    usable = [m for m in machines if m["online"] and m["verified"]]
    if args.machine_id:
        usable = [m for m in usable if m["id"] == args.machine_id]
    if not usable:
        sys.exit(f"{RED}no online verified machine to test against{RESET}")
    m = usable[0]
    print(f"{BOLD}Preemption demo{RESET}  machine {m['id']}: {m['num_gpus']}x {m['gpu_name']}")

    call(
        "PUT", f"/api/v0/machines/{m['id']}/asks/",
        {"dph_base": 0.14, "storage_cost": 0.10, "min_bid": 0.02},
        key=host_key,
    )

    run = os.urandom(3).hex()
    low_key = call("POST", f"/api/v0/users/?email=low-{run}@example.com")["api_key"]
    high_key = call("POST", f"/api/v0/users/?email=high-{run}@example.com")["api_key"]
    for k in (low_key, high_key):
        call("POST", "/api/v0/users/current/credit/", {"amount": 3.0}, key=k)

    tid = next(
        t["id"] for t in call("GET", "/api/v0/template/")["templates"]
        if t["name"] == "Ubuntu + SSH"
    )
    spec = {"machine_id": m["id"], "num_gpus": m["num_gpus"], "template_id": tid, "disk_gb": 2}

    # 1. the cheap bid takes the machine
    low = call("PUT", "/api/v0/instances/", {**spec, "bid_price": 0.05}, key=low_key)
    low_id = low["new_contract"]
    print(f"  [1] low bid  $0.05/GPU-hr -> instance {low_id}")
    wait_until(lambda: state(low_id, low_key)["actual_status"] == "running", 300, "the low bid to run")
    print(f"      {GREEN}running{RESET}")

    # 2. a better bid arrives and takes the capacity
    high = call("PUT", "/api/v0/instances/", {**spec, "bid_price": 0.09}, key=high_key)
    high_id = high["new_contract"]
    print(f"  [2] high bid $0.09/GPU-hr -> instance {high_id}; preempted {high['preempted']}")
    if low_id not in high["preempted"]:
        fail("the cheaper bid was not preempted")

    s = state(low_id, low_key)
    if not s["preempted"] or s["intended_status"] != "stopped":
        fail(f"loser is not stopped: {s['preempted']} / {s['intended_status']}")
    if s["destroyed_at"] is not None:
        fail("preemption destroyed the loser's data instead of stopping it")
    print(f"      {GREEN}loser stopped, data kept{RESET}")

    wait_until(lambda: state(high_id, high_key)["actual_status"] == "running", 300, "the winner to run")
    print(f"      {GREEN}winner running{RESET}")

    # compute must stop for the loser; storage must not
    before = state(low_id, low_key)["cost_compute"]
    time.sleep(12)
    after = state(low_id, low_key)
    if after["cost_compute"] != before:
        fail(f"preempted instance still billing compute: {before} -> {after['cost_compute']}")
    print(f"  [3] {GREEN}loser billed no compute while preempted{RESET} "
          f"(storage continues: ${after['cost_storage']:.8f})")

    # 3. the winner leaves; the loser should come back by itself
    call("DELETE", f"/api/v0/instances/{high_id}/", key=high_key)
    print(f"  [4] winner destroyed; waiting for the loser to resume")
    wait_until(lambda: not state(low_id, low_key)["preempted"], 120, "the loser to resume")
    wait_until(lambda: state(low_id, low_key)["actual_status"] == "running", 300, "the loser to run again")
    print(f"      {GREEN}resumed automatically{RESET}")

    # 4. the whole point: money still adds up
    print(f"\n{BOLD}  LEDGERS{RESET}")
    bad = False
    for label, iid, key in (("loser", low_id, low_key), ("winner", high_id, high_key)):
        rows, total = ledger_sum(iid, key)
        mark = GREEN + "balanced" + RESET if total == 0 else RED + "IMBALANCE" + RESET
        print(f"    {label:<7} instance {iid:<4} {rows:>6} rows  sum {total:+.8f}  {mark}")
        bad = bad or total != 0
    if bad:
        fail("a ledger did not balance across preemption")

    call("DELETE", f"/api/v0/instances/{low_id}/", key=low_key)
    print(f"\n{GREEN}{BOLD}  PASS{RESET} — outbid, preempted with data intact, "
          f"resumed on its own, ledgers balanced.\n")


if __name__ == "__main__":
    main()
