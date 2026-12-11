"""What a build may add to forge-service: the user-scoped forges it routes beyond the open ones (ADR-230).

`ForgeExtension`'s own `user_scoped_forges` is the open behaviour: it adds none. `main.build_deps`
asks `ai_council_shared.extensions.load_extension` for the build's extension, and
`provider_table.table_with` joins what it registers to the open table. A forge brings its own
editions — adapter, OAuth dialect, Test connection probe and pasted-token check — so nothing else
has to be registered beside it.

What this does not do: replace an open forge, add a forge reached through App installations, or
bring a forge the shared list (`ai_council_shared.forge_providers`) does not name — `table_with`
refuses each, and the service does not start.
"""

from __future__ import annotations

from forge_service.user_scoped import UserScopedForge


class ForgeExtension:
    """The contract a build's extension keeps; built with no arguments."""

    def user_scoped_forges(self) -> tuple[UserScopedForge, ...]:
        """The user-scoped forges this build routes beyond the open ones."""
        return ()
