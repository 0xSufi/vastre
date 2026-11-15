#!/usr/bin/env python3
"""Host daemon.

Registers the machine, reports hardware, then runs a reconcile loop: each tick
it heartbeats its view of local containers to the control plane and receives the
desired state back, then makes reality match.

The control plane never connects *in* to a host. Hosts are behind NAT, on
residential links, and are not trusted; every interaction is initiated from
here. That single constraint drives most of the design.

Real Docker is used throughout. Only the hardware probe falls back to a
simulated profile when there is no NVIDIA GPU present, so this agent can be
exercised on a laptop or in CI. Everything above nvidia-smi is the real path.
"""
import argparse
import json
import os
import platform
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

from bootstrap import PORTAL_PY, render_init

STATE_DIR = Path(os.environ.get("AGENT_STATE_DIR", "/var/lib/vastre"))
# Per-instance bootstrap files, bind-mounted read-only into each container.
INSTANCE_DIR = STATE_DIR / "instances"
# Volume data lives outside the per-instance tree on purpose: it must survive
# the instance that mounted it being destroyed.
VOLUME_DIR = STATE_DIR / "volumes"
HEARTBEAT_INTERVAL = float(os.environ.get("HEARTBEAT_INTERVAL", "3"))

# Ports handed out to containers. Real hosts expose a bounded range and the
# control plane advertises the count as direct_port_count.
PORT_RANGE_START = int(os.environ.get("PORT_RANGE_START", "40000"))
PORT_RANGE_END = int(os.environ.get("PORT_RANGE_END", "40200"))

MAX_PORTS_PER_INSTANCE = 64

# Backoff bounds for the heartbeat loop. Auth failures are terminal after a few
# tries; network failures back off but retry forever.
MAX_BACKOFF = float(os.environ.get("MAX_BACKOFF", "300"))
MAX_AUTH_FAILURES = int(os.environ.get("MAX_AUTH_FAILURES", "5"))


def log(msg):
    print(f"[agent] {msg}", flush=True)


# --------------------------------------------------------------- hardware ---
def _num(text, default=0.0):
    """nvidia-smi reports '[N/A]' for fields a device does not expose.

    Unified-memory parts such as GB10 return [N/A] for memory.total, so every
    numeric field coming out of nvidia-smi has to tolerate it.
    """
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return default


def _unified_memory_mb() -> int:
    """Fall back to host RAM for unified-memory GPUs that report no VRAM."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def _nvidia_smi():
    """Query real GPUs. Returns None when there is no usable NVIDIA stack."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version,compute_cap",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        return None

    rows = [r.strip() for r in out.strip().splitlines() if r.strip()]
    if not rows:
        return None
    parts = [c.strip() for c in rows[0].split(",")]
    name = parts[0] if parts else "UNKNOWN"
    mem_mb = int(_num(parts[1] if len(parts) > 1 else None, 0))
    driver = parts[2] if len(parts) > 2 else None
    cc_int = int(_num(parts[3] if len(parts) > 3 else None, 0) * 100)

    if mem_mb <= 0:
        # Unified-memory device (e.g. GB10): VRAM is host RAM.
        mem_mb = _unified_memory_mb()

    # nvidia-smi prefixes names inconsistently across generations.
    name = name.replace("NVIDIA ", "").replace("GeForce ", "").strip()

    return {
        "gpu_name": name,
        "num_gpus": len(rows),
        "gpu_ram_mb": mem_mb,
        "driver_version": driver,
        "compute_cap": cc_int,
        "cuda_max_good": _cuda_version(),
    }


def _cuda_version() -> float:
    """Max CUDA version the installed driver supports, per nvidia-smi."""
    try:
        out = subprocess.check_output(["nvidia-smi"], text=True, timeout=15)
        for token in out.split():
            if token.count(".") == 1 and token.replace(".", "").isdigit():
                pass
        marker = "CUDA Version:"
        if marker in out:
            return float(out.split(marker, 1)[1].split()[0])
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        pass
    return 0.0


