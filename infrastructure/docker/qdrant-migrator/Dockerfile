# The Qdrant store gate: decides whether `compose up` may start the new server on
# the existing store, and carries the points across when it may not.
#
# Deliberately the thinnest image in the stack. Both scripts are standard-library
# only, so there is no venv, no uv, no lockfile and nothing to resolve — which is
# also why an air-gapped host needs nothing from us but this image.
#
# python:3.11-alpine is the same base all 21 service images use, so in
# `images.tar.zst` this costs the two .py files and a manifest, not a base layer.
# The reason that base was chosen is measured and recorded in
# services/state-service/Dockerfile: python:3.11-slim carries 4 CRITICAL + 21 HIGH
# from the base alone with no Debian fix, alpine measures 0/0 once the bundled
# installer tooling is stripped.
FROM python:3.11-alpine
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

# Nothing here ever installs a package, so pip / setuptools / wheel are dead
# weight that only reports CVEs. Same removal, same reason, as every service image.
RUN python -m pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.11/site-packages/pkg_resources \
              /usr/local/lib/python3.11/site-packages/_distutils_hack \
              /usr/local/lib/python3.11/site-packages/distutils-precedence.pth

WORKDIR /opt/qdrant-migrator
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Both halves ship together on purpose: store_generation.py resolves the tool
# beside itself, so there is exactly one copy of the migration logic in the
# product and no path to configure.
COPY scripts/qdrant_migrate.py ./qdrant_migrate.py
COPY infrastructure/docker/qdrant-migrator/store_generation.py ./store_generation.py

# No default command: the two compose services pass `preflight` and `restore`,
# and an image that silently defaults to one of them would be a footgun the day
# somebody runs it by hand.
ENTRYPOINT ["python", "/opt/qdrant-migrator/store_generation.py"]
