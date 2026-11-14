# vastre

A working GPU rental marketplace: hosts list machines, renters rent them by the
second, containers launch on real hardware, and money moves through a ledger
that balances to zero.

This is the vertical slice of Vast.ai — the full rental loop, end to end, with
nothing stubbed on the critical path.

```
make venv          # python deps
make up            # postgres + control plane + console, from clean
make demo          # the eight steps of a rental, unattended
make test          # 96 tests
make gpu-check     # rent a GPU offer, prove the container sees that GPU
```

`make demo` finishes by printing the ledger and exits non-zero if it does not
balance.

```
      LEDGER
      rows                                90
      renter                     -0.00162975
      host                       +0.00130376
      platform                   +0.00032599
      ------------------------------
      SUM                        +0.00000000

      effective take   20.00%

      PASS — ledger balances to zero; renter debited and host credited to the cent.
```

## What runs

| Component | Stack | What it does |
|---|---|---|
| `api/` | FastAPI, SQLAlchemy, Postgres | Control plane. ~26 endpoints, offer search, contracts, metering. |
| `agent/` | Python, docker CLI | Host daemon. Probes hardware, heartbeats, launches containers. |
| `web/` | React, Vite, React Context | Console. Search, instances, billing, host machines. |
| `cli/` | Python | `vastre search-offers`, `create-instance`, `show-machines`, … |

## The loop

1. **Agent registers.** `POST /api/v0/daemon/identify/` with a host API key
   returns a machine key. Only the machine key is used afterwards, so the host's
   account credential never has to live on a rented box.
2. **Agent reports hardware.** Real `nvidia-smi`, real CPU/RAM/disk, plus a probe
   of whether Docker can actually pass a GPU through. Verification scores it.
3. **Host prices it.** The machine becomes a listed offer.
4. **Renter picks a template.** A template is the stack: image, launch mode
   (Jupyter / SSH / Entrypoint), ports, env, on-start script — and search
   filters, so an image needing 16 GB of VRAM never shows a 6 GB card.
5. **Renter searches and rents.** Offers are synthesised from spare capacity,
   ranked by DLPerf per dollar. Contract terms lock at rental time.
6. **Agent launches.** Container with pinned GPU indices, a disk quota, and every
   requested port mapped to a random external port on the host's shared IP.
7. **Meter bills.** Per-second compute + storage + bandwidth against prepaid
   credit, with a hard stop at zero.
8. **Renter connects.** `GET /instances/{id}/connect/` returns the `ssh` command
   to paste (with a port tunnel pre-baked) and the URLs to click. A port table
   is not a connection.
9. **Destroy settles.** Final partial second is billed, capacity is released.

The control plane never connects *into* a host. Hosts are behind NAT and are not
trusted, so every interaction is initiated by the agent: each heartbeat carries
local container state up and brings desired state back down, and the agent
reconciles. That one constraint drives most of the design.

## Design notes

**Money is `Numeric(18,8)`, never float.** GPU-seconds cost fractions of a cent,
and the ledger has to close exactly. Every charge writes three rows — renter
debit, host credit, platform take — where the platform's share is the exact
remainder rather than a second rounding, so the three always sum to zero.

**Charges come from elapsed wall-clock, not tick count.** A slow or skipped
metering tick bills the same total as a punctual one. There is a test for this.

**Offers are not a table.** A machine with spare GPUs yields one synthetic offer
per legal slice size, because one machine can carry several independent
contracts at once. `min_gpu` sets the slicing granularity.

**Postgres does the searching.** 54-dimension filtering over live offers does not
need Elasticsearch at this scale; machine-level predicates run in SQL and
slice-level ones run over the synthesised rows.

**Isolation is plain unprivileged Docker.** No gVisor, no Kata. That is what the
real product does; protecting renters *from hosts* is handled by market
segmentation (a vetted tier), not by cryptography.

## Getting in

Templates declare a **launch mode**, and the agent provisions the container to
match. It does this without rebuilding the image: a bootstrap is written on the
host and bind-mounted read-only at `/vastre`, then runs as the container's PID 1.

| Mode | What the agent sets up |
|---|---|
| `ssh` | installs and starts sshd, writes your public keys to authorized_keys |
| `jupyter` | the same, plus JupyterLab on 8080 and an Instance Portal on 1111 |
| `entrypoint` | nothing — the image runs exactly as published |

Package-manager detection covers apt, apk, dnf and yum, so stock `ubuntu`,
`python`, `nvidia/cuda` and `pytorch` images all work unmodified. The bootstrap
is deliberately non-fatal: a failed sshd install logs to `/vastre-init.log` and
the workload still starts, because the renter is already paying for the GPU.

Key auth only. `PasswordAuthentication no` is written even if the image ships a
root password.

Verified end to end against the RTX 3090:

```
$ ssh -p 43083 root@192.168.1.252 'hostname; nvidia-smi -L'
06c7f085350e
GPU 0: NVIDIA GeForce RTX 3090 (UUID: GPU-6dd5e0e9-...)
```

