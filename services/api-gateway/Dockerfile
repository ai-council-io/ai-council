# Alpine, not Debian slim. Measured with Trivy on 2026-08-11: python:3.11-slim
# carries 4 CRITICAL + 21 HIGH from the base alone — perl-base, ncurses,
# util-linux, gzip — none of which Debian has a fix for (`affected` /
# `fix_deferred`) and none of which this service uses. python:3.11-alpine
# measures 0/0 once the runtime stage strips the bundled installer tooling.
FROM python:3.11-alpine AS base
# `apk upgrade`, not just the pinned tag: Alpine publishes fixes into the branch
# repository between base-image releases and the tag itself does not move, so a
# rebuild alone does not pick them up. Measured 2026-09-02 -- 24 of our images
# carried libcrypto3/libssl3 3.5.7-r0 while 3.5.8-r0 (CVE-2026-14456) was already
# published, and the only images reading 0 were the two that run this line.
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
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Network hardening for constrained environments (task stands, CI behind a
# VPN). uv's 30 s and pip's 15 s defaults are sized for a datacentre; measured
# 2026-07-29 from a stand, a single pypi request took 34.9 s during a dip and
# `uv sync` failed the build outright. The link recovers on its own — what it
# needs is patience, not a faster mirror.
#
# UV_LOCK_TIMEOUT is the same argument one layer in. Every service's deps stage
# mounts the ONE uv cache below, uv locks it per wheel, and 300 s is another
# datacentre default: measured 2026-10-14 on a cache the day's disk cleanup had
# emptied, nineteen syncs shared the link, the holder of the `grpcio` lock
# needed longer than that, and three services failed waiting for it — after the
# whole release gate had passed. A lock, unlike a mirror, is always released: a
# live process holds it and the kernel drops it if that process dies, so waiting
# is always right and only its length is a decision. RELEASE_BUILD_JOBS is the
# other half — it bounds how many deps stages queue at all.
ENV UV_HTTP_TIMEOUT=120 PIP_DEFAULT_TIMEOUT=60 PIP_RETRIES=10 UV_LOCK_TIMEOUT=1800

# uv is a BUILD tool. Installed in `base` it would also land in `runtime`,
# which descends from the same stage — along with the pip and setuptools it
# needs. Nothing is copied out of `deps` but the venv, so it is inert here.
FROM base AS deps
RUN pip install uv
COPY pyproject.toml uv.lock ./
COPY packages/shared/pyproject.toml packages/shared/pyproject.toml
COPY packages/proto-gen/pyproject.toml packages/proto-gen/pyproject.toml
COPY services/api-gateway/pyproject.toml services/api-gateway/pyproject.toml
# --mount=type=cache: uv's download cache is shared across builds instead of
# starting empty in every service's deps stage. One `uv.lock` bump used to
# re-download every wheel once per service — nineteen times for one dependency
# change. UV_LINK_MODE=copy because the mount is a different filesystem, so
# uv's default hardlink-out-of-cache fails over to copying anyway, noisily.
# Needs BuildKit; the release build refuses to build without docker-buildx.
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv sync --frozen --no-dev --package api-gateway

FROM base AS runtime
# The service runs out of /app/.venv and never installs anything, so the
# interpreter's bundled pip / setuptools / wheel are dead weight that only
# reports CVEs (wheel CVE-2026-24049; jaraco.context CVE-2026-23949, vendored
# inside setuptools). Removing them is what takes this image to zero.
RUN python -m pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.11/site-packages/pkg_resources \
              /usr/local/lib/python3.11/site-packages/_distutils_hack \
              /usr/local/lib/python3.11/site-packages/distutils-precedence.pth
COPY --from=deps /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/packages/shared/src:/app/packages/proto-gen/src:/app/services/api-gateway/src"
COPY packages/shared/src packages/shared/src
COPY packages/proto-gen/src packages/proto-gen/src
COPY services/api-gateway/src services/api-gateway/src
EXPOSE 8000
# Launch via the package entrypoint (api_gateway/main.py ``__main__``) rather
# than the ``uvicorn`` CLI. Reason: WS protocol-level keepalive must be DISABLED
# (Safari over LAN doesn't answer protocol PONGs → keepalive tears the socket
# down every ~15-20s; an app-level heartbeat in task_ws.py replaces it). The
# ONLY way to disable keepalive is ``ws_ping_interval=None``, which the CLI's
# float ``--ws-ping-interval`` flag cannot express. The old ``--ws-ping-interval
# 0`` did NOT disable it — 0 ≠ None, so keepalive stayed on with a zero-delay
# loop, flooding ~5k PING frames/sec per connection and pegging the CPU
# (incident 2026-06-17). See main.py for the full rationale.
CMD ["python", "-m", "api_gateway.main"]
