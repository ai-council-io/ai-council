"""What a build may add to ticketing-service: the trackers it reads beyond the open ones (ADR-230).

`TicketingExtension`'s own `adapters` is the open behaviour: it adds none. `main.build_servicer`
asks `ai_council_shared.extensions.load_extension` for the build's extension, and
`factory.adapters_with` joins what it registers to the open adapters.

What this does not do: replace an open adapter, or bring a tracker the shared list
(`ai_council_shared.ticket_providers`) does not name — `adapters_with` refuses both, and the
service does not start.
"""

from __future__ import annotations

from ticketing_service.factory import AdapterClass


class TicketingExtension:
    """The contract a build's extension keeps; built with no arguments."""

    def adapters(self) -> tuple[AdapterClass, ...]:
        """The adapter classes this build adds to the open ones."""
        return ()
