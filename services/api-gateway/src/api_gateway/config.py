from __future__ import annotations

import ipaddress
import secrets

from ai_council_shared.config import BaseServiceSettings
from limits import parse
from pydantic import ValidationInfo, field_validator


def _generate_jwt_secret() -> str:
    """Generate a cryptographically secure 32-byte secret.

    Used as default when AI_COUNCIL_JWT_SECRET is not set.
    WARNING: auto-generated secrets change on restart, invalidating all tokens.
    Set AI_COUNCIL_JWT_SECRET in production for persistence.
    """
    return secrets.token_urlsafe(32)


def proxy_networks(spec: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """The networks a comma-separated ``spec`` of CIDRs names; ``ValueError`` on one that is not a network."""
    return tuple(ipaddress.ip_network(part.strip(), strict=False) for part in spec.split(",") if part.strip())


class Settings(BaseServiceSettings):
    """API Gateway configuration."""

    service_name: str = "api-gateway"
    http_port: int = 8000

    # Kill-switch for hook-driven incremental re-analysis (``AI_COUNCIL_
    # AUTO_REANALYSIS_ENABLED``). It covers both roads the convention-system
    # hooks take into analysis: the ``finish-analysis`` hook's end-of-turn batch
    # (``POST /analysis`` with ``changed_files``) and the ``reanalyze`` hook's
    # per-file ``POST /projects/{id}/reanalyze-file``. When this is ``false`` the SERVER
    # ignores both (the hooks still fire and get their 202 "ignored", but nothing
    # runs) — so deployments switch auto-reanalysis off without users editing
    # their locally-installed hooks. Manual/UI full analyses (no
    # ``changed_files``) are unaffected.
    #
    # DEFAULTED OFF: the batch since 2026-06-20 (per-turn churn/load); the
    # per-file road since the owner's decision of 2026-10-30 — it re-reads the
    # stand's own copy of the file, not the edit on the developer's machine, and
    # drops every inbound edge of the file. See the "auto-reanalysis temporarily
    # disabled" knowledge entry.
    auto_reanalysis_enabled: bool = False

    # JWT — must be at least 32 bytes for HS256 (RFC 7518 §3.2)
    jwt_secret: str = _generate_jwt_secret()
    jwt_algorithm: str = "HS256"
    jwt_expiration_minutes: int = 10

    # Refresh tokens
    refresh_token_ttl_days: int = 7

    # Preview-URL auth-gate cookie domain (T10.3).  When set (production
    # with a shared parent domain like ``.council.example``), the
    # access-token cookie is scoped so cross-subdomain preview navigations
    # (``*.preview.council.example``) carry it.  Empty (local-dev default)
    # → cookie scoped to the gateway host only; preview auth gate degrades
    # to «authenticated requests only from the same host», which doesn't
    # span ``localhost`` ↔ ``preview.localhost``.  The T10.3 closing
    # notes carry the deployment recipes.
    preview_cookie_domain: str = ""

    # Mark auth cookies (refresh + preview access) ``Secure`` (T10.2).
    # Default False for local dev over plain HTTP. MUST be True wherever
    # the gateway / preview is served over HTTPS — set it together with
    # the Caddy preview TLS mode (``AI_COUNCIL_PREVIEW_TLS_MODE`` =
    # internal/acme).  A Secure cookie is never sent over plain HTTP, so
    # flipping this on without HTTPS silently breaks login; flipping
    # HTTPS on without this leaks the cookie over any HTTP downgrade.
    # Note: ``localhost`` is a browser "secure context" even over HTTP,
    # so the gate works locally with this False — only real HTTPS
    # deployments need it True.
    cookie_secure: bool = False

    # Refresh-token replay-aware idempotency window (ADR-028).  When a raw
    # token is rotated, the response is cached under ``rt_idempotency:{H}``
    # for this many seconds.  Re-using the old raw token within the window
    # returns the cached response instead of triggering reuse-detection,
    # which would otherwise log out a legitimate user whose request was
    # retried after a network glitch / frozen tab / OS resume.  Reuse
    # beyond this window is still treated as a theft signal.
    refresh_idempotency_grace_seconds: int = 60

    # Redis (for refresh token storage)
    redis_url: str = "redis://localhost:6379/1"

    # Rate limiting
    rate_limit_per_minute: int = 60
    # Per-SESSION bound on /auth/refresh (ADR-028 backlog "ADR-031").
    # A correct client rotates once per ~70% of token lifetime, so 20/minute
    # leaves enormous headroom for retries and multi-tab while capping a
    # runaway tab at 20 rpm instead of the 10 000 rpm observed on 2026-08-10.
    refresh_rate_limit: str = "20/minute"
    # Password sign-in (OC-6.11), checked before state-service hashes anything: failed attempts
    # for one e-mail from one client address — a sign-in that succeeds does not count — and every
    # attempt from one address. Both sit above what the release smoke does from one address.
    login_failure_rate_limit: str = "10/minute"
    login_rate_limit: str = "60/minute"
    # Peers whose ``X-Real-IP`` names the client: the UI's nginx, which overwrites that header.
    # ``X-Forwarded-For`` is never read. A peer inside these networks that reaches the gateway
    # port directly can name any address; the release binds that port to loopback.
    trusted_proxy_networks: str = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

    # gRPC addresses of internal services
    state_service_host: str = "state-service:50054"
    orchestrator_host: str = "orchestrator:50055"
    rag_service_host: str = "rag-service:50056"
    parser_service_host: str = "parser-service:50051"
    graph_service_host: str = "graph-service:50052"
    vector_service_host: str = "vector-service:50053"

    # Telemetry service gRPC
    telemetry_service_host: str = "telemetry-service:50058"

    # task-workspace-service gRPC (T-WD-007, ADR-034) — Council-side
    # intelligence layer over per-task git diff.  Backs the
    # ``GET /tasks/{id}/diff`` and ``GET /tasks/{id}/diff/enrichment``
    # thin proxies.
    task_workspace_service_host: str = "task-workspace-service:50059"

    # Forge service gRPC (T1.5.f, ADR-024) — git forge integration
    forge_service_host: str = "forge-service:50059"

    review_service_host: str = "review-service:50064"

    # Ticketing service gRPC (ADR-056) — Redmine ticket-source integration
    ticketing_service_host: str = "ticketing-service:50063"

    # Authz service gRPC (ADR-041) — RBAC + multi-tenancy authorization.
    authz_service_host: str = "authz-service:50061"

    # TTL of the per-(user, company) effective-permission cache (ADR-041 §3.7).
    # Fail-closed: once a cached set expires, a fresh fetch is required — if
    # authz is unreachable then, the check denies (no stale-grace).
    authz_cache_ttl_seconds: int = 30

    # Default tenant (ADR-041, phase 1.5). SAME deterministic UUID as authz/state —
    # used for login auto-enroll of users that have no company membership yet.
    default_company_id: str = "00000000-0000-0000-0000-000000000001"

    # Agent-gateway internal port (P6.5, T6.10.f, ADR-025).  Used by the
    # workspace WebSocket handler to subscribe to ``StreamPromptEvents``
    # for in-flight RunPrompt turns.  Cluster-private; not exposed to the
    # outside network — same trust boundary as orchestrator.
    agent_gateway_host: str = "agent-gateway:50101"

    # UI base URL — used when building redirect targets for OAuth callbacks.
    # The callback lands at api-gateway, which 302s back into the SPA; the
    # SPA needs an absolute URL so it works in same-origin and split-origin
    # deployments.  Empty means "same origin" (relative redirect).
    ui_base_url: str = ""

    # T-VMU — internal URL of the agent bundle manifest served by the UI
    # nginx alongside the wheels.  api-gateway fetches it server-side
    # (short-TTL cached) to compute "latest" for the Developer VMs UI's
    # current-vs-latest badge.  Internal docker service name by default;
    # override for split-deploy topologies.
    agent_manifest_url: str = "http://ui/agent/manifest.json"

    # Analysis worker HTTP (analysis source connections and probes).
    analysis_worker_url: str = "analysis-worker:8007"

    #: Read-only, and by service name: the admin system-health page proxies this
    #: (`routes/system_health.py`). It is the ONE upstream whose unavailability
    #: must not become an error page — see that route for why.
    prometheus_url: str = "http://prometheus:9090"

    # Circuit breaker
    circuit_breaker_threshold: int = 5
    circuit_breaker_timeout: float = 30.0

    # CORS
    cors_origins: list[str] = ["*"]

    # T10.4.d dev-server preview composition.  Used by
    # ``GET /tasks/{id}/dev-server`` to build the ``preview_url`` field
    # the UI opens.  Defaults match T10.1 Caddyfile + orchestrator
    # config; production deployments override both to the wildcard
    # domain wired to T10.2's cert.
    preview_domain: str = "preview.localhost"
    preview_scheme: str = "http"
    # Port appended to the preview URL. Empty in production (Caddy fronts the
    # wildcard domain on 80/443). Local-dev compose sets this to Caddy's
    # published HTTP port (8081) so the UI iframe + "open" link reach Caddy
    # instead of the UI on :80.
    preview_port: str = ""

    @field_validator("login_failure_rate_limit", "login_rate_limit", "trusted_proxy_networks", mode="before")
    @classmethod
    def _empty_means_the_default(cls, value: object, info: ValidationInfo) -> object:
        """Compose passes these as ``${VAR:-}``: a variable unset in ``.env`` arrives empty."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return cls.model_fields[str(info.field_name)].default
        return value

    @field_validator("login_failure_rate_limit", "login_rate_limit")
    @classmethod
    def _a_limit_parses(cls, value: str) -> str:
        parse(value)
        return value

    @field_validator("trusted_proxy_networks")
    @classmethod
    def _the_networks_parse(cls, value: str) -> str:
        proxy_networks(value)
        return value


settings = Settings()
