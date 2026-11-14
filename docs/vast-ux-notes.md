# How Vast.ai actually does it

Observed directly in the Vast.ai console, 23 Aug 2026. These are the two flows
this clone was missing: choosing what to run, and getting into it afterwards.

## 1. Choosing a stack comes first

The search page opens with a template slot in the upper left reading **"No
template selected / Select Template"**. It is not an afterthought buried in an
advanced section — you are expected to choose *what to run* before you choose
*what to run it on*.

The picker shows **37 templates**, filtered by Recommended / My Templates / My
Recent / Popular / Serverless, with a search box and tag chips for `ARM`, `SSH`,
`Jupyter`, `VM`. Each card carries capability tags (`Cuda 12.9`, `ARM`, `SSH`,
`Jupyter`), the Docker Hub image URL, and actions: use, edit, readme.

Recommended set includes: NVIDIA CUDA, PyTorch (Vast), All-in-One App Studio,
Linux Desktop Container, Pinokio, vLLM, vLLM Omni, SGLang, Llama.cpp. A separate
**Model Library** offers ready-to-go model templates.

### What a template actually contains

From the PyTorch (Vast) config editor:

| Field | Example |
|---|---|
| Name / Description | `PyTorch (Vast)` / `PyTorch for Nvidia CUDA` |
| Image Path:Tag | `vastai/pytorch:cuda-12.8.1-auto` |
| Version Tag | `cuda-12.8.1-auto` (dropdown) |
| Docker Options | `-p 1111:1111 -p 8080:8080 … -e OPEN_BUTTON_PORT="1111"` |
| Ports | structured rows, each TCP/UDP: 1111, 6006, 8080, 8384, 10100, 10200, 72299 |
| Environment Variables | structured key/value, with Batch Paste |
| **Launch Mode** | three cards: Jupyter+SSH / Interactive shell SSH / Docker ENTRYPOINT |
| On-start Script | `entrypoint.sh` |
| Extra Filters | `cpu_arch in ['amd64', 'arm64']` |

Two things worth copying:

**Launch mode is a first-class choice, not a checkbox.** Jupyter mode adds
sub-options ("Use Jupyter Lab interface", "Jupyter direct HTTPS — much faster,
but requires first loading our TLS certificate").

**Templates carry search filters.** `Extra Filters` is why the docs say "the
search will update to show compatible machines" — an ARM-only image constrains
which machines can even appear.

### The port convention

- `1111` — Instance Portal (the landing page the Open button hits)
- `8080` — Jupyter
- `6006` — TensorBoard
- `8384` — Syncthing

`PORTAL_CONFIG` wires it together, formatted as pipe-separated entries:
`localhost:1111:11111:/:Instance Portal|localhost:8080:18080:…`
That is how the portal knows which apps exist and what to link to.

## 2. Connecting

The instance card's **main button doubles as the status indicator**:

| State | Meaning |
|---|---|
| Open | loaded — click to access in the browser |
| Connect | loaded — click for SSH info |
| Inactive | stopped, data preserved |
| Offline | machine disconnected from Vast |
| Scheduling | waiting for a GPU to free up |
| Creating / Loading / Connecting | provisioning, pulling image, verifying |

Beside it sits a toolbar: start, destroy, stop, migrate, cloud sync, recycle,
LOG, label, report, and a key icon.

The key icon opens **Manage SSH Keys for Instance**, which has three parts:

1. **Your SSH Keys** — account-level keys, copyable
2. **Instance SSH Keys** — keys attached to *this* instance, add/remove
3. **SSH Connect** — a ready-to-paste command:

```
ssh -p 34338 root@ssh6.vast.ai -L 8080:localhost:8080
```

Labelled *Proxy SSH Connect*, so it relays through `ssh6.vast.ai` rather than
hitting the host directly. The `-L 8080:localhost:8080` tunnel is pre-baked so
Jupyter works the moment you connect.

Key auth only — password auth is disabled on instances.

The Instance Portal additionally creates a Cloudflare tunnel per open port
(`https://four-random-words.trycloudflare.com`) and redirects to it once
reachable, falling back to `http://ip:port` if the tunnel is slow.

## What this clone was missing

- No stack choice at all: Rent hardcoded `python:3.11-alpine`.
- No launch mode concept.
- No connection affordance: the UI showed a port table but never an `ssh`
  command, an Open button, or any way in.
