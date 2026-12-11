"""Where a GitHub issue stands, in this adapter's status vocabulary (ADR-173).

One table for both places GitHub says why an issue was closed: the issue's own
``state_reason`` in the REST answer (``completed``) and a closing event's ``stateReason`` in
the GraphQL timeline (``COMPLETED``). Two tables would name one status two ways, and the
journal line "status: Open -> Closed as not planned" would disagree with the status the
ticket itself carries.

Each entry is ``(status_id, status, tracker_lifecycle)``. The ids are this adapter's, stable
across sweeps, so a binding's status mapping (ADR-112) can still name one — an operator who
reads "closed without a reason" as rejected on their repository says so there.
"""

from __future__ import annotations

OPEN = (1, "Open", "open")
CLOSED_AS = {
    "completed": (2, "Closed", "done"),
    "not_planned": (3, "Closed as not planned", "rejected"),
    "duplicate": (4, "Closed as duplicate", "rejected"),
}
#: Closed with no reason given (issues closed before GitHub recorded one): the tracker says
#: only "closed", so the lifecycle stays silent rather than guessing "done".
CLOSED_UNSAID = (5, "Closed", "")


def standing(state: str, reason: str | None) -> tuple[int, str, str]:
    """``(status_id, status, tracker_lifecycle)`` for GitHub's ``state`` and closing reason,
    in either spelling GitHub uses (``closed``/``CLOSED``, ``not_planned``/``NOT_PLANNED``)."""
    if state.lower() != "closed":
        return OPEN
    return CLOSED_AS.get((reason or "").lower(), CLOSED_UNSAID)
