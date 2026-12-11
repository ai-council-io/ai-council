# Build context is the repo root (see infrastructure/docker-compose.yml
# `ui.build.context: ..` and the release build's `docker build -f
# ui/Dockerfile .`). The repo-root context is required so the
# `agent-files` stage can read `infrastructure/scripts/`, `scripts/hooks/` and
# the workspace build context. Frontend-only paths in the `web` stage start at
# `ui/...`. A second, named context `agent-runtime` carries the host-runtime
# archive (see the agent-files stage).

# ---------------------------------------------------------------------------
# Stage 1: build the SPA bundle (pnpm + Vite).
# ---------------------------------------------------------------------------
FROM node:20-alpine AS web

WORKDIR /app

RUN npm install -g pnpm@9

COPY ui/package.json ui/pnpm-lock.yaml ./
# `pnpm.patchedDependencies` in package.json points here, and the install applies the patches;
# without them it fails before resolving a single package (ADR-122).
COPY ui/patches ./patches
# --mount=type=cache: the pnpm store survives between builds, so a lockfile
# bump fetches only what actually changed instead of the whole tree. The store
# is a different filesystem from /app, so pnpm copies where it would normally
# hardlink — that is the trade, and it is cheaper than the download.
# Needs BuildKit; the release build refuses to build without docker-buildx.
RUN --mount=type=cache,target=/pnpm-store \
    pnpm install --frozen-lockfile --store-dir=/pnpm-store

COPY ui/ ./
RUN pnpm build

# ---------------------------------------------------------------------------
# Stage 2: the hook program (council-hooks/, HK-2), built for every line of
# council-hooks/platforms.txt from Linux, with zig as the cross linker — there is
# no macOS SDK, so the program links no Apple framework (council-hooks/src/tls.rs).
# Every link is pinned: the Rust image by digest, zig by sha256, cargo-zigbuild by
# version, the crates by Cargo.lock. scripts/stage-agent-files.sh builds this very
# stage (`--target council-hooks-builds --output`), so both roads of the hooks
# archive carry the same binaries from one recipe.
# ---------------------------------------------------------------------------
FROM rust:1.88.0-slim-bookworm@sha256:38bc5a86d998772d4aec2348656ed21438d20fcdce2795b56ca434cf21430d89 AS council-hooks-toolchain

ARG ZIG_VERSION=0.17.0
ARG ZIG_SHA256=1cbe9df9f27e6b78d14ccbca43b6703a404ef79ef1c463de901d7f088d4e2026
ARG CARGO_ZIGBUILD_VERSION=0.24.0
# Half of a 16-core release machine, which builds four images at a time beside it.
ARG CARGO_BUILD_JOBS=4
ENV CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS}

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl xz-utils ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL --retry 5 "https://ziglang.org/download/${ZIG_VERSION}/zig-x86_64-linux-${ZIG_VERSION}.tar.xz" -o /tmp/zig.tar.xz \
    && echo "${ZIG_SHA256}  /tmp/zig.tar.xz" | sha256sum -c - \
    && mkdir -p /opt/zig \
    && tar -xJf /tmp/zig.tar.xz -C /opt/zig --strip-components=1 \
    && rm /tmp/zig.tar.xz
ENV PATH=/opt/zig:$PATH
RUN cargo install cargo-zigbuild --version "${CARGO_ZIGBUILD_VERSION}" --locked
# The standard libraries of every target the table names; universal2 is both macOS ones.
COPY council-hooks/platforms.txt /tmp/platforms.txt
RUN grep -v '^[[:space:]]*#' /tmp/platforms.txt | awk 'NF {print $2}' | sed 's/\.2\..*//' \
        | sed 's/^universal2-apple-darwin$/x86_64-apple-darwin aarch64-apple-darwin/' \
        | xargs rustup target add

FROM council-hooks-toolchain AS council-hooks-build
WORKDIR /src
COPY council-hooks/ ./
# The Windows linker writes the build time into the PE header unless told the date, and one
# moving byte moves the digest of the hooks archive — the version self-update compares —
# on every rebuild of one commit (measured at offset 0x80, HK-2 plan step 2).
ENV SOURCE_DATE_EPOCH=0
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    sh build-platforms.sh /out

FROM scratch AS council-hooks-builds
COPY --from=council-hooks-build /out/ /

