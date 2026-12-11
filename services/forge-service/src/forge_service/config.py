from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Forge-service configuration (T1.2, ADR-024).

    Ports align with the service-ports table in ``CLAUDE.md`` / MEMORY.md:
    gRPC on 50059, HTTP health on 8009.  OAuth-client credentials and the
    application-side encryption key land here in T1.3 / T1.5; for skeleton
    we expose only the transport + state-service endpoint so main.py has
    enough to boot.
    """

    service_name: str = "forge-service"
    grpc_port: int = 50059
    http_port: int = 8009

    # state-service is the source of truth for encrypted OAuth tokens and
    # OAuth state nonces (tables created in T1.1).  Resolver populated in
    # T1.3 when the first adapter needs to refresh tokens.
    state_service_host: str = "localhost"
    state_service_port: int = 50054

    # Fernet keys for symmetric token encryption (T1.5.a, ADR-024 §3).
    # First entry = primary (encrypts new tokens).  Additional entries
    # are legacy keys used only for decryption during rotation.  Parsed
    # from ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` as a JSON list (pydantic-
    # settings default for ``list[str]``).  Default empty list means the
    # feature is effectively disabled until an operator provisions keys;
    # production impls (T1.5.c/d) will fail loudly if they try to use
    # ``TokenCipher`` without configured keys.
    token_encryption_keys: list[str] = []

    # The OAuth callback URL is NOT configured here.  The api-gateway is the
    # single source of truth for the deployment's public origin (it already
    # holds ``ui_base_url`` to build the OAuth success redirect and the M4
    # credentials GET), so it derives the ``redirect_uri`` and passes the
    # SAME value to forge-service on both the start and callback RPCs.  A
    # second encoding here (a localhost-defaulting template) was a prod
    # footgun and has been removed.

    # --- GitHub App (T1.5.e.iii, ADR-024 §2) ---
    #
    # GitHub App (not OAuth App) registered at https://github.com/settings/apps.
    # ``app_id`` is the numeric ID; ``private_key_pem`` is the RSA PEM.
    # Operators supply the PEM either:
    #   * inline via ``AI_COUNCIL_GITHUB_APP_PRIVATE_KEY_PEM`` (multi-line
    #     value supported by pydantic-settings when wrapped in quotes), or
    #   * by file path via ``AI_COUNCIL_GITHUB_APP_PRIVATE_KEY_PATH``.
    # Factory resolves one or the other at load time.  ``base_url`` is
    # ``https://api.github.com`` for github.com or
    # ``https://github.example.com/api/v3`` for GHES.
    github_app_id: str = ""
    github_app_private_key_pem: str = ""
    github_app_private_key_path: str = ""
    github_api_base_url: str = "https://api.github.com"

    # No slug setting: GitHub names the App's slug and page itself (`GET /app`),
    # and the install link is that page (flow_provider._github_app_page).


settings = Settings()
