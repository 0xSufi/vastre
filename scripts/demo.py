#!/usr/bin/env python3
"""End-to-end demo: the eight steps of a rental, unattended.

Drives the real API over HTTP against a real agent and real Docker. Nothing is
stubbed. Exits non-zero if the ledger does not balance to the cent.

  1. agent registers, self-tests, reports hardware
  2. host prices the machine; it becomes a listed offer
  3. renter searches offers with filters
  4. renter creates an instance from a template
  5. agent launches the container with GPU pinning and port mapping
  6. renter reaches the workload over its mapped port
  7. meter bills per second; credit decrements
  8. destroy settles the contract and credits the host
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal

API = os.environ.get("VASTRE_SERVER", "http://localhost:8000")
BOLD, DIM, GREEN, RED, YELLOW, RESET = (
    "\033[1m", "\033[2m", "\033[32m", "\033[31m", "\033[33m", "\033[0m",
)

step_n = 0


def step(msg):
    global step_n
    step_n += 1
    print(f"\n{BOLD}[{step_n}/8] {msg}{RESET}")


def info(msg):
    print(f"      {msg}")


def ok(msg):
    print(f"      {GREEN}✓{RESET} {msg}")


def fail(msg):
    print(f"      {RED}✗ {msg}{RESET}")
    sys.exit(1)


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
        detail = e.read().decode()[:300]
        fail(f"{method} {path} -> {e.code}: {detail}")


def wait_for(predicate, timeout=180, interval=2, what="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    fail(f"timed out after {timeout}s waiting for {what}")


def main():
    print(f"{BOLD}vastre end-to-end demo{RESET}  ({API})")

    # Health check first so failures are legible rather than a stack trace.
    try:
        call("GET", "/healthz")
    except SystemExit:
        raise
    except Exception:
        fail(f"control plane not reachable at {API}")

    # Fresh accounts per run. The final assertions compare account-level balance
    # deltas against this contract's ledger, so a reused account carrying
    # charges from an earlier run would make them disagree for no good reason.
    run_id = os.urandom(4).hex()
    host = call("POST", f"/api/v0/users/?email=demo-host-{run_id}@example.com&is_host=true")
    renter = call("POST", f"/api/v0/users/?email=demo-renter-{run_id}@example.com")
    hk, rk = host["api_key"], renter["api_key"]
    os.makedirs(".demo", exist_ok=True)
    # Deliberately NOT .demo/host.key: that file is the fleet's identity, baked
    # into the systemd units, and a demo run minting fresh accounts must not
    # silently repoint the whole fleet at an account with no machines.
    open(".demo/demo-host.key", "w").write(hk)
    open(".demo/demo-renter.key", "w").write(rk)
    open(".demo/renter.key", "w").write(rk)

    # ---------------------------------------------------------------- 1 --
    step("Host agent registers, self-tests and reports hardware")
    # State is scoped to this run. A machine key is bound to the host account
    # that claimed it, so reusing a previous run's state against this run's
    # fresh host account is correctly rejected with a 403.
    agent_state = os.path.abspath(f".demo/agent-{run_id}")
    env = {
        **os.environ,
        "VASTRE_SERVER": API,
        "VASTRE_API_KEY": hk,
        "AGENT_STATE_DIR": agent_state,
        "PORT_RANGE_START": os.environ.get("PORT_RANGE_START", "41000"),
        "PORT_RANGE_END": os.environ.get("PORT_RANGE_END", "41100"),
        "HEARTBEAT_INTERVAL": "2",
    }
    python = os.environ.get("PYTHON", sys.executable)
    boot = subprocess.run(
        [python, "agent/agent.py", "--once"], env=env, capture_output=True, text=True,
        timeout=400,
    )
    for line in (boot.stdout or "").strip().splitlines():
        info(DIM + line + RESET)
    if boot.returncode != 0:
        fail(f"agent failed: {(boot.stderr or '')[-400:]}")

    # Use the machine this agent just claimed, not simply the host's first one:
    # a host accumulates machines across runs and the older ones are offline.
    state_path = os.path.join(agent_state, "machine.json")
    try:
        claimed_id = json.load(open(state_path))["machine_id"]
    except (OSError, ValueError, KeyError):
        fail(f"agent wrote no machine id to {state_path}")

    machines = call("GET", "/api/v0/machines/", key=hk)["machines"]
    m = next((x for x in machines if x["id"] == claimed_id), None)
    if m is None:
        fail(f"machine {claimed_id} not visible to the host account")
    ok(f"machine {m['id']}: {m['num_gpus']}x {m['gpu_name']}, dlperf {m['dlperf']}")
    if m["unmet_requirements"]:
        info(f"{YELLOW}unmet: {m['unmet_requirements']}{RESET}")

    agent = subprocess.Popen(
        [python, "agent/agent.py"], env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    try:
        # ------------------------------------------------------------ 2 --
        step("Host sets a price; the machine becomes a listed offer")
        price = 0.50
        if not m.get("gpu_passthrough"):
            info(
                f"{YELLOW}this host cannot pass a GPU into a container "
                f"({m.get('passthrough_msg')}).{RESET}"
            )
            info(
                "The control plane refuses to list such a machine, which is "
                "correct: it would be selling GPUs it cannot deliver."
            )
            info(
                "To run this demo here anyway, start the API with "
                "ALLOW_NO_GPU_PASSTHROUGH=1 (rentals then run CPU-only)."
            )
            info("To do it properly, install the NVIDIA Container Toolkit and "
                 "use `make gpu-check`.")
        call(
            "PUT", f"/api/v0/machines/{m['id']}/asks/",
            {"dph_base": price, "storage_cost": 0.10, "inet_up_cost": 4.0,
             "inet_down_cost": 2.0, "min_gpu": 1},
            key=hk,
        )
        ok(f"listed at ${price:.2f}/GPU-hr")

        # ------------------------------------------------------------ 3 --
        step("Renter searches the marketplace")
        offers = wait_for(
            lambda: call("POST", "/api/v0/bundles/", {"dph_total": {"lte": 100}}, key=rk)["offers"],
            what="an offer to appear",
        )
        for o in offers[:5]:
            info(
                f"offer {o['id']}: {o['gpu_name']} x{o['num_gpus']}  "
                f"${o['dph_total']:.4f}/hr  perf/$ {o['dlperf_per_dphtotal']:.1f}"
            )
        offer = next((o for o in offers if o["machine_id"] == m["id"]), offers[0])
        ok(f"{len(offers)} offer(s); selected {offer['id']}")

        # ------------------------------------------------------------ 4 --
        step("Renter tops up prepaid credit and rents")
        call("POST", "/api/v0/users/current/credit/", {"amount": 5.00}, key=rk)
        start_credit = Decimal(str(call("GET", "/api/v0/users/current/", key=rk)["credit"]))
        ok(f"credit ${start_credit:.8f}")

        created = call(
            "PUT", "/api/v0/instances/",
            {
                "machine_id": offer["machine_id"],
                "num_gpus": offer["num_gpus"],
                "image": "python:3.11-alpine",
                "disk_gb": 10,
                "ports": ["8080/tcp"],
                "ssh": False,
                "label": "demo",
                "onstart": (
                    "echo vastre-demo-payload > /index.html && "
                    "cd / && python -m http.server 8080"
                ),
            },
            key=rk,
        )
        iid = created["new_contract"]
        ok(f"contract {iid} at ${created['instance']['dph_total']:.4f}/hr (locked)")

        # ------------------------------------------------------------ 5 --
        step("Agent launches the container and maps ports")
        inst = wait_for(
            lambda: (
                lambda i: i if i["actual_status"] == "running" and i["port_map"] else None
            )(call("GET", f"/api/v0/instances/{iid}/", key=rk)["instances"]),
            timeout=300,
            what="the container to reach running",
        )
        ok(f"running; gpu idx {inst['gpu_idxs']}, ports {inst['port_map']}")

        # ------------------------------------------------------------ 6 --
        step("Renter reaches the workload over its mapped port")
        ext = inst["port_map"].get("8080/tcp")
        if not ext:
            fail("no external port was mapped for 8080/tcp")

        def fetch():
            try:
                with urllib.request.urlopen(
                    f"http://localhost:{ext}/index.html", timeout=5
                ) as r:
                    return r.read().decode().strip()
            except Exception:
                return None

        body = wait_for(fetch, timeout=120, what="the workload to serve traffic")
        if "vastre-demo-payload" not in body:
            fail(f"unexpected response from the rented container: {body!r}")
        ok(f"GET localhost:{ext}/index.html -> {body!r}")

        # ------------------------------------------------------------ 7 --
        step("Meter bills per second while it runs")
        info("running for 10s...")
        time.sleep(10)
        inst = call("GET", f"/api/v0/instances/{iid}/", key=rk)["instances"]
        mid_credit = Decimal(str(call("GET", "/api/v0/users/current/", key=rk)["credit"]))
        ok(
            f"compute ${inst['cost_compute']:.8f}  storage ${inst['cost_storage']:.8f}  "
            f"credit ${mid_credit:.8f}"
        )
        if mid_credit >= start_credit:
            fail("credit did not decrease while the instance ran")

        # ------------------------------------------------------------ 8 --
        step("Destroy settles the contract and credits the host")
        call("DELETE", f"/api/v0/instances/{iid}/", key=rk)
        time.sleep(3)
        end_credit = Decimal(str(call("GET", "/api/v0/users/current/", key=rk)["credit"]))
        host_earn = Decimal(str(call("GET", "/api/v0/users/current/", key=hk)["earnings"]))
        charges = call("GET", f"/api/v0/instances/{iid}/charges/", key=rk)["charges"]

        totals = {}
        for c in charges:
            totals[c["party"]] = totals.get(c["party"], Decimal(0)) + Decimal(str(c["amount"]))
        ledger_sum = sum(totals.values())
        spent = start_credit - end_credit

        print(f"\n{BOLD}      LEDGER{RESET}")
        print(f"      {'rows':<12}{len(charges):>18}")
        for party in ("renter", "host", "platform"):
            print(f"      {party:<12}{totals.get(party, Decimal(0)):>+18.8f}")
        print(f"      {'-'*30}")
        print(f"      {'SUM':<12}{ledger_sum:>+18.8f}")
        print()
        print(f"      renter debited   ${spent:.8f}")
        print(f"      host credited    ${host_earn:.8f}")
        platform = totals.get("platform", Decimal(0))
        print(f"      platform kept    ${platform:.8f}")
        gross = -totals.get("renter", Decimal(0))
        if gross > 0:
            print(f"      effective take   {platform / gross * 100:.2f}%")

        problems = []
        if ledger_sum != 0:
            problems.append(f"ledger does not balance: {ledger_sum}")
        if spent != gross:
            problems.append(f"renter debit {spent} != ledger renter total {gross}")
        if host_earn != totals.get("host", Decimal(0)):
            problems.append("host earnings do not match the ledger")
        if end_credit < 0:
            problems.append("credit went negative")
        if problems:
            for p in problems:
                fail(p)

        print(f"\n{GREEN}{BOLD}      PASS{RESET} — ledger balances to zero; "
              f"renter debited and host credited to the cent.\n")
    finally:
        agent.terminate()
        try:
            agent.wait(timeout=10)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    main()
