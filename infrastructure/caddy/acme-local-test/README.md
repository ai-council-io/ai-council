# Local ACME DNS-01 verification rig (T10.2)

Proves the production preview-TLS **`acme` mode** (ADR-036) really obtains a
**wildcard cert via the ACME DNS-01 protocol** — fully offline, no public
domain, no real Let's Encrypt. This is the one thing the `internal`-CA path
can't show (it skips the ACME exchange).

## What it exercises

```
caddy-acme-test  ──ACME (https://pebble:14000/dir)──▶  pebble     ask: *.preview.test
caddy-acme-test  ──RFC2136 TSIG UPDATE──────────────▶  bind9      write _acme-challenge TXT
pebble           ──DNS query (resolver=bind9)───────▶  bind9      read the TXT, validate
pebble           ──issue wildcard cert──────────────▶  caddy      *.preview.test (Pebble CA)
```

Only two things differ from production `acme` mode: the **issuer** is Pebble
(Let's Encrypt's official test server) instead of real Let's Encrypt, and the
**DNS provider** is `rfc2136`→BIND instead of `cloudflare`/`route53`. The
Caddy ACME client + DNS-01 challenge flow is identical.

## Run

```bash
./run.sh          # build + up + verify Caddy obtains *.preview.test
./run.sh down     # tear down (incl. volumes)
```

`run.sh` exits non-zero unless it sees `certificate obtained successfully`
for `*.preview.test` in Caddy's logs, then prints the issued cert's issuer
(a Pebble CA) + SAN.

## Pieces

| Service | Image | Role |
|---|---|---|
| `bind9` | `internetsystemsconsortium/bind9` | authoritative for `preview.test`, accepts TSIG RFC2136 dynamic updates |
| `pebble` | `ghcr.io/letsencrypt/pebble` | ACME test server; `-dnsserver bind9:53` so it validates DNS-01 against BIND |
| `caddy-acme-test` | built `Dockerfile.caddy-rfc2136` | Caddy + `caddy-dns/rfc2136`; requests the wildcard from Pebble |

All credentials here (TSIG secret, Pebble's CA) are throwaway test material.
`pebble.minica.pem` is extracted from the Pebble image by `run.sh`.

## Why not part of the main stack

It's a verification harness, not a runtime dependency. The production image
(`../Dockerfile`) ships `cloudflare`+`route53`, not `rfc2136`. Keeping the rig
separate keeps the prod image minimal and the trust boundary clean.
