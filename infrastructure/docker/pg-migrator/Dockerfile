# The PostgreSQL cluster gate: decides whether `compose up` may start the new
# server on the existing data directory, and carries the databases across when it
# may not. The Postgres twin of infrastructure/docker/qdrant-migrator.
#
# WHY THIS BASE, AND WHY TWO CLIENTS
# ----------------------------------
# `pg_dump` may be NEWER than the server it reads, never older — it aborts on a
# version mismatch. So a 17 -> 15 move cannot be taken with the 15 tooling alone:
# the dump needs pg_dump 17, and the restore is driven by the psql that came with
# it (a dump may carry meta-commands an older psql does not understand).
#
# The base is the SAME postgres image the stack ships, so the bundle carries one
# PostgreSQL base and not two; the source-version client comes from Alpine's
# `postgresql<N>-client` package on top of it.
FROM postgres:15-alpine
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

# The major version this migrator must be able to DUMP FROM — i.e. the version
# the deployment is coming off. Alpine 3.24 (what postgres:15-alpine is built on)
# carries postgresql17-client and postgresql18-client; a major it does not have
# fails the build here, loudly, instead of failing a deploy quietly.
ARG SOURCE_PG_MAJOR=17

# python3: the two migration scripts are Python, like every other tool in this
# repository, and the postgres image carries no interpreter.
# postgresql${SOURCE_PG_MAJOR}-client: pg_dump / pg_dumpall / psql for the source.
RUN apk add --no-cache python3 "postgresql${SOURCE_PG_MAJOR}-client" \
    # gosu exists only for the postgres entrypoint's privilege drop, which this
    # image never runs — and it is the single largest CVE contributor in the
    # postgres images (its Go standard library). Removing it is the same move,
    # for the same reason, as stripping pip/setuptools out of the service images.
    && rm -f /usr/local/bin/gosu \
    # Nothing here ever installs a package.
    && rm -rf /var/cache/apk/* \
    && "/usr/libexec/postgresql${SOURCE_PG_MAJOR}/pg_dump" --version

# Alpine's versioned clients link against the apk libpq in /usr/lib, but the
# official postgres image runs `ldconfig /usr/local/lib`, so its OWN older libpq
# wins the lookup. Measured 2026-08-21: pg_dump 17 still ran, while psql 17 died
# with "Error relocating …: PQsetChunkedRowsMode: symbol not found" — the worst
# possible shape, since the export would succeed and the restore fail.
#
# Setting it image-wide is safe in BOTH directions: the image's own 15 binaries
# run fine against the newer libpq (verified), because libpq keeps its ABI.
#
# pg_migrate.py sets this per invocation as well; having it in the environment
# too means a hand-run `psql` inside this container behaves like the tool does.
ENV LD_LIBRARY_PATH=/usr/lib

WORKDIR /opt/pg-migrator
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Both halves ship together on purpose: pg_generation.py resolves the tool beside
# itself, so there is exactly one copy of the migration logic in the product and
# no path to configure.
COPY scripts/pg_migrate.py ./pg_migrate.py
COPY infrastructure/docker/pg-migrator/pg_generation.py ./pg_generation.py

# No default command: the compose services pass `preflight` and `restore`, and an
# image that silently defaults to one of them would be a footgun the day somebody
# runs it by hand.
ENTRYPOINT ["python3", "/opt/pg-migrator/pg_generation.py"]
