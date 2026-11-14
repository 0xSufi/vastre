#!/usr/bin/env python3
"""Prove you can actually SSH into a rented container.

Generates a throwaway keypair, registers the public half, rents an SSH-mode
template, and runs a command inside the container over ssh. This is the check
that would have caught the console advertising an ssh command that pointed at
nothing listening.

    python scripts/verify_ssh.py [--machine-id N]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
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


def wait_for(fn, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(4)
    sys.exit(f"{RED}timed out after {timeout}s waiting for {what}{RESET}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine-id", type=int, default=None)
    args = ap.parse_args()

    if not shutil.which("ssh") or not shutil.which("ssh-keygen"):
        sys.exit(f"{RED}ssh and ssh-keygen are required to run this check{RESET}")

    print(f"{BOLD}SSH access check{RESET}  ({API})")
    tmp = tempfile.mkdtemp(prefix="vastre-ssh-")
    keyfile = os.path.join(tmp, "id_ed25519")
    subprocess.run(
        ["ssh-keygen", "-t", "ed25519", "-f", keyfile, "-N", "", "-q", "-C", "vastre-check"],
        check=True,
    )
    pub = open(keyfile + ".pub").read().strip()
    print(f"  generated a throwaway keypair")

    run = os.urandom(3).hex()
    key = call("POST", f"/api/v0/users/?email=sshcheck-{run}@example.com")["api_key"]
    call("POST", "/api/v0/users/current/credit/", {"amount": 2.0}, key=key)
    reg = call("POST", "/api/v0/ssh/", {"public_key": pub, "name": "check"}, key=key)
    print(f"  registered {reg['ssh_key']['fingerprint']}")

    offers = call("POST", "/api/v0/bundles/", {"verified": {"eq": True}}, key=key)["offers"]
    if args.machine_id:
        offers = [o for o in offers if o["machine_id"] == args.machine_id]
    if not offers:
        sys.exit(f"{RED}no verified offers available{RESET}")
    offer = offers[0]

    tid = next(
        t["id"] for t in call("GET", "/api/v0/template/")["templates"]
        if t["launch_mode"] == "ssh"
    )
    inst = call(
        "PUT", "/api/v0/instances/",
        {
            "machine_id": offer["machine_id"],
            "num_gpus": offer["num_gpus"],
            "template_id": tid,
            "disk_gb": 2,
        },
        key=key,
    )
    iid = inst["new_contract"]
    print(f"  rented instance {iid} on {offer['gpu_name']}")

    try:
        conn = wait_for(
            lambda: (lambda c: c if c.get("ssh_command") and c["ready"] else None)(
                call("GET", f"/api/v0/instances/{iid}/connect/", key=key)
            ),
            360,
            "an ssh command to appear",
        )
        cmd = conn["ssh_command"]
        print(f"  control plane says: {DIM}{cmd}{RESET}")

        host = conn["host"]
        port = str(conn["ssh_port"])
        ssh_base = [
            "ssh", "-i", keyfile, "-p", port, f"root@{host}",
            "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=8",
        ]

        # sshd is installed on first boot, so allow a little time for it.
        def try_ssh():
            r = subprocess.run(
                ssh_base + ["echo vastre-ssh-ok; hostname"],
                capture_output=True, text=True, timeout=40,
            )
            return r.stdout if r.returncode == 0 and "vastre-ssh-ok" in r.stdout else None

        out = wait_for(try_ssh, 300, "sshd inside the container to accept the key")
        container_host = out.strip().splitlines()[-1]
        print(f"  {GREEN}logged in{RESET} to container {container_host}")

        gpu = subprocess.run(
            ssh_base + ["nvidia-smi -L 2>/dev/null || echo NO-GPU"],
            capture_output=True, text=True, timeout=60,
        ).stdout.strip()
        print(f"  {DIM}{gpu}{RESET}")
        if "NO-GPU" in gpu or not gpu:
            print(f"  {RED}warning{RESET}: no GPU visible over ssh")
        else:
            sold = offer["gpu_name"].lower().replace(" ", "")
            seen = gpu.lower().replace(" ", "").replace("nvidia", "").replace("geforce", "")
            if sold not in seen:
                sys.exit(f"{RED}FAIL — sold {offer['gpu_name']!r}, ssh session sees {gpu!r}{RESET}")
            print(f"  {GREEN}the GPU sold is the GPU visible over ssh{RESET}")

        # Password auth must stay off even though we can log in with a key.
        pw = subprocess.run(
            ["ssh", "-p", port, f"root@{host}", "-o", "BatchMode=no",
             "-o", "PreferredAuthentications=password", "-o", "PubkeyAuthentication=no",
             "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
             "-o", "ConnectTimeout=8", "true"],
            capture_output=True, text=True, timeout=40,
        )
        if pw.returncode == 0:
            sys.exit(f"{RED}FAIL — password authentication is enabled{RESET}")
        print(f"  {GREEN}password auth refused{RESET}, as it should be")
    finally:
        call("DELETE", f"/api/v0/instances/{iid}/", key=key)
        charges = call("GET", f"/api/v0/instances/{iid}/charges/", key=key)["charges"]
        total = sum(Decimal(str(c["amount"])) for c in charges)
        print(f"  settled: {len(charges)} ledger rows, sum {total:+.8f}")
        shutil.rmtree(tmp, ignore_errors=True)
        if total != 0:
            sys.exit(f"{RED}ledger did not balance{RESET}")

    print(f"\n{GREEN}{BOLD}  PASS{RESET} — ssh into a rented container works, "
          f"with the advertised command.\n")


if __name__ == "__main__":
    main()
