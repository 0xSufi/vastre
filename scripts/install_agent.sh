#!/usr/bin/env bash
# Install the vastre host agent as a systemd service.
#
# Run on the host itself. Agents started from an ssh session die with that
# session, which is how a machine silently drops out of the marketplace; a unit
# with Restart=always survives logout, crashes and reboots.
#
#   sudo ./install_agent.sh --server http://control:8000 --api-key vk_... [--geo "Texas, US"]
set -euo pipefail

SERVER=""
API_KEY=""
GEO="${GEOLOCATION:-}"
PORT_START="${PORT_RANGE_START:-41000}"
PORT_END="${PORT_RANGE_END:-41100}"
HEARTBEAT="${HEARTBEAT_INTERVAL:-3}"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

while [ $# -gt 0 ]; do
  case "$1" in
    --server)   SERVER="$2"; shift 2 ;;
    --api-key)  API_KEY="$2"; shift 2 ;;
    --geo)      GEO="$2"; shift 2 ;;
    --ports)    PORT_START="${2%%-*}"; PORT_END="${2##*-}"; shift 2 ;;
    --src)      SRC_DIR="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[ -n "$SERVER" ]  || { echo "--server is required" >&2; exit 2; }
[ -n "$API_KEY" ] || { echo "--api-key is required" >&2; exit 2; }
[ "$(id -u)" = "0" ] || { echo "run as root (sudo)" >&2; exit 2; }

INSTALL_DIR=/opt/vastre
STATE_DIR=/var/lib/vastre

install -d -m 0755 "$INSTALL_DIR" "$STATE_DIR"
install -m 0755 "$SRC_DIR/agent/agent.py" "$INSTALL_DIR/agent.py"
install -m 0644 "$SRC_DIR/agent/bootstrap.py" "$INSTALL_DIR/bootstrap.py"

# The API key lives in a root-only env file rather than the unit, so it does not
# show up in `systemctl cat` or process listings.
cat > "$INSTALL_DIR/agent.env" <<EOF
VASTRE_SERVER=$SERVER
VASTRE_API_KEY=$API_KEY
AGENT_STATE_DIR=$STATE_DIR
HEARTBEAT_INTERVAL=$HEARTBEAT
PORT_RANGE_START=$PORT_START
PORT_RANGE_END=$PORT_END
GEOLOCATION=$GEO
EOF
chmod 600 "$INSTALL_DIR/agent.env"

cat > /etc/systemd/system/vastre-agent.service <<EOF
[Unit]
Description=vastre GPU marketplace host agent
Documentation=https://github.com/local/vastre
After=network-online.target docker.service
Wants=network-online.target
Requires=docker.service

[Service]
Type=simple
EnvironmentFile=$INSTALL_DIR/agent.env
WorkingDirectory=$INSTALL_DIR
ExecStart=/usr/bin/env python3 $INSTALL_DIR/agent.py
# A host that loses its uplink should rejoin on its own rather than needing a
# human, so always restart. The agent backs off internally.
Restart=always
RestartSec=5
# The agent drives dockerd and writes bootstrap files for tenants; it is a
# privileged process on a machine the operator owns, not a sandbox.
User=root
StandardOutput=journal
StandardError=journal
SyslogIdentifier=vastre-agent

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now vastre-agent.service >/dev/null 2>&1 || systemctl enable vastre-agent.service
systemctl restart vastre-agent.service
sleep 3

if systemctl is-active --quiet vastre-agent.service; then
  echo "vastre-agent installed and running on $(hostname)"
  systemctl show vastre-agent.service -p ActiveState -p SubState --value | tr '\n' ' '
  echo
else
  echo "vastre-agent FAILED to start on $(hostname)" >&2
  journalctl -u vastre-agent.service -n 20 --no-pager >&2 || true
  exit 1
fi
