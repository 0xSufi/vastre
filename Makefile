PY ?= .venv/bin/python
PIP ?= .venv/bin/pip
API ?= http://localhost:8000
# The compose database as seen from the host. Inside compose it is db:5432;
# out here it is whatever port 5432 was published on.
DB_URL ?= postgresql+psycopg://vast:vast@localhost:$(or $(DB_PORT),55432)/vast

# Compose ships either as the `docker compose` plugin (v2) or the standalone
# `docker-compose` binary (v1). Pick whichever this machine actually has.
COMPOSE := $(shell docker compose version >/dev/null 2>&1 && echo "docker compose" || echo "docker-compose")

.PHONY: help venv dev-api dev-agent dev-web test demo gpu-check ssh-check preempt-check up down logs clean fleet fleet-install fleet-status host-install shots build admin-grant admin-list

help:
	@echo "make venv      - create .venv and install python deps"
	@echo "make test      - run unit tests"
	@echo "make up        - bring up db + api + web in docker compose"
	@echo "make demo      - run the full 8-step rental loop end to end"
	@echo "make gpu-check - rent a GPU offer and prove the container sees that GPU"
	@echo "make ssh-check - rent an ssh template and actually log into the container"
	@echo "make preempt-check - outbid a running instance and prove ledgers balance"
	@echo "make dev-api   - run the control plane locally"
	@echo "make dev-agent - run a host agent locally (needs VASTRE_API_KEY)"
	@echo "make dev-web   - run the console dev server"
	@echo "make fleet     - register every host in FLEET_HOSTS over ssh"
	@echo "make host-install HOST=user@box - onboard one new machine end to end"
	@echo "make fleet-install - install the agent as a systemd unit on every host"
	@echo "make fleet-status  - is the agent running everywhere?"
	@echo "make admin-grant EMAIL=you@example.com - bless the first operator"
	@echo "make admin-list    - who currently has admin"
	@echo "make down      - stop compose and remove rental containers"

venv:
	python3 -m venv .venv
	$(PIP) -q install --upgrade pip
	$(PIP) -q install -r api/requirements.txt -r agent/requirements.txt pytest httpx
	@echo "venv ready"

test:
	$(PY) -m pytest tests/ -q

# Bring up the data plane and control plane. The agent is started by `make demo`
# so it can be handed a freshly-minted host key.
# Images are built with --network=host: this machine's default build network
# has no DNS, which is common on hosts with a customised docker bridge.
build:
	docker build --network=host -t vastre/api:dev ./api
	docker build --network=host -t vastre/web:dev ./web
	docker build --network=host -t vastre/agent:dev ./agent

up: build
	$(COMPOSE) up -d db api web
	@echo "waiting for the control plane..."
	@for i in $$(seq 1 40); do \
		curl -sf $(API)/healthz >/dev/null && break || sleep 1; \
	done
	@curl -sf $(API)/healthz && echo "" && echo "console: http://localhost:$${WEB_PORT:-5173}"

demo:
	@PYTHON=$(PY) $(PY) scripts/demo.py

# Rents a verified GPU offer and asserts the container sees the GPU that was
# sold. Requires a host with the NVIDIA Container Toolkit actually working.
ssh-check:
	$(PY) scripts/verify_ssh.py $(if $(MACHINE),--machine-id $(MACHINE),)

preempt-check:
	$(PY) scripts/preempt_demo.py $(if $(MACHINE),--machine-id $(MACHINE),)

gpu-check:
	$(PY) scripts/verify_gpu.py $(if $(MACHINE),--machine-id $(MACHINE),)

dev-api:
	cd api && DATABASE_URL=postgresql+psycopg://vast:vast@localhost:55432/vast \
		METER_INTERVAL=1.0 ALLOW_NO_GPU_PASSTHROUGH=1 \
		../$(PY) -m uvicorn app.main:app --host 0.0.0.0 --port 8000

