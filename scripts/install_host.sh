#!/usr/bin/env bash
# One-command host onboarding: Docker, GPU passthrough, and the agent.
#
# Run this on the machine you want to rent out. It is the whole path from a
# fresh box with an NVIDIA driver to a verified, earning machine:
#
#   1. Docker, from the distro's own repo (no third-party sources needed)
#   2. NVIDIA Container Toolkit, and the docker runtime wired to it
#   3. a proof that `docker run --gpus` actually works, because a healthy
#      driver does not imply a working container runtime
#   4. the vastre agent as a systemd unit
#
# Idempotent: safe to re-run after a partial failure.
#
#   sudo ./install_host.sh --server http://control:8000 --api-key vk_...
set -euo pipefail

SERVER="" API_KEY="" GEO="" PORTS="" SRC=""
SKIP_GPU=0

while [ $# -gt 0 ]; do
  case "$1" in
    --server)  SERVER="$2"; shift 2 ;;
    --api-key) API_KEY="$2"; shift 2 ;;
    --geo)     GEO="$2"; shift 2 ;;
    --ports)   PORTS="$2"; shift 2 ;;
    --src)     SRC="$2"; shift 2 ;;
    --skip-gpu-check) SKIP_GPU=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[ -n "$SERVER" ]  || { echo "--server is required" >&2; exit 2; }
[ -n "$API_KEY" ] || { echo "--api-key is required" >&2; exit 2; }
[ "$(id -u)" = "0" ] || { echo "run as root (sudo)" >&2; exit 2; }

SRC="${SRC:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
REAL_USER="${SUDO_USER:-root}"
say() { printf '\n\033[1m== %s\033[0m\n' "$1"; }

# A freshly-installed box is usually mid unattended-upgrade, so dpkg is locked
# for the first few minutes of its life — exactly when someone is onboarding it.
# Waiting is right; dying and asking a human to retry is not.
apt_wait() {
  local waited=0
  while fuser /var/lib/dpkg/lock-frontend /var/lib/apt/lists/lock \
        /var/lib/dpkg/lock >/dev/null 2>&1; do
    if [ "$waited" = "0" ]; then
      echo "waiting for another package manager to finish (unattended-upgrades?)"
    fi
    sleep 5
    waited=$((waited + 5))
    if [ "$waited" -ge 600 ]; then
      echo "dpkg still locked after 10 minutes; giving up" >&2
      return 1
    fi
  done
  [ "$waited" -gt 0 ] && echo "lock released after ${waited}s"
  return 0
}

apt_get() { apt_wait || return 1; DEBIAN_FRONTEND=noninteractive apt-get "$@"; }

# ------------------------------------------------------------------ driver --
say "Checking the NVIDIA driver"
if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "nvidia-smi not found. Install the NVIDIA driver first — this script" >&2
  echo "sets up containers around an existing driver, it does not install one." >&2
  exit 1
fi
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader

# ------------------------------------------------------------------ docker --
say "Installing Docker"
if command -v docker >/dev/null 2>&1; then
  echo "already present: $(docker --version)"
else
  # The distro package is preferred: no extra apt source, and it tracks the
  # release the rest of the system was tested against.
  apt_get update -qq
  apt_get install -y -qq docker.io
  echo "installed: $(docker --version)"
fi
systemctl enable --now docker >/dev/null 2>&1 || true

# --------------------------------------------------------- container toolkit --
say "Installing the NVIDIA Container Toolkit"
if command -v nvidia-ctk >/dev/null 2>&1; then
  echo "already present: $(nvidia-ctk --version 2>&1 | head -1)"
else
  install -d -m 0755 /usr/share/keyrings
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --batch --yes --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  # The repo path resolves $(ARCH) itself, so amd64 and arm64 both work.
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt_get update -qq
  apt_get install -y -qq nvidia-container-toolkit
  echo "installed: $(nvidia-ctk --version 2>&1 | head -1)"
fi

nvidia-ctk runtime configure --runtime=docker >/dev/null
systemctl restart docker
sleep 3

# ---------------------------------------------------------------- the proof --
if [ "$SKIP_GPU" = "0" ]; then
  say "Proving a container can actually get the GPU"
  if docker run --rm --gpus all ubuntu:24.04 nvidia-smi -L 2>/dev/null; then
    echo "GPU passthrough works."
  else
    echo "docker run --gpus FAILED. The machine will register but cannot be" >&2
    echo "verified, because it cannot deliver the GPU it would be selling." >&2
    exit 1
  fi
fi

# Let the agent's user drive docker without sudo.
if [ "$REAL_USER" != "root" ]; then
  usermod -aG docker "$REAL_USER" || true
fi

# ------------------------------------------------------------------- agent --
say "Installing the vastre agent"
ARGS=(--server "$SERVER" --api-key "$API_KEY" --src "$SRC")
[ -n "$GEO" ] && ARGS+=(--geo "$GEO")
[ -n "$PORTS" ] && ARGS+=(--ports "$PORTS")
"$SRC/scripts/install_agent.sh" "${ARGS[@]}"

say "Done"
echo "The machine should appear in your Fleet within a few seconds."
echo "Follow it with:  journalctl -u vastre-agent -f"
