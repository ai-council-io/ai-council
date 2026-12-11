"""GitHub forge adapter (T1.4, ADR-024).

GitHub uses a fundamentally different auth model than GitLab: instead of
user-owned OAuth with rotating refresh tokens, a GitHub App mints
**installation access tokens** (IATs) that are scoped per-installation
and expire after ~1 hour.  The adapter therefore takes an
:class:`InstallationTokenProvider` rather than :class:`TokenProvider`;
everything else about the Adapter/Protocol seam stays the same.

Split across three modules so the transport layer can be exercised
independently of REST-level code:

* :mod:`forge_service.github.auth` — :class:`InstallationToken`
  dataclass, :class:`InstallationTokenProvider` Protocol, and
  :class:`GitHubAppAuth` httpx auth flow (stamps Bearer + GitHub's
  required headers, retries once on 401 via
  :meth:`InstallationTokenProvider.refresh_installation_token`).
* :mod:`forge_service.github.client` — :func:`build_github_client`
  factory and :func:`github_paginate` helper following the RFC 5988
  ``Link`` header (same format as GitLab).
* :mod:`forge_service.github.adapter` — :class:`GitHubAdapter`.
"""
from __future__ import annotations

from forge_service.github.adapter import GitHubAdapter
from forge_service.github.auth import (
    GitHubAppAuth,
    InstallationToken,
    InstallationTokenProvider,
)
from forge_service.github.client import build_github_client, github_paginate

__all__ = [
    "GitHubAdapter",
    "GitHubAppAuth",
    "InstallationToken",
    "InstallationTokenProvider",
    "build_github_client",
    "github_paginate",
]
