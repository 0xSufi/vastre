"""The agent must not restart a container whose workload finished.

Before this, `reconcile` started any non-running container on every heartbeat,
so a batch job that exited 0 was relaunched forever and billed the whole time.
The rule now: restart only if the container never ran, the host rebooted
under it, or the control plane asked for it to run *after* it stopped.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

os.environ.setdefault("AGENT_STATE_DIR", tempfile.mkdtemp(prefix="vastre-agent-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

import agent as agentmod  # noqa: E402

BOOT = 1_700_000_000.0


def _iso(ts: float) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


class FakeDocker(agentmod.Docker):
    """Drives the real Docker wrapper's parsing against canned CLI output."""

    def __init__(self, containers, images=("ubuntu:24.04",), pull_ok=True):
        super().__init__(enabled=True, gpu_passthrough=True)
        self.containers = containers  # name -> {id, state, code, finished}
        self.images = set(images)
        self.pull_ok = pull_ok
        self.pull_gate = threading.Event()  # a real pull takes minutes; hold it
        self.pull_gate.set()
        self.calls = []

    def _run(self, args, **kw):
        self.calls.append(list(args))
        verb = args[0]
        out, rc = "", 0
        if verb == "ps":
            out = "\n".join(
                json.dumps({"Names": n, "ID": c["id"], "State": c["state"]})
                for n, c in self.containers.items()
            )
        elif verb == "inspect":
            name = args[-1]
            c = self.containers.get(name)
            if c is None:
                rc = 1
            elif "{{.State.ExitCode}}" in args[2]:
                out = f"{c['code']} {_iso(c['finished'])}"
            else:
                out = c["id"]
        elif verb == "run":
            out = "newcontainerid"
        elif verb == "image":
            rc = 0 if args[-1] in self.images else 1
        elif verb == "pull":
            self.pull_gate.wait(5)
            if self.pull_ok:
                self.images.add(args[-1])
            else:
                rc, out = 1, "manifest unknown"
        return subprocess.CompletedProcess(args, rc, out, "")


@pytest.fixture()
def agent():
    a = agentmod.Agent("http://cp", "vk_test", use_docker=False)
    a.boot_time = BOOT
    return a


def spec(iid=7, start_after=BOOT + 10, **kw):
    base = {
        "id": iid,
        "intended_status": "running",
        "image": "ubuntu:24.04",
        "gpu_idxs": [0],
        "disk_gb": 5,
        "env": {},
        "ports": [],
        "onstart": "true",
        "ssh_keys": [],
        "start_after": start_after,
        "launch_mode": "entrypoint",
    }
    base.update(kw)
    return base


def test_finished_job_is_reported_exited_not_restarted(agent):
    # Started at boot+10, exited 0 at boot+100: it finished on its own.
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "exited", "code": 0, "finished": BOOT + 100}}
    )
    reports = agent.reconcile([spec()])
    assert reports == [
        {
            "id": 7,
            "actual_status": "exited",
            "container_id": "abc",
            "port_map": {},
            "ssh_port": None,
            "status_msg": "exited with code 0",
        }
    ]
    assert not any(c[0] == "start" for c in agent.docker.calls)


def test_exit_code_is_surfaced(agent):
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "exited", "code": 137, "finished": BOOT + 100}}
    )
    (report,) = agent.reconcile([spec()])
    assert report["actual_status"] == "exited"
    assert report["status_msg"] == "exited with code 137"


def test_container_killed_by_host_reboot_is_restarted(agent):
    # Stopped before this boot: the host went down, not the workload.
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "exited", "code": 255, "finished": BOOT - 3600}}
    )
    (report,) = agent.reconcile([spec()])
    assert any(c[0] == "start" for c in agent.docker.calls)
    assert report["actual_status"] == "running"


def test_renter_pressing_start_after_exit_restarts(agent):
    # Exited at boot+100; the control plane's latest run request is boot+200.
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "exited", "code": 0, "finished": BOOT + 100}}
    )
    (report,) = agent.reconcile([spec(start_after=BOOT + 200)])
    assert any(c[0] == "start" for c in agent.docker.calls)
    assert report["actual_status"] == "running"


def test_never_started_container_is_started(agent):
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "created", "code": 0, "finished": 0}}
    )
    (report,) = agent.reconcile([spec()])
    assert any(c[0] == "start" for c in agent.docker.calls)
    assert report["actual_status"] == "running"


