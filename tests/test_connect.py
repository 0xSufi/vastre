"""SSH key handling, the container bootstrap, and connection reporting."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
sys.path.insert(0, str(ROOT / "agent"))

from app.models import SSHKey  # noqa: E402
from app.routes.client import _valid_public_key  # noqa: E402
from bootstrap import render_init  # noqa: E402

ED25519 = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIP4VqZ8mQmT0nGqxJ0nJ7pS5xQ8Kx1YwZ2Lm3Nn4Op5Q you@laptop"
)


# ------------------------------------------------------------- key parsing --
def test_accepts_an_openssh_public_key():
    assert _valid_public_key(ED25519)


def test_accepts_rsa_and_ecdsa():
    assert _valid_public_key("ssh-rsa " + "A" * 40 + " me@host")
    assert _valid_public_key("ecdsa-sha2-nistp256 " + "B" * 40)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "hello",
        "ssh-ed25519",  # no blob
        "ssh-ed25519 short",  # blob too short
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "just some text that is quite long but not a key at all",
    ],
)
def test_rejects_non_keys(bad):
    assert not _valid_public_key(bad)


def test_fingerprint_is_stable_and_openssh_shaped():
    k = SSHKey(public_key=ED25519)
    fp = k.fingerprint
    assert fp.startswith("SHA256:")
    assert fp == SSHKey(public_key=ED25519).fingerprint


def test_fingerprint_is_empty_for_junk():
    assert SSHKey(public_key="nonsense").fingerprint == ""


# ---------------------------------------------------------------- bootstrap --
def test_ssh_mode_provisions_sshd():
    script = render_init("ssh", None, wants_portal=False)
    assert "install_sshd" in script
    assert "start_sshd" in script
    assert "authorized_keys" in script


def test_ssh_mode_serves_sftp_so_scp_works():
    """OpenSSH 9 scp uses SFTP: no subsystem means scp fails while ssh works."""
    script = render_init("ssh", None, wants_portal=False)
    assert 'echo "Subsystem sftp internal-sftp"' in script


def test_ssh_mode_disables_password_auth():
    """Key auth only. An image shipping a root password must not open a door."""
    script = render_init("ssh", None, wants_portal=False)
    assert "PasswordAuthentication no" in script
    assert "PermitRootLogin prohibit-password" in script


def test_jupyter_mode_starts_both_sshd_and_jupyter():
    script = render_init("jupyter", None, wants_portal=True)
    assert "start_sshd" in script
    assert "start_jupyter" in script
    assert "start_portal" in script


def test_entrypoint_mode_does_not_inject_sshd():
    """Entrypoint mode must run the image exactly as published."""
    script = render_init("entrypoint", "python -m http.server", wants_portal=False)
    assert "start_sshd" not in script.split("install_sshd()")[-1].split("\n\n")[-1]
    assert "python -m http.server" in script


def test_onstart_runs_in_the_foreground():
    """The renter's command defines container lifetime, so it must not background."""
    script = render_init("ssh", "train.py --epochs 3", wants_portal=False)
    lines = [l.strip() for l in script.strip().splitlines() if l.strip()]
    assert lines[-1] == "train.py --epochs 3"


def test_container_idles_when_there_is_no_onstart():
    """Without this the container exits immediately and the rental is useless."""
    script = render_init("ssh", None, wants_portal=False)
    assert "sleep 3600" in script


def test_bootstrap_never_aborts_on_failure():
    """A failed sshd install must not kill a rental the renter is paying for."""
    script = render_init("jupyter", "run.sh", wants_portal=True)
    assert "set -e" not in script
    assert "sshd install FAILED" in script
    assert "start_jupyter || true" in script


def test_install_covers_the_package_managers_our_templates_use():
    script = render_init("ssh", None, wants_portal=False)
    for pm in ("apt-get", "apk", "dnf", "yum"):
        assert pm in script


# ------------------------------------------------------- advertising truth --
def test_entrypoint_templates_must_not_claim_ssh():
    """The console must never show a command the backend cannot honour.

    Entrypoint mode runs the image untouched, so no sshd exists. An earlier
    version defaulted `ssh=True` on the create call, which opened port 22 and
    made the Connect panel print an ssh command pointing at nothing listening.
    """
    from app.models import Template

    t = Template(name="x", image="python:3.11-alpine", launch_mode="entrypoint")
    assert t.use_ssh is False
    assert t.use_jupyter is False


def test_ssh_and_jupyter_modes_do_claim_ssh():
    from app.models import Template

    assert Template(name="a", image="i", launch_mode="ssh").use_ssh is True
    jup = Template(name="b", image="i", launch_mode="jupyter")
    assert jup.use_ssh is True and jup.use_jupyter is True
