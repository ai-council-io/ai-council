"""The GitHub App's installations beside Council's record of them (ADR-172).

What this does NOT do: record anything. An installation GitHub knows and Council does not is
recorded the way every installation is — its owner presses Install in Council, GitHub opens that
installation's settings, and Save brings them back through the Setup URL with a ``state`` naming
them (measured 2026-09-28: ``setup_action=update`` carries it). A button here that attached an
installation to whoever pressed it would skip GitHub's own check that the person may administer
the account the App is installed on.

Why the read exists: GitHub returns a person to Council after an install only through the App's
Setup URL. On 2026-09-28 the App was installed while that URL was missing — installation
165778124 was in ``GET /app/installations`` and no ``/callback`` ever reached Council — and
nothing anywhere said so. This is the one place that compares the two lists.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import AppInstallation
from ai_council_proto.ai_council.state.v1 import (
    FindForgeInstallationsRequest,
    GetUserRequest,
    GetUserResponse,
    ListForgeInstallationsResponse,
)

from forge_service.connection_test import GitHubAppInstallations

logger = logging.getLogger(__name__)

#: Installation ids per ``FindForgeInstallations`` call — under state-service's own cap
#: (``FIND_FORGE_INSTALLATIONS_MAX``), so a large App asks in slices instead of being refused.
FIND_SLICE = 500


class InstallationListing(Protocol):
    """Reads the App's installations from GitHub; ``None`` when the App is not configured."""

    async def list_github_installations(self) -> GitHubAppInstallations | None: ...


class InstallationLedger(Protocol):
    """The two state-service reads the join needs."""

    async def find_forge_installations(
        self, request: FindForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse: ...

    async def get_user(self, request: GetUserRequest) -> GetUserResponse: ...


@dataclass(frozen=True, slots=True)
class AppInstallations:
    """Where the servicer reads the App's installations: GitHub's list and Council's record."""

    listing: InstallationListing
    ledger: InstallationLedger


async def mark_recorded(
    listing: GitHubAppInstallations, ledger: InstallationLedger,
) -> list[AppInstallation]:
    """Each installation GitHub listed, marked with whether Council recorded it and for whom.

    A failure to read the ledger propagates: "not recorded" read off a ledger that did not
    answer would be a false mark on every row. A user that cannot be NAMED costs only the email —
    the record itself was read.
    """
    ids = [i.installation_id for i in listing.installations]
    recorded: dict[str, str] = {}
    for start in range(0, len(ids), FIND_SLICE):
        resp = await ledger.find_forge_installations(
            FindForgeInstallationsRequest(
                provider="github", installation_ids=ids[start:start + FIND_SLICE],
            ),
        )
        recorded.update({row.installation_id: row.user_id for row in resp.installations})
    emails = {user_id: await _email_of(ledger, user_id) for user_id in sorted(set(recorded.values()))}
    return [
        AppInstallation(
            installation_id=i.installation_id,
            account_login=i.account_login,
            account_type=i.account_type,
            repository_selection=i.repository_selection,
            html_url=i.html_url,
            installed_at=Timestamp(seconds=i.installed_at),
            recorded=i.installation_id in recorded,
            recorded_for_user_id=recorded.get(i.installation_id, ""),
            recorded_for_email=emails.get(recorded.get(i.installation_id, ""), ""),
            suspended=i.suspended,
        )
        for i in listing.installations
    ]


async def _email_of(ledger: InstallationLedger, user_id: str) -> str:
    try:
        resp = await ledger.get_user(GetUserRequest(id=user_id))
    except (grpclib.GRPCError, OSError, TimeoutError, RuntimeError):
        logger.warning(
            "Could not name user %s who recorded a GitHub App installation; "
            "the installation is shown as recorded without an email",
            user_id, exc_info=True,
        )
        return ""
    return resp.user.email if resp.user is not None else ""
