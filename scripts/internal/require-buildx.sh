#!/usr/bin/env bash
# Refuse to build when the daemon cannot honour `RUN --mount=type=cache`.
#
# Twenty-one Dockerfiles under services/ and ui/ mount uv's, pnpm's and npm's
# download caches into their dependency stages. Without that mount every
# service's deps stage starts from an empty cache, so ONE `uv.lock` bump
# re-downloads every wheel once per service — nineteen times for one change.
#
# The legacy builder does not understand the syntax at all. It does not warn
# and skip: it fails to parse the Dockerfile, mid-release, after the gate has
# passed and the registry login has happened. This check moves that failure to
# the front and says what to install, because "unknown flag: --mount" on line
# 26 of a service Dockerfile does not.
#
# Called by every script that builds those Dockerfiles.
# tests/unit/test_release_context/test_cache_mounts_have_a_builder.py derives
# that list from the tree rather than restating it, so a builder cannot be
# added without this check.
set -euo pipefail

if [[ "${DOCKER_BUILDKIT:-1}" == "0" ]]; then
    echo "ERROR: DOCKER_BUILDKIT=0 forces the legacy builder, which cannot parse
the 'RUN --mount=type=cache' lines in this repo's Dockerfiles. Unset it." >&2
    exit 1
fi

if ! docker buildx version >/dev/null 2>&1; then
    echo "ERROR: docker buildx is not installed.

This repo's Dockerfiles mount the uv / pnpm / npm download caches into their
dependency stages ('RUN --mount=type=cache'). The legacy builder cannot parse
that, so the build would die on an unrecognised flag rather than fall back.

Install it:
    sudo apt install docker-buildx        # Debian / Ubuntu
    https://docs.docker.com/go/buildx/    # anything else" >&2
    exit 1
fi