dev-agent:
	VASTRE_SERVER=$(API) AGENT_STATE_DIR=$(PWD)/.demo/agent-local \
		PORT_RANGE_START=41000 PORT_RANGE_END=41100 $(PY) agent/agent.py

dev-web:
	cd web && npm install --silent && API_URL=$(API) npm run dev

# Register a fleet of remote hosts. Each must have python3 + requests and be
# able to reach CONTROL_URL.
# Every host that runs an agent. A machine left out of this list still works,
# but silently stops receiving agent updates — workstation3 sat two commits
# behind for a day that way, blocking on an image pull the newer agent handles
# on a background thread. Onboarding a box means adding it here.
FLEET_HOSTS ?= spark server workstation3
CONTROL_URL ?= http://$(shell hostname -I | awk '{print $$1}'):8000
HOST_KEY = $(shell cat .demo/host.key 2>/dev/null)

# Install the agent as a systemd unit so machines survive logout and reboot.
# Agents started over ssh die with the session, which is how a machine silently
# leaves the marketplace.
# Full host onboarding for one machine: docker, GPU passthrough, agent.
# HOST=user@box make host-install
host-install:
	@test -n "$(HOST)" || { echo "usage: HOST=user@box make host-install"; exit 1; }
	@test -n "$(HOST_KEY)" || { echo "no host key in .demo/host.key"; exit 1; }
	ssh -o BatchMode=yes $(HOST) 'mkdir -p /tmp/vastre-src/agent /tmp/vastre-src/scripts'
	scp -q agent/agent.py agent/bootstrap.py $(HOST):/tmp/vastre-src/agent/
	scp -q scripts/install_agent.sh scripts/install_host.sh $(HOST):/tmp/vastre-src/scripts/
	@echo ""
	@echo "Staged. Run this on $(HOST) (it needs sudo):"
	@echo "  ssh -t $(HOST) 'sudo /tmp/vastre-src/scripts/install_host.sh \\"
	@echo "      --server $(CONTROL_URL) --api-key $(HOST_KEY) --src /tmp/vastre-src'"

fleet-install:
	FLEET_HOSTS="$(FLEET_HOSTS)" API=$(API) ./scripts/fleet.sh install

fleet-status:
	FLEET_HOSTS="$(FLEET_HOSTS)" API=$(API) ./scripts/fleet.sh status

fleet:
	@test -f .demo/host.key || { echo "run 'make demo' first to mint a host key"; exit 1; }
	@for h in $(FLEET_HOSTS); do \
		echo "--- $$h ---"; \
		scp -q agent/agent.py binyu@$$h:/tmp/vastre-agent.py || continue; \
		ssh -o BatchMode=yes binyu@$$h "VASTRE_SERVER=$(CONTROL_URL) \
			VASTRE_API_KEY=$$(cat .demo/host.key) AGENT_STATE_DIR=/tmp/vastre-state \
			python3 /tmp/vastre-agent.py --once" || true; \
	done

shots:
	$(PY) scripts/shoot.py http://localhost:5174 .demo/renter.key .demo/shots

# Admin is granted from the machine, never over HTTP: the first admin cannot be
# created by the admin API without already existing, and an endpoint that broke
# that circle would be a way in for whoever reached it first.
# WRITE=1 allows mutations; the default grant can only look.
admin-grant:
	@test -n "$(EMAIL)" || { echo "usage: make admin-grant EMAIL=you@example.com [WRITE=1]"; exit 2; }
	DATABASE_URL=$(DB_URL) $(PY) scripts/admin_grant.py $(EMAIL) $(if $(WRITE),--write,)

admin-list:
	DATABASE_URL=$(DB_URL) $(PY) scripts/admin_grant.py --list

down:
	-$(COMPOSE) down -v
	-docker rm -f $$(docker ps -aq --filter label=vastre.instance) 2>/dev/null

clean: down
	rm -rf .venv .demo web/node_modules web/dist
