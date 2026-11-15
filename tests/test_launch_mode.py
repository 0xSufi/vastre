"""Launch mode for bare-image rentals, cpu_arch filtering, and the solver template."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.routes.client import resolve_launch_mode  # noqa: E402
from app.templates_seed import BUILTIN  # noqa: E402


def test_template_mode_always_wins():
    assert resolve_launch_mode("entrypoint", ssh=True, jupyter=True) == "entrypoint"
    assert resolve_launch_mode("jupyter", ssh=False, jupyter=False) == "jupyter"


def test_bare_image_with_ssh_gets_sshd():
    """Mapping port 22 to nothing listening is the bug this closes."""
    assert resolve_launch_mode(None, ssh=True, jupyter=False) == "ssh"


def test_bare_image_with_jupyter_gets_jupyter():
    assert resolve_launch_mode(None, ssh=True, jupyter=True) == "jupyter"


def test_bare_image_without_flags_runs_untouched():
    assert resolve_launch_mode(None, ssh=False, jupyter=False) == "entrypoint"


def test_fieldforge_solver_template_is_seeded_with_its_constraints():
    t = next(t for t in BUILTIN if t["name"] == "FieldForge solver")
    assert t["launch_mode"] == "ssh"
    assert "22/tcp" in t["ports"] and "9425/tcp" in t["ports"]
    assert t["env"]["FF_MOM_GPU"] == "1"
    assert t["extra_filters"] == {"cuda_max_good": {"gte": 13.0}}
    assert t["recommended_disk_gb"] == 20.0
    assert t["image"].startswith("nvidia/cuda:13.")
    # The bootstrap rsyncs sources in; the image must be able to receive them,
    # and the container must not exit once the install finishes.
    assert "rsync" in t["onstart"] and "python3-venv" in t["onstart"]
    assert "while true" in t["onstart"]


def test_idle_since_tracks_the_unbroken_quiet_run():
    import datetime as dt

    from app.models import Instance
    from app.routes.daemon import record_gpu_sample

    t0 = dt.datetime(2026, 8, 24, 17, 0, tzinfo=dt.timezone.utc)
    tick = lambda n: t0 + dt.timedelta(seconds=3 * n)  # noqa: E731
    inst = Instance(image="x")
    record_gpu_sample(inst, None, None, tick(0))     # unsampled: unknown, not idle
    assert inst.idle_since is None and inst.util_at is None
    record_gpu_sample(inst, 0.0, 0, tick(1))         # quiet: run starts now
    assert inst.idle_since == tick(1)
    record_gpu_sample(inst, 2.0, 0, tick(2))         # still quiet: start is kept
    assert inst.idle_since == tick(1)
    record_gpu_sample(inst, 45.0, 5140, tick(3))     # a pip wheel touched CUDA
    assert inst.idle_since is None and inst.gpu_util_pct == 45.0
    record_gpu_sample(inst, 5.0, 0, tick(4))         # at the threshold counts as idle
    assert inst.idle_since == tick(4)