# ---------------------------------------------------------------------------
# Stage 3: the files a developer VM installs from Council (ADR-025, RN-D25),
# served under /agent/ by the nginx stage below.
#
# The agent itself is the host-runtime archive (`host-runtime.tar.zst`) — the
# same tree the Council host's local agent runs: Python, the venv with
# council-agent, claude, Node, codex, gemini, the browser tool. A VM downloads
# it from here instead of building a venv from PyPI and fetching Node and the
# CLIs from the internet (RN-D10). It is built by
# the release build and arrives through the named build
# context `agent-runtime` (the release build: `--build-context agent-runtime=<dir>`;
# compose: `additional_contexts`, default infrastructure/agent-runtime/). An empty
# context builds an image that serves no agent: the installer and the toolkit
# page then say so, rather than a VM half-installing.
#
# Baking (vs. bind-mounting from the host) is what lets `docker compose build ui`
# AND the release build produce a ui that serves the agent of its own release — operators
# never meet "fresh services + stale agent" (the 2026-04-28 incident).
# ---------------------------------------------------------------------------
FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim AS agent-files

WORKDIR /repo

# The archive, when the context carries one, and the Claude Code version it carries
# (the manifest names it). The bracket makes each source a pattern, and a pattern
# that matches nothing copies nothing instead of failing the build.
COPY --from=agent-runtime host-runtime.tar.zs[t] claude-version.tx[t] /agent-files/

# T-VMU — the root-side machinery (updater, boot guard, reaper, their units).
# MUST come before the manifest step: these files are part of the bundle
# identity, so emitting the manifest first would leave a changed reaper or
# updater invisible to a VM, which compares ids and exits "already current".
# The whole `council-agent-*` family, not a hand-kept list: a glob cannot fall
# out of sync with the directory. `install-council-agent.sh` is deliberately
# outside the prefix: it is the operator's entry point, published by its own step.
COPY infrastructure/scripts/council-agent-* /agent-files/

# AI Council hooks — staged as a tarball so install-council-agent.sh AND the
# Profile → API Keys one-liner (scripts/install-hooks.sh, download mode) can
# fetch + extract it into ~/.claude/hooks/. Ships the hooks package; the telemetry
# hook is the program's since HK-3.1, so there is no second package to ship beside
# it. MUST mirror scripts/stage-agent-files.sh — both publish paths feed the
# same /agent/ surface, so a step added to one but not the other silently drops
# the artifact from whichever path a given host was built with.
COPY scripts/hooks/ai-council-conventions ./scripts/hooks/ai-council-conventions
# install-hooks.sh and the table of hook registrations ride along on purpose (AF-81) — the
# registrations self-update tracks live in council-hooks/hook-registrations.json, not in any hook
# script. See the long comment at the matching tar in scripts/stage-agent-files.sh.
COPY scripts/install-hooks.sh ./scripts/install-hooks.sh
COPY council-hooks/hook-registrations.json ./council-hooks/hook-registrations.json
# The hook program for every platform, with the table the installers pick by (stage 2). At
# the path the host road builds it to (council-hooks/target/builds), so the two tar commands
# name the same members.
COPY --from=council-hooks-builds / ./council-hooks/target/builds/
# --exclude mirrors scripts/stage-agent-files.sh. Inert here — .dockerignore
# already keeps __pycache__ out of the build context — and that is exactly why it
# must be written: the exclusion is what makes the two paths produce the SAME
# sha256 from one commit, and the host path needs it because it tars a working
# tree. Dropping it here would leave the agreement resting on .dockerignore, one
# file away from the archive it governs.
RUN tar czf /agent-files/ai-council-hooks.tar.gz \
        --exclude='__pycache__' --exclude='*.pyc' \
        -C /repo/scripts/hooks ai-council-conventions \
        -C /repo/scripts install-hooks.sh \
        -C /repo/council-hooks hook-registrations.json \
        -C /repo/council-hooks/target/builds ai-council-builds \
    && sha256sum /agent-files/ai-council-hooks.tar.gz | cut -d' ' -f1 \
        > /agent-files/ai-council-hooks.tar.gz.sha256

