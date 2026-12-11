# AI Council per-task WORKSPACE image (Model B).
#
# This image does not run the council-agent daemon; it is runtime-spawned by
# the agent — one container PER TASK — and run UNDER sysbox:
#
#   docker run --runtime=sysbox-runc --name task-<id> ai-council-workspace ...
#
# Sysbox makes it an UNPRIVILEGED system container (root-in-container mapped to
# an unprivileged host uid) that boots systemd + an inner dockerd. The agent
# then `docker exec`s the `claude` worker INSIDE it, so the worker's reflexive
# `docker compose up` uses the container's own inner docker (own localhost/ports,
# isolated from other tasks). Teardown = `docker rm -f` the container.
#
# The HOST docker must be pinned to <=26.1.x + containerd 1.7.x for sysbox
# (upstream issue nestybox/sysbox#1011 — Docker 29 / containerd 2.x emit an OCI
# "time" namespace sysbox rejects). The INNER docker shipped by the base image
# is unaffected (sysbox provides its kernel interface).
#
# NOT baked (mounted per-task by the agent): the task worktree, the claude OAuth
# credentials, mcp.json, and the convention hooks.
FROM nestybox/ubuntu-jammy-systemd-docker:latest

ARG NODE_MAJOR=20
ARG PLAYWRIGHT_MCP_VERSION=0.0.76
ENV DEBIAN_FRONTEND=noninteractive \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

# Base tooling + curated headless-chromium runtime libs (matches the set
# install-council-agent.sh installs on a bare VM; deliberately NOT --with-deps,
# no xvfb — Playwright runs headless).
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git jq gnupg python3 python3-yaml \
      libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
      libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
      libgbm1 libxcb1 libxext6 libx11-6 libpango-1.0-0 libcairo2 \
      libasound2 libatspi2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Node 20 + the Claude vendor CLI + the Playwright MCP server + its chromium.
