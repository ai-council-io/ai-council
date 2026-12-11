"""Single source of truth for the forge OAuth ``redirect_uri`` (ADR-024).

The OAuth ``redirect_uri`` MUST be byte-for-byte identical at three points:

* the ``/{provider}/start`` authorize redirect (forge-service builds the
  authorize URL from it),
* the ``/{provider}/callback`` token exchange (GitLab requires the token
  request's ``redirect_uri`` to match the authorize one), and
* the M4 credentials GET, which shows the user the exact URL to register in
  their GitLab OAuth application.

Deriving it in one place kills the previous second encoding of the public
origin (forge-service's localhost-defaulting ``OAUTH_REDIRECT_URI_TEMPLATE``,
now removed). The api-gateway is the single owner of the deployment's public
origin via ``settings.ui_base_url`` — the same value the OAuth success
redirect uses — because in every supported topology the UI and api-gateway
share a public origin behind the same reverse proxy. The callback PATH lives
on api-gateway. An empty ``ui_base_url`` (same-origin dev) yields a relative
path, which the same-origin reverse proxy resolves correctly.
"""
from __future__ import annotations

from api_gateway.config import settings


def forge_redirect_uri(provider: str) -> str:
    """Deployment callback URL for ``provider``, derived from ``ui_base_url``."""
    base = settings.ui_base_url.rstrip("/")
    return f"{base}/api/v1/auth/forge/{provider}/callback"