`GET /instances/{id}/connect/` returns the command to paste and the URLs to
click. App names come from the template's `PORTAL_CONFIG`, never from guessing
at port numbers.

## Verification

A machine must clear real thresholds before it can be verified: CUDA ≥ 11.8,
reliability > 0.90, > 3 direct ports, PCIe > 2.85 GB/s, ≥ 40 GB disk, ≥ 2 cores
and 8 GB RAM per GPU — and, decisively, **working GPU passthrough**.

That last one is the check that matters and the one that is easy to get wrong.
`nvidia-smi` working does **not** mean `docker run --gpus` works: the NVIDIA
Container Toolkit is a separate install. Renting out a GPU you cannot place
inside a container sells something that does not exist, so the agent probes the
path it will actually rent and the control plane refuses to verify without it.

`DLPerf` here is a placeholder shaped like the real one — a scalar anchored on
published reference points (V100 ≈ 21, 2080 Ti ≈ 14, 1080 Ti ≈ 10) and derated
for PCIe and CPU-per-GPU bottlenecks. The real thing is a model fitted to years
of observed job outcomes and cannot be copied, only re-earned.

## Verified against real hardware

Registered and scored across three machines of three different GPU generations:

| Host | GPU | Driver | CUDA | DLPerf | Verified |
|---|---|---|---|---|---|
| workstation | Quadro P5000 16 GB (Pascal) | 570.211.01 | 12.8 | 5.0 | yes |
| spark-3b62 | GB10 Blackwell (unified 122 GB) | 580.126.09 | 13.0 | 24.0 | yes |
| binyu-Super-Server | RTX 3090 24 GB (Ampere) | 580.126.09 | 13.0 | 17.0 | no — disk 6.4 GB < 40 GB |

Two findings came straight out of that heterogeneity:

- **GB10 reports `[N/A]` for `memory.total`.** Unified-memory parts expose no
  discrete VRAM, so every numeric field out of `nvidia-smi` has to tolerate it;
  the agent falls back to host RAM.
- **A healthy driver does not mean a rentable GPU.** All three had working
  `nvidia-smi`; none could run `docker run --gpus` until the NVIDIA Container
  Toolkit was installed separately. That gap is invisible to every check that
  runs outside a container, which is why the agent probes the path it rents.

### GPU delivery, proven end to end

`binyu-Super-Server` (RTX 3090) now has the toolkit installed and passes
verification with no override. `make gpu-check` rents a verified offer, has the
workload report the GPU it sees from inside the container, and asserts it
against what the offer promised:

```
offer 12001: promises RTX 3090 (24576 MiB) at $0.1414/hr
reported from inside the rented container:
  NVIDIA GeForce RTX 3090, 24576 MiB, GPU-6dd5e0e9-..., 580.126.09
PASS - sold 'RTX 3090', container sees 'NVIDIA GeForce RTX 3090'.
settled: 114 ledger rows, sum +0.00000000
```

The check runs purely over HTTP against the rented port, never the host's docker
socket — the same position a real renter is in. Selling a GPU you cannot deliver
is the defining failure of a GPU marketplace, and it is exactly what no
outside-the-container check can catch.

### Running the fleet

`make fleet-install` installs the agent as a **systemd unit** on localhost and
every host in `FLEET_HOSTS`, and `make fleet-status` reports whether it is up:

```
--- localhost --- active
--- spark --- active
--- server --- active
  [18] Quadro P5000   online=True  verified=False workstation
  [19] GB10           online=True  verified=False spark-3b62
  [20] RTX 3090       online=True  verified=True  binyu-Super-Server
```

This matters more than it looks. An agent started over ssh dies with that
session, which is how a machine silently drops out of the marketplace. The unit
is `Restart=always` and `enabled`, so it survives logout, `kill -9` and reboot.
The API key lives in a root-only `/opt/vastre/agent.env` rather than the unit
file, so it does not appear in `systemctl cat` or process listings.

Note the two `verified=False` rows: those hosts have healthy drivers but no
NVIDIA Container Toolkit, so the control plane refuses to list them. That is the
passthrough gate working, not a bug.

## What is faked, precisely

- **GPU passthrough is real, but the escape hatch still exists.**
  `ALLOW_NO_GPU_PASSTHROUGH` now defaults to **0**, and a verified machine has
  genuinely proven `docker run --gpus` works. Setting it to 1 lets a host
  without the NVIDIA Container Toolkit list anyway and run rentals CPU-only,
  which is useful on a laptop. **Never set it in a real deployment** — it lets a
  machine advertise GPUs it cannot deliver.
- **Hardware probing falls back to a simulated profile** when no NVIDIA GPU is
  present (`--simulate rtx4090|rtx3090|h100`), so the stack runs on a laptop or
  in CI. Everything above `nvidia-smi` is the real code path.
- **Disk quotas degrade.** Per-container limits use `--storage-opt size=`, which
  needs XFS with project quotas. On overlay2 without pquota Docker rejects it and
  the agent retries without the quota rather than failing the rental. Production
  would refuse to list such a host instead.
