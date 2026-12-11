"""The forges one build of forge-service routes, under this deployment's settings (ADR-230).

Which edition of a user-scoped forge answers at an instance is decided by the settings; which
forges there are at all is decided by the build (`provider_table.ForgeTable`). Every reader that
reaches a user's own forge needs both, so they travel together: the factory, the flow provider
and the pasted-token connector each hold one `ForgeBuild`, built once in `bootstrap`.
"""

from __future__ import annotations

from dataclasses import dataclass

from forge_service.config import Settings
from forge_service.provider_table import ForgeTable
from forge_service.user_scoped import ForgeInstance


@dataclass(frozen=True, slots=True)
class ForgeBuild:
    """This deployment's settings and the forges this build routes."""

    settings: Settings
    forges: ForgeTable

    def user_forge_at(self, provider: str, instance_url: str) -> ForgeInstance:
        """The user-scoped forge ``provider`` at ``instance_url``: the edition that answers there
        and its addresses. Raises ``KeyError`` for a forge this build does not route — the
        servicer refuses those before any reader is reached."""
        return self.forges.user_scoped[provider].at(self.settings, instance_url)
