# ============================================================================
# AI Council — custom Caddy image for the preview reverse proxy (T10.2)
# ============================================================================
# The stock ``caddy:2-alpine`` image cannot solve the ACME **DNS-01**
# challenge: the DNS-provider modules are not compiled in.  A wildcard
# certificate for ``*.preview.<domain>`` is ONLY obtainable via DNS-01
# (Let's Encrypt issues wildcards exclusively through DNS-01, never
# HTTP-01 / TLS-ALPN), so the preview proxy needs a Caddy binary built
# with the provider plugin(s).
#
# We bake in the two providers the roadmap names (Route53 / Cloudflare).
# Operators pick one at runtime via ``AI_COUNCIL_PREVIEW_DNS_PROVIDER``
# (see the Caddyfile entrypoint); the unused plugin is inert.  Adding a
# provider = one more ``--with`` line + rebuild.
#
# Build context is ``infrastructure/caddy/`` (see docker-compose
# ``caddy-preview.build``).  ``xcaddy`` fetches Go modules from the
# network at build time — an offline/air-gapped host must pre-seed a Go
# module proxy or use a pre-built image.
# ----------------------------------------------------------------------------
# 2.11.4. The floor is still caddy-dns/route53 v1.6.2 (it pins caddy/v2 >=
# 2.10.2) and cloudflare builds against it too; the ceiling is whatever the
# official image publishes. Builder and runtime share the ARG so the two Caddy
# versions can never drift apart.
#
# Was 2.10.2, which Trivy scored at 67 CRIT/HIGH — the single worst image we
# build. Almost all of it is Go: 7 caddy CVEs of its own (through 2.11.4), plus
# everything statically linked into the binary — smallstep/certificates (2
# CRITICAL), google.golang.org/grpc (1 CRITICAL), quic-go, nebula, go-jose,
# x/crypto, x/net, and 14 findings in the Go stdlib itself. A statically linked
# Go binary carries its whole dependency tree in the image, so rebuilding on a
# current Caddy is what refreshes all of it at once.
ARG CADDY_VERSION=2.11.4

FROM caddy:${CADDY_VERSION}-builder AS builder
# PINNED, not `auto`. `auto` takes the builder image's stock Go unless a plugin's
# go.mod demands newer — and caddy:2.11.4-builder ships go1.26.5, whose stdlib
# carries eight CRITICAL/HIGH findings measured on release-2026-08-22-1547. Caddy
# publishes on its own cadence, so waiting for upstream to rebuild is waiting an
# unknown time; naming the toolchain here refreshes the whole statically linked
# tree on the next build.
#
# Still fetches the toolchain a plugin pins when that is NEWER (e.g.
# caddy-dns/route53 requires Go >= 1.25) — a named toolchain is a floor, not a
# ceiling. Needs network at build time, as the xcaddy module fetches already do.
#
# Bump it when Trivy reports stdlib findings here; drop it back to `auto` once a
# Caddy release ships a Go without them.
ENV GOTOOLCHAIN=go1.26.6
# The default GOPROXY (proxy.golang.org) redirects archive downloads to
# storage.googleapis.com, and that name does not resolve on this network -- not in
# the container and not on the host, so it is a DNS reachability problem rather
# than Docker's 8.8.8.8 trap. Measured 2026-09-01 across four mirrors: goproxy.io
# 403, athens 404, goproxy.cn 200 with real bytes.
#
# This does NOT loosen the supply chain: GOSUMDB stays on the official sum.golang.org,
# which does resolve, so a mirror serving substituted bytes fails checksum
# verification. Override with --build-arg GOPROXY=... on a network that reaches the
# default.
ARG GOPROXY=https://goproxy.cn,direct
ENV GOPROXY=${GOPROXY}
ENV GOSUMDB=sum.golang.org
# Reproducible plugin set. Pinning is implicit via the builder image's
# Caddy version; xcaddy resolves compatible plugin versions.
# The three `--with` lines after the plugins are NOT plugins: xcaddy runs `go get`
# on every `--with` argument, so naming an indirect dependency at a version
# upgrades it in the generated go.mod. Caddy 2.11.4 links x/text v0.37.0, grpc
# v1.81.0 and x/crypto v0.53.0, which carry the only findings left in this image;
# all three have published fixes that no Caddy release has picked up yet.
# grpc moved v1.82.1 -> v1.83.1 on 2026-09-07 for CVE-2026-84304 (HIGH): the one
# finding a customer scan of release-2026-09-02-1702 left in this image, and the
# same CVE showed up in our other Go service and both Temporal binaries.
# x/crypto v0.53.0 -> 0.55.0 closes CVE-2026-56854 (CRITICAL), measured on this
# image 2026-09-02 and the only CRITICAL across all of our own images that day.
# It names the SUBPACKAGE `/acme` where the other two name a module root, and that
# is not decoration: xcaddy IMPORTS every `--with` argument as a package, and
# golang.org/x/crypto has no Go files at its root -- `cannot find module providing
# package golang.org/x/crypto`, measured. `go get` still resolves the whole MODULE
# to v0.55.0, so the upgrade is identical; only the import has to be real.
# Drop these lines once
# a Caddy release ships them itself — `docker run aquasec/trivy image` on the
# result is how you check.
RUN xcaddy build \
    --with github.com/caddy-dns/cloudflare \
    --with github.com/caddy-dns/route53 \
    --with golang.org/x/text@v0.39.0 \
    --with google.golang.org/grpc@v1.83.1 \
    --with golang.org/x/crypto/acme@v0.55.0

FROM caddy:${CADDY_VERSION}-alpine
# Replace the stock binary with the plugin-enabled one. Everything else
# (entrypoint, /data + /config volumes, non-root behaviour) is inherited
# from the official image.
COPY --from=builder /usr/bin/caddy /usr/bin/caddy

# ``envsubst`` (gettext) renders the Caddyfile template per TLS mode at
# container start — see docker-entrypoint.sh.
#
# ``apk upgrade`` first, in the same layer: the official caddy:*-alpine image is
# rebuilt on Caddy's release cadence, not Alpine's, so its OS packages trail the
# current index by however long it has been since the last Caddy release. On
# 2.11.4 that was curl/libcurl (CVE-2026-5773, CVE-2026-6276) and c-ares
# (CVE-2026-33630) — 5 of this image's 7 findings, all with fixes already
# published by Alpine. Nothing here pins an OS package, so taking the current
# index is safe and keeps the image honest between Caddy releases.
# The upgrade below must actually RUN. `--no-cache` is apk's flag, not Docker's:
# a cached layer freezes the package set at the day it first built, so a rebuild
# silently ships the old packages. Measured 2026-09-07 on api-gateway — the layer
# served from cache kept libuuid 2.42.1-r0 (7 HIGH, fix 2.42.3-r0 published) and
# reached 0 the moment it executed. Every script that builds this image passes
# `--build-arg SECURITY_REFRESH=<build date>`, so the layer re-executes on the
# first build of each day. test_service_dockerfiles.py holds the two halves
# together: the ARG here, and the flag at every build site that ships it.
ARG SECURITY_REFRESH=unset
RUN echo "apk security refresh: ${SECURITY_REFRESH}" && apk upgrade --no-cache && apk add --no-cache gettext

COPY Caddyfile.template /etc/caddy/Caddyfile.template
COPY docker-entrypoint.sh /usr/local/bin/ai-council-caddy-entrypoint.sh
RUN chmod +x /usr/local/bin/ai-council-caddy-entrypoint.sh

ENTRYPOINT ["/usr/local/bin/ai-council-caddy-entrypoint.sh"]