def test_exited_report_carries_logs_when_asked(agent):
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "exited", "code": 0, "finished": BOOT + 100}}
    )
    (report,) = agent.reconcile([spec(want_logs=True)])
    assert "logs" in report


def test_ram_limit_becomes_docker_memory_flag(agent):
    agent.docker = FakeDocker({})
    agent.reconcile([spec(ram_gb=56)])
    run = next(c for c in agent.docker.calls if c[0] == "run")
    assert "--memory" in run
    assert run[run.index("--memory") + 1] == f"{56 * 1024}m"


def test_no_ram_limit_means_no_memory_flag(agent):
    agent.docker = FakeDocker({})
    agent.reconcile([spec()])
    run = next(c for c in agent.docker.calls if c[0] == "run")
    assert "--memory" not in run


def test_cpu_arch_uses_docker_vocabulary(monkeypatch):
    monkeypatch.setattr(agentmod.platform, "machine", lambda: "x86_64")
    assert agentmod._cpu_arch() == "amd64"
    monkeypatch.setattr(agentmod.platform, "machine", lambda: "aarch64")
    assert agentmod._cpu_arch() == "arm64"


def test_running_report_carries_gpu_sample_for_its_pinned_gpus(agent, monkeypatch):
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "running", "code": 0, "finished": 0}}
    )
    monkeypatch.setattr(agent, "sample_gpus", lambda: {0: (45.0, 5140), 1: (0.0, 1)})
    (report,) = agent.reconcile([spec(gpu_idxs=[0])])
    assert report["gpu_util_pct"] == 45.0
    assert report["gpu_mem_mb"] == 5140
    # two GPUs: mean utilisation, summed memory
    (report,) = agent.reconcile([spec(gpu_idxs=[0, 1])])
    assert report["gpu_util_pct"] == 22.5
    assert report["gpu_mem_mb"] == 5141


def test_unsampled_gpu_is_reported_as_none_not_zero(agent, monkeypatch):
    agent.docker = FakeDocker(
        {"vastre-7": {"id": "abc", "state": "running", "code": 0, "finished": 0}}
    )
    monkeypatch.setattr(agent, "sample_gpus", lambda: {})
    (report,) = agent.reconcile([spec(gpu_idxs=[0])])
    assert report["gpu_util_pct"] is None and report["gpu_mem_mb"] is None


def test_gpu_samples_parse_nvidia_smi_csv(monkeypatch):
    monkeypatch.setattr(agentmod.shutil, "which", lambda _: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(
        agentmod.subprocess, "check_output",
        lambda *a, **k: "0, 45, 5140\n1, [N/A], [N/A]\n",
    )
    assert agentmod.gpu_samples() == {0: (45.0, 5140), 1: (0.0, 0)}


def test_cold_image_pull_reports_loading_and_keeps_the_heartbeat_alive(agent):
    """A multi-GB pull used to run inside `docker run` on the heartbeat path,
    so the host read as offline for minutes and fell off the market."""
    agent.docker = FakeDocker({}, images=())
    agent.docker.pull_gate.clear()  # pull in flight
    (report,) = agent.reconcile([spec()])
    assert report["actual_status"] == "loading"
    assert report["status_msg"].startswith("pulling image ubuntu:24.04")
    assert not any(c[0] == "run" for c in agent.docker.calls)
    agent.docker.pull_gate.set()
    agent.pulls["ubuntu:24.04"]["thread"].join(5)
    (report,) = agent.reconcile([spec()])
    assert report["actual_status"] == "running"
    assert any(c[0] == "run" for c in agent.docker.calls)
    assert "ubuntu:24.04" not in agent.pulls


def test_failed_pull_is_reported_and_not_hammered(agent):
    agent.docker = FakeDocker({}, images=(), pull_ok=False)
    agent.reconcile([spec()])
    agent.pulls["ubuntu:24.04"]["thread"].join(5)
    (report,) = agent.reconcile([spec()])
    assert report["actual_status"] == "loading"
    assert "image pull failed: manifest unknown" in report["status_msg"]
    pulls_before = sum(1 for c in agent.docker.calls if c[0] == "pull")
    agent.reconcile([spec()])
    assert sum(1 for c in agent.docker.calls if c[0] == "pull") == pulls_before  # cooldown