# Model B — per-task workspace image build context, staged so
# install-council-agent.sh (sysbox mode, opt-in) can fetch + extract it and run
# ``docker build -f infrastructure/docker/workspace/Dockerfile <extracted>``.
# MUST mirror scripts/stage-agent-files.sh — both publish paths feed the same
# /agent/ surface; this step once lived ONLY in the shell script, so the released
# ui image shipped without the tarball and the VM install 404'd at the sysbox step.
# Paths are kept repo-relative so the workspace Dockerfile's COPY lines resolve.
# The whole directory, not a hand-kept file list: measured 2026-07-29, adding the
# MTU unit to the workspace Dockerfile produced a tarball without it and the VM
# build died at COPY. A directory cannot drift from itself.
COPY infrastructure/docker/workspace/ ./infrastructure/docker/workspace/
COPY services/council-agent/src/council_agent/workspace_discovery.py \
     ./services/council-agent/src/council_agent/workspace_discovery.py
RUN tar czf /agent-files/ai-council-workspace-build.tar.gz -C /repo \
        infrastructure/docker/workspace \
        services/council-agent/src/council_agent/workspace_discovery.py

# Without the archive (the open build) a VM builds the agent itself from the network
# (owner's decision 2026-12-01): Council serves the agent's wheels, its pinned
# requirements and the runtime recipe instead. Placed after the tarballs above so the
# sources it needs do not move their layers. Only the workspace members in the closure of the
# host runtime's three programs are copied (the stager's PROGRAMS: council-agent,
# claude-bridge[service], agent-job-worker — a Council without a checkout builds its host
# processes from the same pieces), so nothing else of the workspace enters a Council image;
# one missing here fails the build at its `uv build`.
COPY pyproject.toml uv.lock ./
COPY packages/proto-gen/ ./packages/proto-gen/
COPY packages/resumable-turn-stream/ ./packages/resumable-turn-stream/
COPY packages/shared/ ./packages/shared/
COPY services/claude-bridge/ ./services/claude-bridge/
COPY services/council-agent/ ./services/council-agent/
COPY services/agent-job-worker/ ./services/agent-job-worker/
COPY infrastructure/agent-runtime-recipe/ ./infrastructure/agent-runtime-recipe/
COPY scripts/_stage_agent_network_source.py ./scripts/_stage_agent_network_source.py
RUN if [ ! -f /agent-files/host-runtime.tar.zst ]; then \
        python3 /repo/scripts/_stage_agent_network_source.py --out /agent-files --repo-root /repo; \
    fi

# Bundle manifest (T-VMU) — content-derived bundle_id over what a VM installs (the
# archive, or the network pieces staged above) and the root-side files, served at
# /agent/manifest.json. Last, because it hashes what the steps before it staged. Git
# metadata is best-effort (no .git in this context) → display_version falls back to
# the bundle_id, which is still exact and content-derived.
COPY scripts/_emit_agent_manifest.py ./scripts/_emit_agent_manifest.py
RUN python3 /repo/scripts/_emit_agent_manifest.py --artifact-dir /agent-files --repo-root /repo

# Runnable entry point used by the dev `agent-files` compose service
# (infrastructure/docker-compose.override.yml). The override bind-mounts
# `infrastructure/agent-artifacts/` to `/out/` and runs this stage as a one-shot,
# so `docker compose up -d --build` repopulates the host dir that nginx serves
# from. Multi-stage `COPY --from=agent-files` in the production image ignores
# CMD, so this has no effect on release.
#
# It publishes /agent-files WHOLE, by glob, and that is load-bearing rather than
# terse. It used to name every artifact in three hand-written lists (rm, cp,
# chmod), and `ai-council-hooks.tar.gz.sha256` was in none of them: the stage
# wrote the digest beside the tarball, this script republished the TARBALL and
# left the OLD digest in place. Measured on this host 2026-09-02 — advertised
# 0314e3ce against an actual 27334745, served that way over HTTP. That digest is
# the only update trigger a download-mode install ever receives.
#
# The list was the defect, not the missing entry. A glob cannot omit a member the
# stage produces. Hidden files stay out by construction (`*` does not match them),
# which is what keeps /out/.gitignore alive across a republish; nothing served
# from /agent/ is hidden.
RUN printf '#!/bin/sh\nset -e\nrm -f /out/*\ncp -a /agent-files/* /out/\nchmod 0666 /out/*\necho "agent-files: published $(ls /out | wc -l) files to /out"\n' \
    > /usr/local/bin/publish-agent-files \
 && chmod +x /usr/local/bin/publish-agent-files
