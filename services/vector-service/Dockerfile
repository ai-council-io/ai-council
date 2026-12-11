# The embedding model is NOT downloaded here — it is baked into the base image
# (services/vector-service/Dockerfile.base). This app image just `FROM`s it, so
# releases never hit HuggingFace. Override the base ref with --build-arg when
# building against a registry copy (the release build does this).
#
# The default names the image the compose `vector-base` service builds, and
# vector-service `depends_on` it, so `docker compose build` produces the base
# first. Building this Dockerfile OUTSIDE compose therefore requires either that
# base present locally (`docker compose build vector-base`) or an explicit
# --build-arg pointing at a registry copy.
ARG VECTOR_BASE_IMAGE=ai-council/vector-base:models-3

FROM ${VECTOR_BASE_IMAGE} AS base
# base provides: WORKDIR /app, uv, the embedding model at /opt/fastembed_cache,
# and FASTEMBED_CACHE_PATH + HF_HUB_OFFLINE=1.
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

FROM base AS deps
COPY pyproject.toml uv.lock ./
COPY packages/shared/pyproject.toml packages/shared/pyproject.toml
COPY packages/proto-gen/pyproject.toml packages/proto-gen/pyproject.toml
COPY services/vector-service/pyproject.toml services/vector-service/pyproject.toml
# --mount=type=cache: uv's download cache is shared across builds instead of
# starting empty in every service's deps stage. One `uv.lock` bump used to
# re-download every wheel once per service — nineteen times for one dependency
# change. UV_LINK_MODE=copy because the mount is a different filesystem, so
# uv's default hardlink-out-of-cache fails over to copying anyway, noisily.
# Needs BuildKit; the release build refuses to build without docker-buildx.
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv sync --frozen --no-dev --package vector-service

FROM base AS runtime
# This service cannot go to Alpine — onnxruntime (via fastembed) publishes 12
# manylinux wheels and 0 musllinux ones — so it takes the other route to a clean
# base: Ubuntu, which is glibc (wheels install unchanged) and actually ships the
# patches Debian defers. See the measurements in Dockerfile.base.
#
# The installer tooling that had to be stripped on the Debian base does not
# exist here in the first place: the base carries uv as a static binary and no
# pip, and `uv sync` builds /app/.venv without one. Only uv itself is removed —
# the runtime never installs anything.
RUN rm -f /usr/local/bin/uv
COPY --from=deps /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/packages/shared/src:/app/packages/proto-gen/src:/app/services/vector-service/src"
COPY packages/shared/src packages/shared/src
COPY packages/proto-gen/src packages/proto-gen/src
COPY services/vector-service/src services/vector-service/src
EXPOSE 50053
EXPOSE 8003
CMD ["python", "-m", "vector_service.main"]
