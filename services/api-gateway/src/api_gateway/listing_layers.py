"""Which layers of the knowledge base a listing asks for, as the query states them — one value for the route.

Beyond what every reader is shown: machine drafts (``include_drafts``, AM-6.1), the caller's own Draft Mode drafts
(``only_my_drafts``, ADR-167), ticket history left out (``exclude_ticket_history``, CD-1), entries held because their
branch is not established (``include_held``, HK-D25) and only those whose writer's branch was not measured
(``only_line_unmeasured``, HK-D25 rule 8). The gateway forwards them as sent and decides nothing by them; a route
declares ``layers: Annotated[LayersAsked, Depends(layers_asked)] = EVERY_LAYER`` and the query names stay the ones
callers send.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LayersAsked:
    """The listing's layer flags, each as the query names it."""

    include_drafts: bool = False
    only_my_drafts: bool = False
    exclude_ticket_history: bool = False
    include_held: bool = False
    only_line_unmeasured: bool = False

    def request_fields(self) -> dict[str, bool]:
        """The flags as `ListKnowledgeRequest` names them: ``include_drafts`` is the provisional layer's."""
        return {
            "include_provisional": self.include_drafts, "only_my_drafts": self.only_my_drafts,
            "exclude_ticket_history": self.exclude_ticket_history, "include_held": self.include_held,
            "only_line_unmeasured": self.only_line_unmeasured,
        }


EVERY_LAYER = LayersAsked()


def layers_asked(
    include_drafts: bool = False, only_my_drafts: bool = False, exclude_ticket_history: bool = False,
    include_held: bool = False, only_line_unmeasured: bool = False,
) -> LayersAsked:
    """The query's layer flags as one value — the names the callers send are unchanged."""
    return LayersAsked(
        include_drafts=include_drafts, only_my_drafts=only_my_drafts, exclude_ticket_history=exclude_ticket_history,
        include_held=include_held, only_line_unmeasured=only_line_unmeasured,
    )
