#!/usr/bin/env python3
"""Prove the marketplace delivered the GPU it advertised.

Rents a GPU offer, has the workload report the GPU it can actually see from
inside the container, and asserts that against what the offer promised. The
check runs entirely over HTTP — it never touches the host's docker socket —
because that is exactly the position a real renter is in: you can only trust
what the machine tells you through the port you rented.

    python scripts/verify_gpu.py [--machine-id N]

Exits non-zero if the container cannot see a GPU, or sees a different one than
was sold. That mismatch is the single most important failure a GPU marketplace
can have, and it is invisible to every check that runs outside the container.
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

# Writes what the GPU actually looks like from inside, then serves it. Uses only
# what a bare ubuntu image plus the injected NVIDIA runtime provides.
ONSTART = (
    "nvidia-smi --query-gpu=name,memory.total,uuid,driver_version "
    "--format=csv,noheader > /gpu.csv 2>&1; "
    "nvidia-smi -L >> /gpu.csv 2>&1; "
    "cd / && python3 -m http.server 8080 2>/dev/null || "
    "(apt-get update -qq && apt-get install -y -qq python3 >/dev/null 2>&1 && "
    "cd / && python3 -m http.server 8080)"
)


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


def wait_for(fn, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(3)
    sys.exit(f"{RED}timed out after {timeout}s waiting for {what}{RESET}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine-id", type=int, default=None)
    ap.add_argument("--image", default="ubuntu:24.04")
    args = ap.parse_args()

    # Self-contained: mint and fund a fresh account rather than depending on a
    # key file whose balance some earlier run may have drained.
    run = os.urandom(3).hex()
    rk = call("POST", f"/api/v0/users/?email=gpucheck-{run}@example.com")["api_key"]
    call("POST", "/api/v0/users/current/credit/", {"amount": 2.0}, key=rk)

    print(f"{BOLD}GPU delivery check{RESET}  ({API})")

    # 1. Find a GPU offer.
    offers = call("POST", "/api/v0/bundles/", {"verified": {"eq": True}}, key=rk)["offers"]
    if args.machine_id:
        offers = [o for o in offers if o["machine_id"] == args.machine_id]
    if not offers:
        sys.exit(f"{RED}no verified offers available{RESET}")
    offer = offers[0]
    promised = offer["gpu_name"]
    print(f"  offer {offer['id']}: promises {BOLD}{promised}{RESET} "
          f"({offer['gpu_ram']} MiB) at ${offer['dph_total']:.4f}/hr")

    # 2. Rent it, exposing a port so the workload can report back.
    created = call(
        "PUT", "/api/v0/instances/",
        {
            "machine_id": offer["machine_id"],
            "num_gpus": offer["num_gpus"],
            "image": args.image,
            "disk_gb": 2,
            "ports": ["8080/tcp"],
            "ssh": False,
            "onstart": ONSTART,
            "label": "gpu-delivery-check",
        },
        key=rk,
    )
    iid = created["new_contract"]
    print(f"  rented as instance {iid}")

    try:
        inst = wait_for(
            lambda: (lambda i: i if i["actual_status"] == "running" and i["port_map"] else None)(
                call("GET", f"/api/v0/instances/{iid}/", key=rk)["instances"]
            ),
            300,
            "the container to run",
        )
        host, port = inst["ssh_host"], inst["port_map"].get("8080/tcp")
        print(f"  running; reachable at {host}:{port}")

        # 3. Ask the container what GPU it can see.
        def fetch():
            try:
                with urllib.request.urlopen(f"http://{host}:{port}/gpu.csv", timeout=6) as r:
                    text = r.read().decode().strip()
                    return text if text else None
            except Exception:
                return None

        report = wait_for(fetch, 240, "the workload to report its GPU")
        print(f"\n{BOLD}  reported from inside the rented container:{RESET}")
        for line in report.splitlines():
            print(f"    {DIM}{line}{RESET}")

        # 4. The assertion that matters.
        observed = report.splitlines()[0].split(",")[0].strip()
        norm = lambda s: s.replace("NVIDIA ", "").replace("GeForce ", "").strip().lower()
        if "not found" in report.lower() or "failed" in report.lower():
            sys.exit(f"\n{RED}FAIL — container cannot see a GPU:\n{report[:300]}{RESET}")
        if norm(observed) != norm(promised):
            sys.exit(
                f"\n{RED}FAIL — marketplace sold {promised!r} but the container "
                f"sees {observed!r}{RESET}"
            )
        print(f"\n{GREEN}{BOLD}  PASS{RESET} — sold {promised!r}, container sees "
              f"{observed!r}. The GPU was actually delivered.")
    finally:
        call("DELETE", f"/api/v0/instances/{iid}/", key=rk)
        charges = call("GET", f"/api/v0/instances/{iid}/charges/", key=rk)["charges"]
        total = sum(Decimal(str(c["amount"])) for c in charges)
        print(f"  settled: {len(charges)} ledger rows, sum {total:+.8f}")
        if total != 0:
            sys.exit(f"{RED}ledger did not balance{RESET}")


if __name__ == "__main__":
    main()