- **Payments are Stripe test-mode shaped, not integrated.** Top-ups credit the
  ledger directly; there is no PaymentIntent confirmation and no payout rail.
- **Bandwidth metering reads `docker stats`,** which is coarse and container-
  scoped rather than billed at the network edge.
- **`/api/v0/users/` is open signup** with no auth, for demo convenience.

## Interruptible rentals

Two kinds of contract compete for a machine's GPUs. On-demand is a promise: the
renter owns that capacity until they release it. Interruptible is an auction —
cheaper, but it runs only while nobody outbids it and no on-demand renter wants
the hardware.

`api/app/scheduler.py` is the single place that decides who runs, so the priority
rule has one implementation rather than one per call site. On-demand outranks
every bid; among bids the higher price wins; ties favour the incumbent so
rentals do not churn on equal prices.

A preempted instance releases its GPUs but keeps its disk, stops being billed
for compute, keeps being billed for storage, and resumes on its own when
capacity returns. `make preempt-check` proves it end to end:

```
  [1] low bid  $0.05/GPU-hr -> instance 18   running
  [2] high bid $0.09/GPU-hr -> instance 19; preempted [18]
      loser stopped, data kept / winner running
  [3] loser billed no compute while preempted (storage continues)
  [4] winner destroyed; loser resumed automatically

    loser   instance 18   162 rows  sum +0.00000000  balanced
    winner  instance 19   123 rows  sum +0.00000000  balanced
```

## Volumes

Storage that outlives the instance that mounted it. Volumes are machine-local,
as the real product's are: the bytes sit on one host's disk, so a volume can
only attach to instances on that machine. Making them portable would mean a
network filesystem and a different performance story.

They bill independently of any instance — that is what you are paying for — at a
rate locked when the volume is created, so a host cannot reprice storage you
already committed to. Deleting one is refused while an instance still mounts it.

Verified on the RTX 3090: wrote `/workspace/data.txt`, destroyed the instance
entirely, rented a fresh one, mounted the same volume, and read the file back.

## Reserved contracts

Pre-pay for a term and the rate drops: 10% at a week, 25% at a month, 50% at a
quarter. The money becomes **escrow held against that contract**, not revenue —
it is still the renter's until metered away, which is precisely what makes an
early cancellation refundable. Nothing is posted to the ledger when you reserve,
because no money has changed hands yet.

Metering then draws the escrow down first and only falls back to account credit
once it is empty, so an expired reservation degrades to ordinary on-demand
rather than stopping dead. The discount comes out of the whole pie: the host
earns 80% of the *discounted* rate, not 80% of the full one.

Verified live: reserved 30 days on a $0.14/hr contract for **$75.60** (from
$100.80), ran briefly, cancelled, and **$75.5988 came back** — with the ledger
still at 0.00000000 across 267 rows.

## Teams and scoped keys

An account's primary API key can do anything the account can, including spend
its money. Scoped keys exist so a CI job or a shared script can be given
something weaker: a `readonly` key may GET but is refused every write, enforced
once in `auth.py` rather than remembered at each of thirty routes. A key's value
is returned exactly once, at creation; listing them shows a preview only.

Teams grant members role-limited access to the owner's resources rather than
owning anything themselves, which keeps billing unambiguous — there is always
exactly one account the money comes from. Roles are ordered
`viewer < member < admin < owner`, and a non-member gets a 404 rather than a
403, so team existence is not leaked.

## Not built

Cloud sync,
serverless autoscaling, VMs, clusters and overlay networks, teams and RBAC, 2FA,
real payouts, SOC 2. These are roughly half the effort of the full product and
were deliberately cut to reach a working loop.

## Known rough edges

- Rounding at 8 dp means the effective take rate wobbles a few hundredths of a
  percent around 20% on very small charges, because the platform absorbs the
  remainder each tick. Production would carry fractional remainders forward or
  meter on a coarser interval.
- The metering sweep loads every live instance each tick. Fine for hundreds,
  not for hundreds of thousands.
- Agent state lives in one JSON file; there is no crash-consistency story.
- Reliability is a static 1.0, not measured from observed uptime, so the
  reliability filter is currently decorative.
- `docker compose` v2 is required. Legacy `docker-compose` v1.29 cannot run this
  (it reads `ContainerConfig`, removed from image inspect in Docker 25+). The
  Makefile auto-detects whichever binary is present.

## Layout

```
api/app/       models, search, billing, verification, routes/
agent/         agent.py — the host daemon
cli/vastre.py  command line client
web/src/       console: pages/, lib/
scripts/       demo.py (the 8 steps), shoot.py (screenshots)
tests/         billing math, filter grammar, integration
```

## Configuration

Copy `.env.example` to `.env`; compose reads it automatically. Override any port
that collides with something already running on your machine:

```
WEB_PORT=5190
API_PORT=8000
DB_PORT=55432
```

Compose v2 is required — see Known rough edges.
