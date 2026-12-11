# Build context is the repo root (see infrastructure/docker-compose.yml
# `diagram-validator.build.context: ..`), matching every other service here.
#
# mermaid is bundled into a single file (70 MB of dist -> ~7 MB); jsdom stays
# external because it reads its own resources off disk at runtime and does not
# survive bundling.

# ---------------------------------------------------------------------------
# Stage 1: bundle the validator (mermaid inlined).
# ---------------------------------------------------------------------------
FROM node:22-alpine AS bundle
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

WORKDIR /build

# npm ci, not npm install: the whole premise is "the same mermaid the UI renders
# with" (pinned by tests/unit/test_mermaid_version_lockstep.py). Building off
# package.json alone lets transitive deps float per build, which is exactly the
# drift the pin exists to prevent.
COPY services/diagram-validator/package.json services/diagram-validator/package-lock.json ./
# --mount=type=cache: npm's download cache, shared with the runtime-deps stage
# below and with every later build. Needs BuildKit; the release build refuses
# to build without docker-buildx.
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund

COPY services/diagram-validator/src ./src
RUN npm run bundle

# ---------------------------------------------------------------------------
# Stage 2: runtime dependencies — jsdom only.
#
# The pin is not repeated here: we reuse the service's own package.json and
# strip everything that got bundled, so jsdom has exactly one source of truth.
# ---------------------------------------------------------------------------
FROM node:22-alpine AS runtime-deps
# `apk upgrade`, not just the pinned tag: Alpine publishes fixes into the branch
# repository between base releases and the tag itself does not move, so rebuilding
# alone does not pick them up. Measured 2026-09-02 -- 24 of our images carried
# libcrypto3/libssl3 3.5.7-r0 while 3.5.8-r0 (CVE-2026-14456) was already published.
# Same cache-bust as the first stage — see the comment there.
ARG SECURITY_REFRESH=unset
RUN echo "apk security refresh: ${SECURITY_REFRESH}" && apk upgrade --no-cache

WORKDIR /rt

COPY services/diagram-validator/package.json services/diagram-validator/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm pkg delete dependencies.mermaid devDependencies scripts \
 && npm install --omit=dev --no-package-lock --no-audit --no-fund

# ---------------------------------------------------------------------------
# Stage 3: runtime.
# ---------------------------------------------------------------------------
FROM node:22-alpine AS runtime
# `apk upgrade`, not just the pinned tag: Alpine publishes fixes into the branch
# repository between base releases and the tag itself does not move, so rebuilding
# alone does not pick them up. Measured 2026-09-02 -- 24 of our images carried
# libcrypto3/libssl3 3.5.7-r0 while 3.5.8-r0 (CVE-2026-14456) was already published.
# Same cache-bust as the first stage — see the comment there.
ARG SECURITY_REFRESH=unset
RUN echo "apk security refresh: ${SECURITY_REFRESH}" && apk upgrade --no-cache

WORKDIR /app

ENV NODE_ENV=production \
    AI_COUNCIL_DIAGRAM_VALIDATOR_PORT=8080

# Drop the bundled npm. This image runs `node server.mjs` and installs nothing,
# but node:22-alpine ships npm with its own vendored dependency tree under
# /usr/local/lib/node_modules/npm/node_modules — which is where BOTH of this
# image's Trivy findings live: sigstore 3.1.0 (CVE-2026-48815) and picomatch
# (CVE-2026-33671). Neither is a dependency of ours; grepping package.json for
# them finds nothing, which is what makes them easy to misdiagnose.
# Same class as the pip/setuptools strip in the Python images.
RUN rm -rf /usr/local/lib/node_modules/npm \
           /usr/local/bin/npm \
           /usr/local/bin/npx

COPY --from=runtime-deps /rt/node_modules ./node_modules
COPY --from=bundle /build/dist/server.mjs ./server.mjs

USER node

EXPOSE 8080

CMD ["node", "server.mjs"]
