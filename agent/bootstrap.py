"""Container bootstrap generation.

The renter picks an arbitrary Docker image. For `ssh` and `jupyter` launch modes
we have to make that image reachable without rebuilding it, so the agent writes
a small bootstrap onto the host, bind-mounts it read-only at /vastre, and runs
it as the container command.

The bootstrap is deliberately defensive: a failed sshd install must not kill the
rental, because the renter is already being billed for the GPU. Anything that
cannot be set up is logged to /vastre-init.log inside the container and the
workload still starts.
"""

# Package-manager detection covers the images our templates actually use:
# debian/ubuntu (apt), alpine (apk), and the RHEL-ish CUDA variants (dnf/yum).
INSTALL_SSHD = r"""
install_sshd() {
  if command -v sshd >/dev/null 2>&1 || [ -x /usr/sbin/sshd ]; then return 0; fi
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq openssh-server >/dev/null 2>&1
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache openssh-server >/dev/null 2>&1
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q openssh-server >/dev/null 2>&1
  elif command -v yum >/dev/null 2>&1; then
    yum install -y -q openssh-server >/dev/null 2>&1
  fi
  command -v sshd >/dev/null 2>&1 || [ -x /usr/sbin/sshd ]
}
"""

START_SSHD = r"""
start_sshd() {
  mkdir -p /root/.ssh /run/sshd /etc/ssh
  if [ -f /vastre/authorized_keys ]; then
    cp /vastre/authorized_keys /root/.ssh/authorized_keys
    chmod 700 /root/.ssh; chmod 600 /root/.ssh/authorized_keys
  fi
  # Host keys are generated per container; a fresh rental is a fresh host.
  ssh-keygen -A >/dev/null 2>&1
  # Key auth only. Password login stays disabled even though root has no
  # password set, because an image might ship one.
  {
    echo "Port 22"
    echo "PermitRootLogin prohibit-password"
    echo "PasswordAuthentication no"
    echo "ChallengeResponseAuthentication no"
    echo "UsePAM no"
    echo "AcceptEnv *"
    # OpenSSH 9 scp speaks SFTP; without a subsystem every scp/sftp/rsync-
    # over-sftp into the rental fails with "subsystem request failed" while
    # plain ssh works, which is a maddening thing to debug from outside.
    # internal-sftp needs no extra binary.
    echo "Subsystem sftp internal-sftp"
  } > /etc/ssh/sshd_config
  SSHD=$(command -v sshd || echo /usr/sbin/sshd)
  "$SSHD" -e 2>>/vastre-init.log &
}
"""

START_JUPYTER = r"""
start_jupyter() {
  if ! command -v jupyter >/dev/null 2>&1; then
    if command -v pip >/dev/null 2>&1; then
      pip install --no-cache-dir --quiet jupyterlab >>/vastre-init.log 2>&1
    elif command -v pip3 >/dev/null 2>&1; then
      pip3 install --no-cache-dir --quiet jupyterlab >>/vastre-init.log 2>&1
    fi
  fi
  command -v jupyter >/dev/null 2>&1 || { echo "jupyter unavailable" >>/vastre-init.log; return 1; }
  cd "${JUPYTER_DIR:-/}" || cd /
  jupyter lab --ip=0.0.0.0 --port=8080 --allow-root --no-browser \
    --ServerApp.token="${JUPYTER_TOKEN:-}" \
    --ServerApp.password="" \
    --ServerApp.disable_check_xsrf=True \
    >>/vastre-init.log 2>&1 &
}
"""

# A tiny landing page listing what is reachable, mirroring Vast's port-1111
# Instance Portal. Pure stdlib so it runs anywhere python exists.
PORTAL_PY = r'''
import http.server, json, os, socketserver, html

PORT = 1111
def apps():
    raw = os.environ.get("PORTAL_CONFIG", "")
    out = []
    for entry in [e for e in raw.split("|") if e.strip()]:
        parts = entry.split(":")
        if len(parts) >= 5:
            out.append({"port": parts[1], "path": parts[3] or "/", "name": ":".join(parts[4:])})
    return out

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.startswith("/apps.json"):
            body = json.dumps(apps()).encode()
            self.send_response(200); self.send_header("Content-Type","application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body); return
        rows = "".join(
            f'<li><a href="http://{self.headers.get("Host","").split(":")[0]}:{a["port"]}{a["path"]}">'
            f'{html.escape(a["name"])}</a> <span>port {html.escape(a["port"])}</span></li>'
            for a in apps()
        ) or "<li>No applications declared for this instance.</li>"
        page = f"""<!doctype html><meta charset=utf-8><title>Instance Portal</title>
<style>body{{background:#0f1216;color:#e6ebf2;font:15px/1.6 system-ui,sans-serif;
max-width:640px;margin:60px auto;padding:0 20px}}h1{{font-size:20px}}
li{{list-style:none;padding:12px;border:1px solid #2a323d;border-radius:8px;margin:8px 0;
display:flex;justify-content:space-between}}a{{color:#6ea8fe;text-decoration:none}}
span{{color:#6b7787;font-family:ui-monospace,monospace;font-size:12px}}</style>
<h1>Instance Portal</h1><ul>{rows}</ul>"""
        body = page.encode()
        self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

socketserver.TCPServer.allow_reuse_address = True
socketserver.TCPServer(("0.0.0.0", PORT), H).serve_forever()
'''

START_PORTAL = r"""
start_portal() {
  PY=$(command -v python3 || command -v python) || return 1
  [ -f /vastre/portal.py ] || return 1
  "$PY" /vastre/portal.py >>/vastre-init.log 2>&1 &
}
"""


def render_init(launch_mode: str, onstart: str | None, wants_portal: bool) -> str:
    """Build the container's PID 1 script for a given launch mode."""
    parts = ["#!/bin/sh", "set -u", ": > /vastre-init.log", INSTALL_SSHD, START_SSHD]

    body = []
    if launch_mode in ("ssh", "jupyter"):
        body.append('echo "[vastre] provisioning sshd" >>/vastre-init.log')
        body.append("if install_sshd; then start_sshd; "
                    'else echo "[vastre] sshd install FAILED" >>/vastre-init.log; fi')

    if launch_mode == "jupyter":
        parts.append(START_JUPYTER)
        body.append('echo "[vastre] starting jupyter" >>/vastre-init.log')
        body.append("start_jupyter || true")

    if wants_portal:
        parts.append(START_PORTAL)
        body.append("start_portal || true")

    if onstart:
        # The renter's own command runs in the foreground and defines the
        # container's lifetime, exactly as it would without a bootstrap.
        body.append("")
        body.append('echo "[vastre] running onstart" >>/vastre-init.log')
        body.append(onstart)
    else:
        # Nothing to run, but the container must stay up for the rental to be
        # usable, so idle instead of exiting.
        body.append("")
        body.append('echo "[vastre] no onstart; idling" >>/vastre-init.log')
        body.append("while true; do sleep 3600; done")

    return "\n".join(parts + body) + "\n"
