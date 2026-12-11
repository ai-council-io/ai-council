#!/bin/sh
# ============================================================================
# AI Council — preview Caddy entrypoint (T10.2)
# ============================================================================
# Renders /etc/caddy/Caddyfile from Caddyfile.template based on the TLS
# mode, then execs Caddy. Keeping the mode logic here (vs Caddyfile
# conditionals, which Caddy does not support) lets one image serve all
# three modes from env alone — no rebuild to switch.
#
# Env:
#   AI_COUNCIL_PREVIEW_TLS_MODE   off | internal | acme        (default off)
#   AI_COUNCIL_PREVIEW_DOMAIN     wildcard base (default preview.localhost)
#   AI_COUNCIL_PREVIEW_DNS_PROVIDER  cloudflare | route53    (acme; default cloudflare)
#   AI_COUNCIL_ACME_EMAIL         ACME account email                (acme; optional)
#   AI_COUNCIL_ACME_CA            ACME directory URL (e.g. LE staging) (optional)
#   CLOUDFLARE_API_TOKEN          Cloudflare DNS token   (acme + provider=cloudflare)
#   AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_REGION (acme + provider=route53)
# ----------------------------------------------------------------------------
set -eu

MODE="${AI_COUNCIL_PREVIEW_TLS_MODE:-off}"
DOMAIN="${AI_COUNCIL_PREVIEW_DOMAIN:-preview.localhost}"
PROVIDER="${AI_COUNCIL_PREVIEW_DNS_PROVIDER:-cloudflare}"
TEMPLATE="/etc/caddy/Caddyfile.template"
RENDERED="/etc/caddy/Caddyfile"

case "$MODE" in
	off)
		GLOBAL_AUTO_HTTPS="auto_https off"
		SITE_ADDR="http://*.${DOMAIN}:80"
		TLS_DIRECTIVE=""
		;;
	internal)
		# Caddy local CA. Real HTTPS on :443, but an UNTRUSTED cert —
		# good for curl-verifying the TLS path, not for the T10.5 iframe.
		GLOBAL_AUTO_HTTPS=""
		SITE_ADDR="*.${DOMAIN}"
		TLS_DIRECTIVE="tls internal"
		;;
	acme)
		# Let's Encrypt DNS-01 wildcard. Guard against the classic
		# misconfig: a wildcard cert for *.localhost is impossible
		# (Let's Encrypt won't issue for a non-public name).
		case "$DOMAIN" in
			*localhost|*.local|"")
				echo "FATAL: AI_COUNCIL_PREVIEW_TLS_MODE=acme needs a real public" \
				     "domain in AI_COUNCIL_PREVIEW_DOMAIN (got '${DOMAIN}')." \
				     "Let's Encrypt cannot issue a wildcard for localhost/.local." >&2
				exit 1
				;;
		esac

		# Build the per-provider DNS-01 directive. Tokens are read by Caddy
		# from the container env at runtime (NOT baked into the file).
		case "$PROVIDER" in
			cloudflare)
				if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then
					echo "FATAL: provider=cloudflare needs CLOUDFLARE_API_TOKEN." >&2
					exit 1
				fi
				DNS_LINE="dns cloudflare {env.CLOUDFLARE_API_TOKEN}"
				;;
			route53)
				if [ -z "${AWS_ACCESS_KEY_ID:-}" ] || [ -z "${AWS_SECRET_ACCESS_KEY:-}" ]; then
					echo "FATAL: provider=route53 needs AWS_ACCESS_KEY_ID + AWS_SECRET_ACCESS_KEY." >&2
					exit 1
				fi
				DNS_LINE="dns route53"
				;;
			*)
				echo "FATAL: unknown AI_COUNCIL_PREVIEW_DNS_PROVIDER='${PROVIDER}'" \
				     "(supported: cloudflare, route53)." >&2
				exit 1
				;;
		esac

		# Optional ACME CA override (e.g. Let's Encrypt staging during
		# first bring-up to avoid burning prod rate limits).
		ACME_CA_LINE=""
		if [ -n "${AI_COUNCIL_ACME_CA:-}" ]; then
			ACME_CA_LINE="
		acme_ca ${AI_COUNCIL_ACME_CA}"
		fi

		# Optional account email (expiry notifications).
		TLS_HEAD="tls"
		if [ -n "${AI_COUNCIL_ACME_EMAIL:-}" ]; then
			TLS_HEAD="tls ${AI_COUNCIL_ACME_EMAIL}"
		fi

		GLOBAL_AUTO_HTTPS=""
		SITE_ADDR="*.${DOMAIN}"
		TLS_DIRECTIVE="${TLS_HEAD} {
		${DNS_LINE}${ACME_CA_LINE}
	}"
		;;
	*)
		echo "FATAL: AI_COUNCIL_PREVIEW_TLS_MODE='${MODE}' invalid (off|internal|acme)." >&2
		exit 1
		;;
esac

export GLOBAL_AUTO_HTTPS SITE_ADDR TLS_DIRECTIVE
# Replace ONLY our three placeholders; leave every Caddy ``{...}`` /
# ``{env.X}`` placeholder untouched.
envsubst '${GLOBAL_AUTO_HTTPS} ${SITE_ADDR} ${TLS_DIRECTIVE}' < "$TEMPLATE" > "$RENDERED"

echo "[ai-council-caddy] TLS mode=${MODE} domain=${DOMAIN}$( [ "$MODE" = acme ] && echo " provider=${PROVIDER}" )"

# No args → run the proxy with the rendered config (the normal path /
# compose default). Explicit args (e.g. ``caddy list-modules`` for
# diagnostics, ``caddy validate``) are honoured verbatim — the render
# above still ran, so the rendered Caddyfile is available to them.
if [ "$#" -eq 0 ]; then
	set -- caddy run --config "$RENDERED" --adapter caddyfile
fi

# Fail fast + loud on a malformed render before starting the proxy.
case "$*" in
	*"caddy run"*) caddy validate --config "$RENDERED" --adapter caddyfile ;;
esac

exec "$@"