RUN curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g --omit=dev \
       @anthropic-ai/claude-code@latest \
       @playwright/mcp@${PLAYWRIGHT_MCP_VERSION} \
    && npx --yes @playwright/mcp@${PLAYWRIGHT_MCP_VERSION} install-browser chromium \
    && rm -rf /var/lib/apt/lists/* /root/.npm

# Current docker-compose plugin, OVERRIDING the base image's.
#
# nestybox/ubuntu-jammy-systemd-docker ships compose 2.6.0 (2022). It cannot
# parse a nested interpolation — ``${VAR:-${HOME}/path}`` — and fails the whole
# file with ``invalid interpolation format ... "${HOME"``. Measured 2026-07-29:
# a worker could not bring this very project up for exactly that reason while
# the host (2.32.4) parsed the same file fine, so the defect was invisible
# outside the task container. A modern project will keep meeting constructs a
# three-year-old client does not know; pin forward rather than write compose
# files down to it.
ARG COMPOSE_VERSION=v2.32.4
RUN mkdir -p /usr/local/lib/docker/cli-plugins \
    && curl -fsSL \
       "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-$(uname -m)" \
       -o /usr/local/lib/docker/cli-plugins/docker-compose \
    && chmod +x /usr/local/lib/docker/cli-plugins/docker-compose \
    && docker compose version

# uv on /usr/local/bin — the worker's test/lint runner (uv run pytest/ruff/pyright).
RUN curl -fsSL https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh

# Entrypoint-discovery + the `workspace-env` shim (M4): the worker runs
# `workspace-env up` to bring up the compose stack and print the URLs to open.
# (Build context = repo root, like the UI image — see install-council-agent.sh.)
COPY services/council-agent/src/council_agent/workspace_discovery.py \
     /usr/local/lib/workspace/workspace_discovery.py
COPY infrastructure/docker/workspace/workspace-env /usr/local/bin/workspace-env
RUN chmod +x /usr/local/bin/workspace-env

# Pin the INNER docker engine so its embedded BuildKit honours the registry
# mirror the stand configures.
#
# The base image ships 20.10.17, whose embedded BuildKit IGNORES the daemon's
# `registry-mirrors`. Measured 2026-07-30 in a live stand: `docker pull
# node:22-alpine` filled the VM's pull-through cache (4 MB → 59 MB) while a
# BuildKit `FROM nginx:alpine` in the same stand left it untouched and fetched
# upstream. Since `docker compose build` is where a stand spends nearly all of its
# time — 16 services — a mirror the builder ignores buys almost nothing.
#
# 26.1.4 propagates the mirror to BuildKit (verified: `FROM redis:7-alpine` grew
# the cache 59 MB → 75 MB) and still runs under sysbox. The ceiling is real, not
# cautious: docker-ce 29.6.2 with containerd 2.2.6 installs fine and then every
# `docker run` dies with `failed to start shim … connect: invalid argument` —
# the same Docker-29 / containerd-2 incompatibility the header notes for the HOST
# engine, which the inner engine does NOT escape.
ARG INNER_DOCKER_VERSION=5:26.1.4-1~ubuntu.22.04~jammy
ARG INNER_CONTAINERD_VERSION=1.7.28-1~ubuntu.22.04~jammy
RUN install -m0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu jammy stable" \
       > /etc/apt/sources.list.d/docker.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends --allow-downgrades \
        "docker-ce=${INNER_DOCKER_VERSION}" \
        "docker-ce-cli=${INNER_DOCKER_VERSION}" \
        "containerd.io=${INNER_CONTAINERD_VERSION}" \
    && rm -rf /var/lib/apt/lists/* \
    && docker --version

# Align the INNER dockerd's MTU with the stand's uplink before it starts.
#
# install-council-agent.sh already does this for the VM's dockerd, but a stand
# runs a second one inside itself and that one had no daemon.json at all — so
# every `docker build` step and every image pull ran on a 1500-byte bridge over
# a 1370-byte path and blackholed. See the project's MTU decisions in the
# knowledge base; the symptom is a TLS handshake that hangs while TCP connects.
COPY infrastructure/docker/workspace/workspace-inner-docker /usr/local/bin/workspace-inner-docker
COPY infrastructure/docker/workspace/workspace-inner-docker.service \
     /etc/systemd/system/workspace-inner-docker.service
RUN chmod +x /usr/local/bin/workspace-inner-docker \
    && systemctl enable workspace-inner-docker.service

# The stand's worktree is a bind mount from the VM, owned by the unprivileged
# council-agent user; the worker inside this container is root. Git refuses to
# operate on a repository owned by someone else ("detected dubious ownership"),
# so every single turn opened by failing its first git command and spending a
# move working out why. The container IS the isolation boundary and every
# repository in it arrives this way, so the exemption is system-wide here —
# same call the orchestrator already makes per-invocation with
# `-c safe.directory=*` when it reads a developer-owned local checkout.
RUN git config --system --add safe.directory '*'

# Build-time sanity: the worker toolchain resolves on PATH.
RUN claude --version && node --version && npm --version \
    && uv --version && git --version && jq --version \
    && python3 /usr/local/lib/workspace/workspace_discovery.py --help >/dev/null 2>&1 \
       || python3 -c "import ast; ast.parse(open('/usr/local/lib/workspace/workspace_discovery.py').read())"

# Council's hooks on the hook program are registered as command + args, which Claude Code reads
# from 2.1.139 (HK-D7, the registry's min_version in council-hooks/agents.json); an older one would
# run none of them and say nothing, so the image does not build on one.
RUN v="$(claude --version | cut -d' ' -f1)" \
    && [ "$(printf '%s\n' 2.1.139 "$v" | sort -V | head -n 1)" = 2.1.139 ] \
    || { echo "Claude Code $v is older than 2.1.139, which Council's hooks need" >&2; exit 1; }

# The base image's ENTRYPOINT/CMD is systemd (PID 1), which starts the inner
# dockerd via docker.service — leave it intact.
