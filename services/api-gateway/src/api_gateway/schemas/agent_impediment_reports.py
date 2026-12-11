"""Request and response shape for an agent reporting its own impediment.

The WRITE half of the impediments feature. The read (`agent_impediments.py`) is
platform-admin only because it is an operator's view of the whole deployment;
this one is deliberately open to any authenticated caller, because the population
it must reach is "every agent that got stuck", and an agent stuck badly enough to
be worth hearing from is exactly the one least likely to hold an admin token.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ReportImpedimentRequest(BaseModel):
    """What an agent says it could not do.

    Every field is optional with an empty default, which is a decision rather
    than laziness. A report is only ever written because an agent chose to write
    it, so a blank field means "the agent did not say", which is itself readable.
    Requiring any of them would reject the report of an agent too stuck to
    describe its situation — the one case the whole feature exists for.

    No field carries a length bound either, for the same reason: state-service
    fits a value longer than its column to that column with a visible mark, and
    a bound here would refuse at the first hop the report the store keeps.
    """

    reported_by: str = Field(
        default="",
        description="Who is speaking — a job name or a session id.",
    )
    project_id: str = Field(
        default="",
        description=(
            "The project it was working in, when it knows one. Empty is legal: "
            "being unable to resolve the project is itself worth reporting."
        ),
    )
    subject: str = Field(
        default="",
        description="What it was working on, in its own words.",
    )
    could_not: str = Field(
        default="", description='"I could not …" — the agent\'s words, not a category.',
    )
    worked_around: str = Field(
        default="",
        description=(
            "What it did instead. The workaround is the expensive part and the "
            "reason this half exists at all."
        ),
    )
    would_unblock: str = Field(
        default="", description="What would have unblocked it — the actionable sentence.",
    )


class ReportImpedimentResponse(BaseModel):
    """The stored report's id, echoed back.

    An id the agent can quote in its own transcript beats an `ok`: it turns "I
    complained" into something a reader can go and find.
    """

    id: str = Field(description="Identifier of the stored report.")
