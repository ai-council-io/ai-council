"""Response shapes of the admin forge-provider routes (ADR-172)."""
from __future__ import annotations

from pydantic import BaseModel


class AppInstallationView(BaseModel):
    """One installation of the GitHub App, in GitHub's words, beside Council's record of it.

    Every field of the forge ``AppInstallation`` message, one for one — a test derives the pair
    from the message, so a field forge-service adds cannot be dropped here unnoticed.
    """

    installation_id: str
    account_login: str
    account_type: str
    repository_selection: str
    html_url: str
    #: Epoch seconds; ``None`` when GitHub named no time — not the epoch.
    installed_at: int | None
    recorded: bool
    #: ``None`` when not recorded.
    recorded_for_user_id: str | None
    #: ``None`` when not recorded, or when the user could not be named.
    recorded_for_email: str | None
    suspended: bool


class AppInstallationList(BaseModel):
    installations: list[AppInstallationView]
    #: False when GitHub holds more installations than one read takes.
    complete: bool
