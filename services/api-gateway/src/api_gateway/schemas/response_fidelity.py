"""Response shape for the admin response-fidelity panel.

Every key the route returns is declared here. That is not boilerplate on this
surface in particular: the thing being reported IS keys silently dropped by a
`response_model`, so a schema that omitted one would demonstrate the defect it
exists to report.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class RouteFidelityView(BaseModel):
    """One watched route, as observed by THIS process since it started.

    `observed` is the denominator and must be read before `dropped_responses`.
    Zero observed means the route has not been called, so nothing is known about
    it — the page renders an em dash there, never `0`, because a zero in that
    cell would be the healthiest-looking value on the page for exactly the routes
    nobody has measured.
    """

    path: str = Field(description="Route path as FastAPI registered it.")
    declared_fields: int = Field(
        description="How many field names the route's response_model declares.",
    )
    observed: int = Field(
        description=(
            "Dict responses inspected on this route. 0 means UNMEASURED — the "
            "route was not called, not that it is faithful."
        ),
    )
    dropped_responses: int = Field(
        description=(
            "Of those, how many carried at least one key the model discards. "
            "Meaningful only when observed > 0."
        ),
    )
    dropped_keys: list[str] = Field(
        default_factory=list,
        description="Every key ever dropped here, so the reader can decide per key.",
    )
    deliberate_keys: list[str] = Field(
        default_factory=list,
        description=(
            "Keys this route drops BY DECISION, and has actually been seen to "
            "drop. They are excluded from dropped_responses — otherwise a "
            "permanent, correct omission would sit in the same column as a real "
            "loss — but named here, so the decision is readable and an entry that "
            "never appears is visibly stale."
        ),
    )


class ResponseFidelityReport(BaseModel):
    """What the runtime field-loss detector has actually seen.

    The counts are this PROCESS's, since it started. A reader who does not know
    that will read a small number as light traffic rather than as a young
    process, so `since_process_start` is not decoration — it is the frame the
    numbers are quoted in.
    """

    routes_watched: int = Field(
        description=(
            "Routes wrapped at startup: async handlers carrying a response_model. "
            "NOT the population that can report — see routes_observable."
        ),
    )
    routes_observable: int = Field(
        description=(
            "Of the watched routes, how many return a dict and so CAN ever report "
            "a drop. The rest return a pydantic model, which the detector cannot "
            "inspect — they are watched and unwatchable at once. This is the honest "
            "denominator for coverage; routes_watched would count rows that can "
            "never answer. Measured 2026-09-01: 67 of 127."
        ),
    )
    routes_observed: int = Field(
        description="Of those, how many have been called at least once.",
    )
    routes_with_drops: int = Field(
        description="Of the observed ones, how many have dropped a key.",
    )
    responses_observed: int = Field(
        description=(
            "Total dict responses inspected. 0 means the panel below says NOTHING "
            "about fidelity — it is the empty-denominator case."
        ),
    )
    since_process_start: bool = Field(
        default=True,
        description=(
            "Always true, and stated rather than implied: the registry is "
            "in-process and a restart resets it. Never a lifetime total."
        ),
    )
    routes: list[RouteFidelityView] = Field(
        default_factory=list,
        description="Worst first, then by path. Only routes actually observed.",
    )