def gpu_passthrough_ok() -> tuple[bool, str]:
    """Can Docker actually hand a GPU to a container on this host?

    A working driver is not the same thing as a working container runtime.
    nvidia-smi can be perfectly healthy while `docker run --gpus` fails, because
    the NVIDIA Container Toolkit is a separate install. A GPU marketplace has to
    test the path it will actually rent out, not the one that is easy to check.
    """
    if not shutil.which("docker"):
        return False, "docker not installed"
    try:
        info = subprocess.run(
            ["docker", "info", "--format", "{{json .Runtimes}}"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if "nvidia" not in (info.stdout or ""):
            return False, "nvidia container runtime not registered with docker"
    except (subprocess.SubprocessError, OSError) as e:
        return False, f"docker info failed: {e}"

    try:
        probe = subprocess.run(
            ["docker", "run", "--rm", "--gpus", "all", "ubuntu:22.04", "nvidia-smi", "-L"],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if probe.returncode != 0:
            return False, (probe.stderr or "gpu probe failed").strip()[:200]
    except (subprocess.SubprocessError, OSError) as e:
        return False, f"gpu probe failed: {e}"
    return True, "ok"


SIMULATED_PROFILES = {
    "rtx4090": {
        "gpu_name": "RTX 4090",
        "num_gpus": 2,
        "gpu_ram_mb": 24564,
        "driver_version": "550.90.07",
        "compute_cap": 890,
        "cuda_max_good": 12.4,
    },
    "rtx3090": {
        "gpu_name": "RTX 3090",
        "num_gpus": 4,
        "gpu_ram_mb": 24576,
        "driver_version": "535.183.01",
        "compute_cap": 860,
        "cuda_max_good": 12.2,
    },
    "h100": {
        "gpu_name": "H100 SXM",
        "num_gpus": 8,
        "gpu_ram_mb": 81559,
        "driver_version": "560.35.03",
        "compute_cap": 900,
        "cuda_max_good": 12.6,
    },
}


def _host_facts():
    """CPU, RAM, disk and link facts, read from the real host where possible."""
    cpu_cores = os.cpu_count() or 1
    cpu_ram_mb = 0
    cpu_name = None
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    cpu_ram_mb = int(line.split()[1]) // 1024
                    break
    except OSError:
        pass
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("model name"):
                    cpu_name = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass

    # Rentals live wherever Docker keeps its data, which on a host with a
    # small system disk is not the root filesystem. Measuring "/" on such a
    # host under-reports by terabytes and gets the machine refused for
    # verification while sitting on an empty array.
    try:
        usage = shutil.disk_usage(_docker_root_dir())
        disk_gb = round(usage.free / 1e9, 1)
    except OSError:
        disk_gb = 0.0

    return {
        "cpu_name": cpu_name or "unknown",
        "cpu_arch": _cpu_arch(),
        "cpu_cores": cpu_cores,
        "cpu_ram_mb": cpu_ram_mb,
        "disk_name": os.environ.get("DISK_NAME", "local"),
        "disk_space_gb": float(os.environ.get("DISK_SPACE_GB", disk_gb)),
        "disk_bw_mbps": float(os.environ.get("DISK_BW_MBPS", 1200.0)),
        "pcie_bw_gbps": float(os.environ.get("PCIE_BW_GBPS", 11.0)),
        "inet_down_mbps": float(os.environ.get("INET_DOWN_MBPS", 850.0)),
        "inet_up_mbps": float(os.environ.get("INET_UP_MBPS", 620.0)),
        "geolocation": os.environ.get("GEOLOCATION", "Texas, US"),
        "public_ipaddr": os.environ.get("PUBLIC_IP", _guess_ip()),
        "direct_port_count": PORT_RANGE_END - PORT_RANGE_START,
    }


def gpu_samples() -> dict[int, tuple[float, int]]:
    """{gpu index: (utilisation %, memory used MiB)} right now, or {} if unknown.

    One nvidia-smi call per tick, attributed to instances by their pinned
    indices. This is the only signal that tells a rental doing work from one
    that is merely billing.
    """
    if not shutil.which("nvidia-smi"):
        return {}
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used",
             "--format=csv,noheader,nounits"],
            text=True, timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        return {}
    samples = {}
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            samples[int(parts[0])] = (_num(parts[1], 0.0), int(_num(parts[2], 0)))
        except ValueError:
            continue
    return samples


def attribute_gpu(samples: dict, gpu_idxs) -> tuple[float | None, int | None]:
    """Mean utilisation and summed memory over an instance's GPUs; None if unsampled."""
    rows = [samples[i] for i in (gpu_idxs or []) if i in samples]
    if not rows:
        return None, None
    return round(sum(r[0] for r in rows) / len(rows), 1), sum(r[1] for r in rows)


def _cpu_arch() -> str:
    """Docker's platform vocabulary for this CPU: amd64 or arm64."""
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    return m or "unknown"


def _docker_root_dir() -> str:
    """Where dockerd keeps images and container layers; "/" if unknown."""
    try:
        r = subprocess.run(
            ["docker", "info", "--format", "{{.DockerRootDir}}"],
            capture_output=True, text=True, timeout=15,
        )
        path = (r.stdout or "").strip()
        if r.returncode == 0 and path and os.path.isdir(path):
            return path
    except (OSError, subprocess.SubprocessError):
        pass
    return "/"


def _boot_time() -> float:
    """Unix time the host last booted, from /proc/stat. 0.0 if unreadable."""
    try:
        with open("/proc/stat") as f:
            for line in f:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0.0


def _guess_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def probe_hardware(simulate: str | None):
    gpu = _nvidia_smi()
    simulated = gpu is None
    if simulated:
        profile = SIMULATED_PROFILES.get(simulate or "rtx4090")
        log(f"no NVIDIA GPU found; simulating profile {simulate or 'rtx4090'!r}")
        gpu = dict(profile)
    else:
        log(
            f"detected {gpu['num_gpus']}x {gpu['gpu_name']} "
            f"({gpu['gpu_ram_mb']} MB, driver {gpu['driver_version']}, "
            f"CUDA {gpu['cuda_max_good']})"
        )

    passthrough, reason = (True, "simulated") if simulated else gpu_passthrough_ok()
    if not passthrough:
        log(f"GPU passthrough UNAVAILABLE: {reason}")
    facts = _host_facts()
    facts.update(gpu)
    facts["gpu_passthrough"] = passthrough
    facts["passthrough_msg"] = reason
    return facts


# ----------------------------------------------------------------- docker ---
class Docker:
    """Thin wrapper over the docker CLI.

    The CLI is used rather than the SDK so that the exact command is visible in
    logs, which is what a host operator will ask about when something breaks.
    """

    def __init__(self, enabled=True, gpu_passthrough=True):
        self.enabled = enabled and shutil.which("docker") is not None
        # When the NVIDIA container runtime is missing, --gpus is a hard error.
        # Omitting it lets the rental still run (CPU-only), which is the right
        # behaviour for dev but must never be silent in production: the control
        # plane refuses to verify such a machine.
        self.gpu_passthrough = gpu_passthrough
        if not self.enabled:
            log("docker unavailable; containers will be tracked but not launched")

    def _run(self, args, **kw):
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=600, **kw
        )

    def ps(self) -> dict:
        """Return {name: (container_id, state)} for our managed containers."""
        if not self.enabled:
            return {}
        r = self._run(
            ["ps", "-a", "--filter", "label=vastre.instance", "--format", "{{json .}}"]
        )
        out = {}
        for line in r.stdout.strip().splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[row.get("Names", "")] = (row.get("ID", ""), (row.get("State") or "").lower())
        return out

    def create(self, name, spec, gpu_idxs, port_map, quota_gb, boot_dir=None):
        args = ["run", "-d", "--name", name, "--label", "vastre.instance"]

        # Bootstrap directory: authorized_keys, the init script, and the portal.
        # Read-only so a tenant cannot rewrite what runs as their PID 1.
        if boot_dir:
            args += ["-v", f"{boot_dir}:/vastre:ro"]

        # A volume outlives the instance, so it is mounted read-write from a
        # path the instance teardown never touches.
        vol_id, vol_mount = spec.get("volume_id"), spec.get("volume_mount")
        if vol_id and vol_mount:
            vpath = VOLUME_DIR / str(vol_id)
            vpath.mkdir(parents=True, exist_ok=True)
            args += ["-v", f"{vpath.resolve()}:{vol_mount}"]

        # GPU pinning: the container sees only the indices allocated to it.
        if gpu_idxs and self.gpu_passthrough:
            args += ["--gpus", f'device={",".join(str(i) for i in gpu_idxs)}']

        # Per-container disk limit. On XFS with pquota this is enforced by the
        # filesystem; elsewhere Docker rejects the option and we proceed without
        # it rather than refusing to start the rental.
        if quota_gb:
            args += ["--storage-opt", f"size={int(quota_gb)}G"]

        # Host RAM ceiling. Without one, a single tenant's runaway process
        # takes every other rental on the machine down with it.
        ram_gb = spec.get("ram_gb")
        if ram_gb:
            args += ["--memory", f"{int(float(ram_gb) * 1024)}m"]

        for internal, external in port_map.items():
            port, _, proto = internal.partition("/")
            args += ["-p", f"{external}:{port}/{proto or 'tcp'}"]

        for k, v in (spec.get("env") or {}).items():
            args += ["-e", f"{k}={v}"]
        # Tell the container where its ports actually landed, the way the real
        # platform does, so software inside can advertise a reachable address.
        for internal, external in port_map.items():
            port, _, proto = internal.partition("/")
            args += ["-e", f"VAST_{(proto or 'tcp').upper()}_PORT_{port}={external}"]

        args.append(spec["image"])
        mode = spec.get("launch_mode") or "entrypoint"
        if boot_dir and mode in ("ssh", "jupyter"):
            # Our bootstrap becomes PID 1 so sshd/jupyter come up before the
            # workload. Entrypoint mode is left completely untouched.
            args += ["sh", "/vastre/init.sh"]
        elif spec.get("onstart"):
            args += ["sh", "-c", spec["onstart"]]

        # A container with this name may already exist: a previous create that
        # was slow to appear in `docker ps`, or an agent restart mid-launch.
        # Adopting it is correct and idempotent; creating a second one is not.
        existing = self.inspect_id(name)
        if existing:
            self.start(name)
            return existing, None

        r = self._run(args)
        if r.returncode != 0:
            if "already in use" in (r.stderr or ""):
                adopted = self.inspect_id(name)
                if adopted:
                    self.start(name)
                    return adopted, None
            # Retry without the storage quota, which is the option most likely
            # to be unsupported on a given host's storage driver.
            if quota_gb and "storage-opt" in (r.stderr or ""):
                log("storage quota unsupported on this driver; retrying without it")
                return self.create(name, spec, gpu_idxs, port_map, None, boot_dir)
            return None, (r.stderr or "").strip()[:500]
        return r.stdout.strip()[:64], None

    def image_present(self, image) -> bool:
        if not self.enabled:
            return True
        return self._run(["image", "inspect", image]).returncode == 0

    def pull(self, image) -> tuple[bool, str | None]:
        """Blocking pull; run it on a thread, never on the heartbeat path."""
        if not self.enabled:
            return True, None
        r = self._run(["pull", "-q", image], timeout=3600)
        if r.returncode != 0:
            return False, (r.stderr or r.stdout or "").strip()[-300:] or "pull failed"
        return True, None

    def inspect_id(self, name):
        """Container id for `name`, or None. Includes stopped containers."""
        if not self.enabled:
            return None
        r = self._run(["inspect", "-f", "{{.Id}}", name])
        return r.stdout.strip()[:64] if r.returncode == 0 and r.stdout.strip() else None

    def exit_info(self, name):
        """(exit_code, finished_at_unix) for a stopped container.

        FinishedAt is what tells a container that finished its work apart from
        one the host rebooted out from under: the former stopped after the
        host came up, the latter before.
        """
        if not self.enabled:
            return None, None
        r = self._run(
            ["inspect", "-f", "{{.State.ExitCode}} {{.State.FinishedAt}}", name]
        )
        if r.returncode != 0 or not r.stdout.strip():
            return None, None
        code, _, finished = r.stdout.strip().partition(" ")
        try:
            code = int(code)
        except ValueError:
            code = None
        finished_ts = None
        if finished and not finished.startswith("0001-"):
            try:
                # Docker prints RFC 3339 with nanoseconds; trim to microseconds.
                head, _, tail = finished.partition(".")
                frac = "".join(c for c in tail if c.isdigit())[:6]
                zone = tail[len("".join(c for c in tail if c.isdigit())):] or "Z"
                iso = f"{head}.{frac or '0'}{zone}".replace("Z", "+00:00")
                import datetime as _dt

                finished_ts = _dt.datetime.fromisoformat(iso).timestamp()
            except ValueError:
                finished_ts = None
        return code, finished_ts

    def start(self, name):
        return self._run(["start", name]).returncode == 0

    def stop(self, name):
        return self._run(["stop", "-t", "5", name]).returncode == 0

    def remove(self, name):
        self._run(["rm", "-f", name])

    def logs(self, name, tail=200):
        """Container stdout/stderr, plus our bootstrap log if there is one."""
        if not self.enabled:
            return ""
        r = self._run(["logs", "--tail", str(tail), name])
        out = (r.stdout or "") + (r.stderr or "")
        boot = self._run(["exec", name, "sh", "-c", "tail -n 60 /vastre-init.log 2>/dev/null"])
        if boot.returncode == 0 and boot.stdout.strip():
            out += "\n--- vastre bootstrap ---\n" + boot.stdout
        return out[-40000:]

    def net_bytes(self, name):
        """Cumulative network counters for billing bandwidth."""
        if not self.enabled:
            return 0, 0
        r = self._run(
            ["stats", "--no-stream", "--format", "{{.NetIO}}", name]
        )
        if r.returncode != 0:
            return 0, 0
        text = r.stdout.strip()
        if "/" not in text:
            return 0, 0
        down, up = (p.strip() for p in text.split("/", 1))
        return _parse_size(up), _parse_size(down)


_UNITS = {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024,
          "mib": 1024**2, "gib": 1024**3, "tib": 1024**4}


def _parse_size(text: str) -> int:
    text = text.strip().lower()
    for unit in sorted(_UNITS, key=len, reverse=True):
        if text.endswith(unit):
            try:
                return int(float(text[: -len(unit)].strip()) * _UNITS[unit])
            except ValueError:
                return 0
    return 0


# ------------------------------------------------------------------ agent ---
class Agent:
    def __init__(self, server, api_key, simulate=None, use_docker=True):
        self.server = server.rstrip("/")
        self.api_key = api_key
        self.simulate = simulate
        self.docker = Docker(enabled=use_docker)
        self.machine_key = None
        self.machine_id = None
        self.ports_used: dict[str, int] = {}
        # Image pulls in flight, by image. A cold pull of a CUDA image takes
        # minutes; doing it inside `docker run` on the heartbeat path made the
        # whole host read as offline for that long and drop off the market.
        self.pulls: dict[str, dict] = {}
        # Containers that stopped before this instant were killed by a host
        # reboot, not by their own workload finishing.
        self.boot_time = _boot_time()
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.state_file = STATE_DIR / "machine.json"

    # -- transport --
    def _post(self, path, payload, key=None):
        r = requests.post(
            f"{self.server}{path}",
            json=payload,
            headers={"Authorization": f"Bearer {key or self.machine_key}"},
            timeout=30,
        )
        r.raise_for_status()
        return r.json()

    def _put(self, path, payload):
        r = requests.put(
            f"{self.server}{path}",
            json=payload,
            headers={"Authorization": f"Bearer {self.machine_key}"},
            timeout=30,
        )
        r.raise_for_status()
        return r.json()

    # -- lifecycle --
    def register(self):
        saved = {}
        if self.state_file.exists():
            try:
                saved = json.loads(self.state_file.read_text())
            except json.JSONDecodeError:
                saved = {}

        res = self._post(
            "/api/v0/daemon/identify/",
            {"hostname": socket.gethostname(), "machine_key": saved.get("machine_key")},
            key=self.api_key,
        )
        self.machine_key = res["machine_key"]
        self.machine_id = res["machine_id"]
        self.state_file.write_text(
            json.dumps({"machine_key": self.machine_key, "machine_id": self.machine_id})
        )
        log(f"registered as machine {self.machine_id}")

    def report_hardware(self):
        hw = probe_hardware(self.simulate)
        # The container runtime probe decides how we launch from here on.
        self.docker.gpu_passthrough = bool(hw.get("gpu_passthrough"))
        res = self._put("/api/v0/daemon/hardware/", hw)
        log(
            f"hardware reported: {hw['num_gpus']}x {hw['gpu_name']} "
            f"dlperf={res.get('dlperf')} verified={res.get('verified')}"
        )
        for reason in res.get("unmet_requirements") or []:
            log(f"  not verified: {reason}")
        return res

    # -- bootstrap --
    def _write_bootstrap(self, spec):
        """Materialise /vastre for one instance. Returns the host path."""
        mode = spec.get("launch_mode") or "entrypoint"
        keys = spec.get("ssh_keys") or []
        wants_portal = "1111/tcp" in (spec.get("ports") or [])
        if mode == "entrypoint" and not wants_portal:
            return None  # nothing to inject; run the image exactly as published

        d = INSTANCE_DIR / str(spec["id"])
        d.mkdir(parents=True, exist_ok=True)
        (d / "authorized_keys").write_text("\n".join(keys) + ("\n" if keys else ""))
        (d / "authorized_keys").chmod(0o644)
        (d / "portal.py").write_text(PORTAL_PY)
        (d / "init.sh").write_text(
            render_init(mode, spec.get("onstart"), wants_portal)
        )
        (d / "init.sh").chmod(0o755)
        return str(d.resolve())

    def _sync_keys(self, name, spec):
        """Push key changes into an already-running container.

        Attaching a key should not require destroying the rental, so the file is
        rewritten on the host and copied in on the next tick.
        """
        keys = spec.get("ssh_keys") or []
        d = INSTANCE_DIR / str(spec["id"])
        f = d / "authorized_keys"
        want = "\n".join(keys) + ("\n" if keys else "")
        if not d.exists() or (f.exists() and f.read_text() == want):
            return
        f.write_text(want)
        if self.docker.enabled:
            self.docker._run(
                ["exec", name, "sh", "-c",
                 "mkdir -p /root/.ssh && cp /vastre/authorized_keys /root/.ssh/authorized_keys "
                 "&& chmod 600 /root/.ssh/authorized_keys"]
            )

    # -- ports --
    def _alloc_ports(self, instance_id, wanted):
        """Map each requested internal port to a free external port.

        There is no per-instance public IP: every container gets a slice of the
        host's shared address, so allocation is global to the machine.
        """
        mapping = {}
        for internal in list(wanted)[:MAX_PORTS_PER_INSTANCE]:
            key = f"{instance_id}:{internal}"
            if key in self.ports_used:
                mapping[internal] = self.ports_used[key]
                continue
            for _ in range(200):
                candidate = random.randint(PORT_RANGE_START, PORT_RANGE_END)
                if candidate in self.ports_used.values():
                    continue
                if _port_free(candidate):
                    self.ports_used[key] = candidate
                    mapping[internal] = candidate
                    break
        return mapping

    PULL_RETRY_SECONDS = 30

    def image_pull_state(self, image) -> str | None:
        """None when the image is local; otherwise a status line to report.

        Starts the pull on a background thread the first time an image is
        missing, so the heartbeat keeps ticking and the renter sees
        "pulling image … (42s)" instead of a host that went dark. A failed
        pull is retried after a cooldown rather than every tick.
        """
        if self.docker.image_present(image):
            self.pulls.pop(image, None)
            return None
        now = time.time()
        p = self.pulls.get(image)
        finished = p is not None and not p["thread"].is_alive()
        if p is None or (finished and now - (p["ended"] or now) >= self.PULL_RETRY_SECONDS):
            p = {"thread": None, "started": now, "ended": None, "error": None}

            def run(entry=p, image=image):
                ok, err = self.docker.pull(image)
                entry["error"] = None if ok else (err or "pull failed")
                entry["ended"] = time.time()

            p["thread"] = threading.Thread(target=run, daemon=True)
            p["thread"].start()
            self.pulls[image] = p
            log(f"pulling image {image} in the background")
        if p["thread"].is_alive():
            return f"pulling image {image} ({int(now - p['started'])}s)"
        if p["error"] is None:
            return None  # pulled; create can proceed this tick
        return f"image pull failed: {p['error']} (retrying)"

    def sample_gpus(self) -> dict:
        """Per-tick GPU utilisation; empty when simulating or without nvidia-smi."""
        if self.simulate:
            return {}
        return gpu_samples()

    def _should_restart(self, name, state, spec) -> bool:
        """Should a non-running container be started again?

        Yes if it never ran, if the host rebooted out from under it, or if the
        control plane's latest request to run post-dates its exit (the renter
        pressed start, or the scheduler resumed a preempted bid). No if it
        stopped on its own after that request: the job is finished.
        """
        if state in ("created", "restarting"):
            return True
        code, finished = self.docker.exit_info(name)
        if finished is None:
            return True  # cannot tell; honour the contract rather than strand it
        if finished < self.boot_time:
            return True
        start_after = float(spec.get("start_after") or 0.0)
        return start_after > finished

    # -- reconcile --
    def reconcile(self, desired):
        running = self.docker.ps()
        reports = []
        samples = self.sample_gpus() if desired else {}

        for spec in desired:
            iid = spec["id"]
            name = f"vastre-{iid}"
            want = spec["intended_status"]
            cid, state = running.get(name, (None, None))

            try:
                if want == "running":
                    if cid is None:
                        pulling = self.image_pull_state(spec["image"])
                        if pulling is not None:
                            reports.append(
                                {"id": iid, "actual_status": "loading", "status_msg": pulling}
                            )
                            continue
                        port_map = self._alloc_ports(iid, spec.get("ports") or [])
                        log(f"launching instance {iid}: {spec['image']} ports={port_map}")
                        reports.append(
                            {
                                "id": iid,
                                "actual_status": "loading",
                                "port_map": port_map,
                                "ssh_port": port_map.get("22/tcp"),
                            }
                        )
                        boot_dir = self._write_bootstrap(spec)
                        cid, err = self.docker.create(
                            name, spec, spec.get("gpu_idxs"), port_map,
                            spec.get("disk_gb"), boot_dir,
                        )
                        if cid is None:
                            reports[-1].update(
                                actual_status="exited", status_msg=f"launch failed: {err}"
                            )
                        else:
                            reports[-1].update(actual_status="running", container_id=cid)
                        continue

                    port_map = {
                        k.split(":", 1)[1]: v
                        for k, v in self.ports_used.items()
                        if k.startswith(f"{iid}:")
                    }
                    if state != "running":
                        if self._should_restart(name, state, spec):
                            log(f"starting instance {iid} (container was {state})")
                            self.docker.start(name)
                        else:
                            # The workload finished on its own. Restarting it
                            # would run a completed job again and keep the
                            # meter going on a rental that is done.
                            code, _ = self.docker.exit_info(name)
                            report = {
                                "id": iid,
                                "actual_status": "exited",
                                "container_id": cid,
                                "port_map": port_map,
                                "ssh_port": port_map.get("22/tcp"),
                                "status_msg": (
                                    f"exited with code {code}" if code is not None else "exited"
                                ),
                            }
                            if spec.get("want_logs"):
                                report["logs"] = self.docker.logs(name)
                            reports.append(report)
                            continue
                    self._sync_keys(name, spec)
                    up, down = self.docker.net_bytes(name)
                    util, mem = attribute_gpu(samples, spec.get("gpu_idxs"))
                    report = {
                        "id": iid,
                        "actual_status": "running",
                        "container_id": cid,
                        "port_map": port_map,
                        "ssh_port": port_map.get("22/tcp"),
                        "bytes_up": up,
                        "bytes_down": down,
                        "gpu_util_pct": util,
                        "gpu_mem_mb": mem,
                    }
                    # Logs are pulled only when asked for: shipping them every
                    # tick would be a lot of traffic for something nobody is
                    # usually watching.
                    if spec.get("want_logs"):
                        report["logs"] = self.docker.logs(name)
                    reports.append(report)

                elif want == "stopped":
                    if cid is not None and state == "running":
                        log(f"stopping instance {iid}")
                        self.docker.stop(name)
                    reports.append({"id": iid, "actual_status": "stopped", "container_id": cid})

            except Exception as e:  # never let one bad container stall the loop
                log(f"instance {iid} reconcile error: {e}")
                reports.append(
                    {"id": iid, "actual_status": "exited", "status_msg": str(e)[:300]}
                )

        # Destroy anything local that the control plane no longer lists.
        wanted_names = {f"vastre-{s['id']}" for s in desired}
        for name in running:
            if name.startswith("vastre-") and name not in wanted_names:
                log(f"removing orphaned container {name}")
                self.docker.remove(name)
                for key in [k for k in self.ports_used if k.startswith(name.split("-")[1] + ":")]:
                    self.ports_used.pop(key, None)

        return reports

    def run(self):
        self.register()
        self.report_hardware()
        log(f"entering heartbeat loop every {HEARTBEAT_INTERVAL}s")
        backoff = HEARTBEAT_INTERVAL
        auth_failures = 0
        while True:
            try:
                res = self._post("/api/v0/daemon/heartbeat/", {"instances": self._pending})
                self._pending = self.reconcile(res.get("desired", []))
                backoff = HEARTBEAT_INTERVAL
                auth_failures = 0
            except requests.HTTPError as e:
                status = getattr(e.response, "status_code", None)
                if status in (401, 403):
                    # The machine key is invalid or has been revoked. Retrying
                    # at full rate achieves nothing and, across a fleet of
                    # deverified hosts, amounts to a self-inflicted DDoS on the
                    # control plane. Back off hard, then give up.
                    auth_failures += 1
                    if auth_failures >= MAX_AUTH_FAILURES:
                        log(
                            f"machine key rejected {auth_failures} times; "
                            "this machine is no longer registered. Re-run the "
                            "installer to re-register. Exiting."
                        )
                        return
                    backoff = min(backoff * 2, MAX_BACKOFF)
                    log(f"auth rejected ({status}); retrying in {backoff:.0f}s")
                else:
                    backoff = min(max(backoff * 2, HEARTBEAT_INTERVAL), MAX_BACKOFF)
                    log(f"control plane error {status}; retrying in {backoff:.0f}s")
            except requests.RequestException as e:
                # Transient network trouble: back off, but never give up. A host
                # that loses its uplink for an hour should rejoin on its own.
                backoff = min(max(backoff * 2, HEARTBEAT_INTERVAL), MAX_BACKOFF)
                log(f"control plane unreachable ({e.__class__.__name__}); "
                    f"retrying in {backoff:.0f}s")
            except Exception as e:
                log(f"loop error: {e}")
                backoff = HEARTBEAT_INTERVAL
            time.sleep(backoff)

    _pending: list = []


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def main():
    p = argparse.ArgumentParser(description="vast-re host agent")
    p.add_argument("--server", default=os.environ.get("VASTRE_SERVER", "http://localhost:8000"))
    p.add_argument("--api-key", default=os.environ.get("VASTRE_API_KEY"))
    p.add_argument(
        "--simulate",
        default=os.environ.get("SIMULATE_GPU"),
        choices=[*SIMULATED_PROFILES, None],
        help="GPU profile to report when no real NVIDIA GPU is present",
    )
    p.add_argument("--no-docker", action="store_true")
    p.add_argument("--once", action="store_true", help="register, report, one tick, exit")
    args = p.parse_args()

    if not args.api_key:
        sys.exit("a host API key is required (--api-key or VASTRE_API_KEY)")

    agent = Agent(
        args.server, args.api_key, simulate=args.simulate, use_docker=not args.no_docker
    )
    if args.once:
        agent.register()
        agent.report_hardware()
        res = agent._post("/api/v0/daemon/heartbeat/", {"instances": []})
        reports = agent.reconcile(res.get("desired", []))
        agent._post("/api/v0/daemon/heartbeat/", {"instances": reports})
        log("single tick complete")
        return
    agent.run()


if __name__ == "__main__":
    main()
