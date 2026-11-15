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