CMD ["publish-agent-files"]

# ---------------------------------------------------------------------------
# Stage 4: nginx runtime — serves the SPA + the bootstrap script + the
# agent files. The install script and the agent files are baked here so the
# image is self-contained; docker-compose.override.yml may bind-mount
# infrastructure/scripts/ on top for fast dev iteration on the script
# itself (no rebuild required).
# ---------------------------------------------------------------------------
FROM nginx:alpine
# `apk upgrade`, not just the pinned tag: Alpine publishes fixes into the branch
# repository between base releases and the tag itself does not move, so rebuilding
# alone does not pick them up. Measured 2026-09-02 -- 24 of our images carried
# libcrypto3/libssl3 3.5.7-r0 while 3.5.8-r0 (CVE-2026-14456) was already published.
# The upgrade below must actually RUN. `--no-cache` is apk's flag, not Docker's:
# a cached layer freezes the package set at the day it first built, so a rebuild
# silently ships the old packages. Measured 2026-09-07 on api-gateway — the layer
# served from cache kept libuuid 2.42.1-r0 (7 HIGH, fix 2.42.3-r0 published) and
# reached 0 the moment it executed. Every script that builds this image passes
# `--build-arg SECURITY_REFRESH=<build date>`, so the layer re-executes on the
# first build of each day. test_service_dockerfiles.py holds the two halves
# together: the ARG here, and the flag at every build site that ships it.
ARG SECURITY_REFRESH=unset
RUN echo "apk security refresh: ${SECURITY_REFRESH}" && apk upgrade --no-cache

COPY --from=web /app/dist /usr/share/nginx/html
COPY ui/nginx.conf /etc/nginx/conf.d/default.conf
# The base image's 10-listen-on-ipv6-by-default.sh is removed, and it cost nothing:
# it only ever rewrites a STOCK default.conf (it compares the file's checksum with the
# packaged one first), ours replaces that file and already carries `listen [::]:80`,
# so for this image it always exited having done nothing. What it DID do is hang:
# it runs `apk manifest nginx` with stdin inherited from the entrypoint's
# `find | sort | while read` loop, and apk-tools 3.0.8 — brought in by the
# `apk upgrade` above; the base shipped 3.0.6 — never returns there. Measured
# 2026-09-23: nginx never started, the container sat "Up" answering every
# connection with a reset, and the same image without this script reached
# "Configuration complete". Held by test_service_dockerfiles.py.
RUN rm -f /docker-entrypoint.d/10-listen-on-ipv6-by-default.sh
# Shared location set for the HTTP server and the optional HTTPS server the
# TLS entrypoint hook generates when a cert/key pair is mounted (plan block 5,
# customer distribution). Keep locations in nginx-server-common.conf.
COPY ui/nginx-server-common.conf /etc/nginx/ai-council-server-common.conf
COPY ui/docker-entrypoint.d/50-ai-council-tls.sh /docker-entrypoint.d/50-ai-council-tls.sh
RUN chmod +x /docker-entrypoint.d/50-ai-council-tls.sh

# VM bootstrap script (alias target in nginx.conf:
# /usr/share/nginx/html/_bootstrap/install-council-agent.sh).
COPY infrastructure/scripts/install-council-agent.sh \
     /usr/share/nginx/html/_bootstrap/install-council-agent.sh

# Hooks bootstrap one-liner (alias target in nginx.conf:
# /usr/share/nginx/html/_bootstrap/install-hooks.sh). Same script used for
# local-checkout installs; in download mode it fetches /agent/ai-council-
# hooks.tar.gz and wires the API token into ~/.claude/settings.json. Handed
# out at Profile → API Keys.
COPY scripts/install-hooks.sh \
     /usr/share/nginx/html/_bootstrap/install-hooks.sh
# Its Windows twin, handed out beside it (`irm <origin>/install-hooks.ps1 | iex`).
COPY scripts/install-hooks.ps1 \
     /usr/share/nginx/html/_bootstrap/install-hooks.ps1

# What a VM installs (location ^~ /agent/ in nginx.conf serves these as
# application/octet-stream): the runtime archive, its manifest, the root-side
# council-agent-* machinery, the hooks and the Model B build context — all staged
# by the agent-files stage, so what is served is what the manifest hashed.
COPY --from=agent-files /agent-files/ /usr/share/nginx/html/agent/

EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
