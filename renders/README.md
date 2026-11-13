# Console renders

Captured from the production build (nginx, `docker compose`) against the live
stack and the real three-machine fleet. Regenerate with `make shots`.

| File | Page | What it shows |
|---|---|---|
| `search.png` | `/create` | Marketplace, ranked by DLPerf per dollar, verified-only filter on |
| `instances.png` | `/instances` | Running rental with its live port mapping and spend |
| `instance-detail.png` | `/instances/3` | Cost split, port table, and the ledger closing at zero |
| `billing.png` | `/billing` | Prepaid credit and the per-second ledger stream |
| `machines.png` | `/machines` | Renter key against a host-only page: the auth error path |
| `fleet.png` | `/machines` | Host view of all three machines across three GPU generations |

`fleet.png` is the interesting one: the RTX 3090 shows `UNVERIFIED` + `UNLISTED`
with the reason `disk_space 6.4 < 40.0 GB`. Nobody unlisted it by hand — the
control plane pulled it off the market when the agent reported hardware that
could not pass verification.
