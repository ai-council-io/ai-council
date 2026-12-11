"""Response shape for the admin agent-impediments panel.

Declared as pydantic models rather than a bare dict because this route sits behind
a `response_model`, and a `response_model` is a FILTER: a key it does not name is
dropped silently, with no error and no failing test. This repository has lost five
fields to that hop; the convention it produced asks every new field to be declared
at every hop to the reader, and these two models are this feature's hop.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class AgentImpedimentView(BaseModel):
    """One thing an agent could not do — observed by the runner, or said by the agent.

    Two producers share this shape, and `reported_by` is what tells them apart. An
    OBSERVATION has empty reported words and a non-empty `refused_tools`: the runner
    saw a tool asked for and denied, and nobody wrote a sentence. A REPORT has the
    words and usually no tool name: the agent said what it could not do, why the
    workaround happened, and what would have unblocked it.

    They are carried together on purpose — an operator asking "what could the agents
    not do?" has one question, not two — and they must never be RENDERED alike. An
    observation is a machine's note that something was reached for; a report is a
    claim a model typed, unverified, and the screen has to say which it is holding.
    """

    job: str = Field(description='"ticket_distill" or "document_ingest".')
    source_id: str = Field(description="The binding whose sweep produced this run.")
    subject: str = Field(
        description="The ticket subject or document name the run was working on.",
    )
    refused_tools: list[str] = Field(
        description="Tool names the agent asked for and was denied, first seen first.",
    )
    started_at_seconds: int = Field(
        description=(
            "Unix seconds, or 0 when the row carries no time. Epoch seconds rather "
            "than a rendered string, matching the other journal surfaces — the screen "
            "owns the formatting, and 0 renders as absent rather than as 1970."
        ),
    )
    reported_by: str = Field(
        default="",
        description=(
            "Who says so — a job name, a task id, or the authenticated caller when "
            "the agent named nobody. EMPTY means nobody said anything: the row is a "
            "runner observation, not an agent's account. This field is the "
            "discriminator between the two producers, so a reader that drops it "
            "cannot tell a sentence a model wrote from a fact a machine measured."
        ),
    )
    could_not: str = Field(
        default="", description="The agent's own words for what it could not do.",
    )
    worked_around: str = Field(
        default="",
        description=(
            "What it did instead. The expensive half, and the half no observation "
            "can ever carry."
        ),
    )
    would_unblock: str = Field(
        default="", description="What would have let it do the thing properly.",
    )
    report_id: str = Field(
        default="",
        description=(
            "The stored report's id, EMPTY on a runner observation. It is what a "
            "dismissal addresses, so the emptiness is also the screen's answer to "
            "'can this row be taken off the page?' — an observation is recomputed "
            "from a journal on every read and would come straight back."
        ),
    )


class AgentImpedimentsReport(BaseModel):
    """What unattended host jobs could not do, and how much was looked at.

    `runs_examined` is not decoration. An empty `impediments` list means two entirely
    different things — every recent run got what it asked for, or no job has run at
    all — and a health panel that renders them identically is reporting health it
    never measured. With the denominator beside it, "0 of 128" and "0 of 0" are
    different sentences on the screen.
    """

    impediments: list[AgentImpedimentView]
    runs_examined: int = Field(
        description="Runs inspected across both ingest journals to build this list.",
    )
    examined_since_seconds: int = Field(
        description=(
            "Unix seconds of the OLDEST run in that examined population, or 0 when no "
            "examined run carried a time. The horizon `runs_examined` covers: without "
            "it the count reads as a claim about all of history, and the runs that "
            "predate the measurement are exactly the ones nobody looked at. A fact "
            "about the listing rather than a row, which is why no per-row field can "
            "carry it and nothing here can derive it."
        ),
    )


class DismissImpedimentResponse(BaseModel):
    """Whether a report was actually there to remove.

    The doer's own answer rather than the caller's assumption: state-service says
    whether a row existed, and that verdict travels instead of being inferred from
    the call not raising. `false` is a fact — the page was already tidy — not an
    error, so the screen can stop showing the row either way without claiming it did
    something it did not.
    """

    dismissed: bool = Field(
        description="True when a report was removed, False when none carried that id.",
    )
