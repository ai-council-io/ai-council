"""Cross-service forge (git-hosting) constants.

Values here are consumed by MORE THAN ONE service and MUST NOT drift between them: the
GitHub API's public address and the host a GitHub link carries, which forge-service (a
repository link) and ticketing-service (an issues link) both read.

What one forge alone needs — the OAuth scopes it asks for, the grammar of its links — lives
with that forge in forge-service, not here (OC-4.3; ADR-230, amendment 2026-11-24).
"""

from __future__ import annotations

from urllib.parse import urlparse

#: The public GitHub REST API. A GitHub Enterprise Server answers under
#: ``https://<host>/api/v3`` instead; both are handled by :func:`github_web_host`.
GITHUB_API_BASE_URL = "https://api.github.com"


def github_web_host(api_base_url: str) -> str:
    """The host people see in a GitHub link, derived from the REST API base URL.

    ``https://api.github.com`` serves ``github.com`` — the host a repository's
    canonical URL, an issue link and a pasted repository link all carry. A GitHub
    Enterprise Server serves its API under ``https://<host>/api/v3`` from the SAME
    host, so nothing is stripped there.

    Shared because two services read a pasted GitHub link against the API they are
    configured with — forge-service (a repository link) and ticketing-service (an
    issues link) — and two derivations of one fact drift.

    Returns ``""`` when the base URL carries no host, so a caller comparing hosts
    refuses rather than matching everything.
    """
    host = (urlparse(api_base_url).hostname or "").lower()
    return host.removeprefix("api.") if host.startswith("api.") else host
