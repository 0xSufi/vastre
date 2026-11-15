#!/usr/bin/env bash
# Install or check the host agent across the fleet.
#
#   scripts/fleet.sh install   # systemd unit on localhost + FLEET_HOSTS
#   scripts/fleet.sh status    # is it running, and can the control plane see it
set -uo pipefail

ACTION="${1:-status}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOSTS="${FLEET_HOSTS:-spark server workstation3}"
SSH_USER="${FLEET_USER:-binyu}"
API="${API:-http://localhost:8000}"
# `hostname -I` lists docker bridges first on a machine running containers, and
# those addresses are unreachable from other hosts. Ask the kernel which source
# address it would actually use to reach the LAN.
LAN_IP="$(ip route get 1.1.1.1 2>/dev/null | awk '/src/ {for(i=1;i<=NF;i++) if($i=="src") print $(i+1); exit}')"
[ -n "$LAN_IP" ] || LAN_IP="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -vE '^(172\.1[6-9]|172\.2[0-9]|172\.3[01]|127\.)' | head -1)"
CONTROL_URL="${CONTROL_URL:-http://${LAN_IP}:8000}"
KEY_FILE="$ROOT/.demo/host.key"

[ -f "$KEY_FILE" ] || { echo "no host key at $KEY_FILE" >&2; exit 1; }
HOST_KEY="$(tr -d '\r\n ' < "$KEY_FILE")"

install_local() {
  echo "--- localhost ---"
  sudo "$ROOT/scripts/install_agent.sh" \
    --server "http://localhost:8000" --api-key "$HOST_KEY" \
    --geo "$(hostname)" --ports 41000-41100 --src "$ROOT"
}

install_remote() {
  local h="$1" idx="$2"
  echo "--- $h ---"
  ssh -o BatchMode=yes "$SSH_USER@$h" \
    'mkdir -p /tmp/vastre-src/agent /tmp/vastre-src/scripts' || return 1
  scp -q "$ROOT/agent/agent.py" "$ROOT/agent/bootstrap.py" \
    "$SSH_USER@$h:/tmp/vastre-src/agent/" || return 1
  scp -q "$ROOT/scripts/install_agent.sh" \
    "$SSH_USER@$h:/tmp/vastre-src/scripts/" || return 1
  # Each host gets its own port block so two agents never advertise the same
  # external port for different containers.
  ssh -o BatchMode=yes "$SSH_USER@$h" \
    "chmod +x /tmp/vastre-src/scripts/install_agent.sh && \
     sudo /tmp/vastre-src/scripts/install_agent.sh \
       --server '$CONTROL_URL' --api-key '$HOST_KEY' --geo '$h' \
       --ports 4${idx}000-4${idx}100 --src /tmp/vastre-src"
}

case "$ACTION" in
  install)
    install_local || echo "  localhost FAILED"
    i=2
    for h in $HOSTS; do
      install_remote "$h" "$i" || echo "  $h FAILED"
      i=$((i + 1))
    done
    ;;
  status)
    # "Running" is not the same as "current". A host left out of FLEET_HOSTS
    # keeps reporting active while running an agent from weeks ago —
    # workstation3 did exactly that, blocking on an image pull that the newer
    # agent handles on a background thread. So compare checksums too.
    WANT=$(md5sum "$ROOT/agent/agent.py" | cut -d' ' -f1)
    echo "expecting agent ${WANT:0:8}"
    printf -- "--- localhost --- "
    systemctl is-active vastre-agent 2>/dev/null || echo inactive
    for h in $HOSTS; do
      printf -- "--- %-14s " "$h"
      state=$(ssh -o BatchMode=yes -o ConnectTimeout=6 "$SSH_USER@$h" \
        'systemctl is-active vastre-agent 2>/dev/null || echo inactive;
         md5sum /opt/vastre/agent.py 2>/dev/null | cut -d" " -f1 || echo none' \
        2>/dev/null) || { echo "unreachable"; continue; }
      active=$(echo "$state" | head -1)
      got=$(echo "$state" | tail -1)
      if [ "$got" = "$WANT" ]; then
        echo "$active, agent current"
      else
        echo "$active, agent STALE (${got:0:8}) — run 'make fleet-install'"
      fi
    done
    echo "--- machines visible to the control plane ---"
    curl -s -m 8 "$API/api/v0/machines/" -H "Authorization: Bearer $HOST_KEY" \
      | python3 -c "
import sys, json
try:
    rows = json.load(sys.stdin)['machines']
except Exception:
    print('  (control plane unreachable)'); raise SystemExit
for m in rows:
    print(f\"  [{m['id']}] {m['gpu_name']:<14} online={str(m['online']):<5} \"
          f\"verified={str(m['verified']):<5} {m['hostname'] or ''}\")
" 2>/dev/null || echo "  (control plane unreachable)"
    ;;
  *)
    echo "usage: fleet.sh {install|status}" >&2; exit 2 ;;
esac
