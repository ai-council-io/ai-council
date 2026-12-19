#!/bin/sh
# Optional HTTPS for the AI Council UI.
#
# When a certificate/key pair is mounted at /etc/nginx/tls/{cert,key}.pem
# (see the infrastructure/docker-compose.tls.yml overlay), generate an HTTPS server
# that mirrors the HTTP one — both include ai-council-server-common.conf, so
# the two vhosts can never drift. Without the pair the image behaves exactly
# as before (HTTP :80 only) and this hook is a no-op.
#
# With the pair, the plain-HTTP server also sends a BROWSER's navigation to HTTPS:
# the gateway marks its sign-in cookie Secure on such a stack, and a browser does not
# keep a Secure cookie over http://. Only requests carrying Upgrade-Insecure-Requests: 1
# are redirected — browsers send it on every http:// navigation, while host_runtime.py,
# curl (/agent/, the install scripts), hooks and MCP clients do not, and keep their
# plain-HTTP answers. ui/nginx.conf includes the snippet in its :80 server.
#
# Runs from the stock nginx image's /docker-entrypoint.d mechanism.
# AI_COUNCIL_NGINX_DIR moves /etc/nginx for the unit test only.
set -e

NGINX_DIR="${AI_COUNCIL_NGINX_DIR:-/etc/nginx}"
CERT="$NGINX_DIR/tls/cert.pem"
KEY="$NGINX_DIR/tls/key.pem"
# default.conf defines the log format shared by both servers.
OUT="$NGINX_DIR/conf.d/tls-ai-council.conf"
REDIRECT="$NGINX_DIR/ai-council-http-to-https.conf"

if [ -f "$CERT" ] && [ -f "$KEY" ]; then
    HTTPS_PORT="${AI_COUNCIL_UI_HTTPS_PORT:-443}"
    case "$HTTPS_PORT" in
        ''|*[!0-9]*)
            echo "ai-council-tls: AI_COUNCIL_UI_HTTPS_PORT must be a port number, got '$HTTPS_PORT'" >&2
            exit 1 ;;
    esac
    PORT_SUFFIX=":$HTTPS_PORT"
    [ "$HTTPS_PORT" = 443 ] && PORT_SUFFIX=""

    cat > "$OUT" <<EOF
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name _;
    ssl_certificate     $CERT;
    ssl_certificate_key $KEY;
    ssl_protocols TLSv1.2 TLSv1.3;
    include /etc/nginx/ai-council-server-common.conf;
}
EOF
    cat > "$REDIRECT" <<EOF
# Written by 50-ai-council-tls.sh: a browser's navigation over http:// goes to HTTPS.
if (\$http_upgrade_insecure_requests = "1") {
    return 307 https://\$host$PORT_SUFFIX\$request_uri;
}
EOF
    echo "ai-council-tls: HTTPS server enabled (cert+key found at $NGINX_DIR/tls); browser navigations over HTTP go to port $HTTPS_PORT"
else
    rm -f "$OUT" "$REDIRECT"
    echo "ai-council-tls: no cert/key at $NGINX_DIR/tls — HTTP only"
fi
