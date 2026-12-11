#!/bin/sh
# Bring up the local ACME DNS-01 rig and verify Caddy obtains a wildcard
# cert for *.preview.test from Pebble via the real ACME DNS-01 protocol
# (DNS challenge solved by writing a TXT to BIND9 over RFC2136).
#
# Usage:  ./run.sh          # up + verify
#         ./run.sh down     # tear down (incl. volumes)
set -eu
cd "$(dirname "$0")"
COMPOSE="docker compose -f docker-compose.yml"

if [ "${1:-}" = "down" ]; then
    $COMPOSE down -v
    exit 0
fi

# 1. Pebble's static endpoint CA — Caddy must trust it to talk to :14000.
if [ ! -s pebble.minica.pem ]; then
    echo "==> extracting Pebble endpoint CA (pebble.minica.pem)"
    cid=$(docker create ghcr.io/letsencrypt/pebble:latest)
    docker cp "$cid:/test/certs/pebble.minica.pem" ./pebble.minica.pem
    docker rm "$cid" >/dev/null
fi

echo "==> building + starting rig (bind9 + pebble + caddy/rfc2136)"
$COMPOSE up -d --build

echo "==> waiting for Caddy to obtain *.preview.test via ACME DNS-01 (up to ~90s)"
ok=""
i=0
while [ "$i" -lt 45 ]; do
    if $COMPOSE logs caddy-acme-test 2>/dev/null | grep -q "certificate obtained successfully"; then
        ok=1; break
    fi
    if $COMPOSE logs caddy-acme-test 2>/dev/null | grep -qiE "error obtaining certificate|no solvers|could not get certificate"; then
        echo "!! Caddy reported a cert error:"
        $COMPOSE logs caddy-acme-test 2>/dev/null | grep -iE "error|obtain|challenge" | tail -8
        exit 1
    fi
    i=$((i + 1)); sleep 2
done

if [ -z "$ok" ]; then
    echo "!! timed out; last Caddy logs:"; $COMPOSE logs caddy-acme-test 2>/dev/null | tail -15; exit 1
fi

echo "==> SUCCESS — Caddy obtained the wildcard cert. Proof:"
$COMPOSE logs caddy-acme-test 2>/dev/null | grep -iE "certificate obtained|preview.test" | tail -3
echo "==> issued cert (issuer should be a Pebble CA):"
$COMPOSE exec -T caddy-acme-test sh -c \
  'find /data -name "wildcard_.preview.test*.crt" -exec cat {} \;' 2>/dev/null \
  | openssl x509 -noout -issuer -subject -ext subjectAltName 2>/dev/null \
  || echo "   (inspect manually: docker compose exec caddy-acme-test find /data -name '*.crt')"
