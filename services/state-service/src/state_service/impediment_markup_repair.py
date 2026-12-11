"""Impediment reports whose fields still carry the markup of the call that wrote them (ADR-144).

## What this does NOT do

It never lets a value written inside a field overwrite a column the report already fills. A value
that cannot land — the column holds something else, there is no such column (`project` among them:
the tool resolves a project NAME to an id before it writes, and repeating that resolution here
would be a second copy of it), or the value does not fit — is set aside: listed in the audit row as
`discarded`, as written, while the field is cut at the glue point all the same. That is the owner's
decision (2026-09-23): the pass used to leave such a report "for a person", and a person never
came. Nothing is left now. A field that fitted its column before the repair fits it after: the
markup taken out is always longer than the blank line that joins a kept paragraph back, and a
column never held more than it allows.

It does not treat everything that looks like markup as a glued call. A close quoted in Markdown code
is a quotation, and so are words that run on from the markup with no blank line in front of them —
prose quoting a call. A field's unclosed value runs to the end of the text, paragraphs and all: a
report's fields are prose over paragraphs and are never appended to, unlike a knowledge body.

## The one value that wins over its column

`reported_by`, and the reason is the gateway's. An empty `reported_by` is never stored: the gateway
fills it with the authenticated principal, and "the agent's own words win when it supplies them"
(`_speaker`, api-gateway `routes/agent_impediment_reports.py`). A glued `reported_by` is exactly
those words, which the call failed to deliver as the parameter, so it replaces the principal — the
precedence the gateway would have applied. Nothing is lost by it: the audit row written with the
repair holds the report as it was. What this cannot tell apart: an agent that ALSO passed
`reported_by` properly, so two names of its own compete and the glued one wins. Not observed — on
production both rows with a glued `reported_by` held the principal (2026-09-23, compared by hash,
no values read).

## Why at startup, in state-service

The rows are production's and a customer's, where nobody can log in to fix them, and state-service
owns them. The write path refuses new glued calls since ADR-135, so the population only shrinks: a
start with nothing to repair reads one indexed scan and writes nothing.

## What production held, 2026-09-23 (read-only SQL)

    SELECT count(*) FROM agent_impediment_report
    WHERE could_not LIKE '%</could_not>%' OR worked_around LIKE '%</worked_around>%'   -> 6 of 17

The verdicts were measured, not derived: `plan_report_repair` itself was run over all 17 rows
(read-only, verdicts printed, no values) — 6 repair, 11 are untouched. In the six, every glued
parameter lands on an empty column and the two glued `reported_by` replace the principal; the one
that also QUOTES `</knowledge>` in its author's own words keeps the quote, because the cut happens
only at the glue point. Three untouched reports carry placeholders (`<project>`, `<session-dir>`,
`<pid>`, `<id>`) and no closing tag, so they never become candidates. Production writes through
the pre-ADR-135 path until the release, so these numbers are a floor, not a total.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ai_council_shared.tool_arguments import own_closing_tail, split_glued_call
from sqlalchemy import String

from state_service.models import AgentImpedimentReport

#: Columns that are the report's identity or its resolved project, not words an agent typed.
_NOT_TYPED = frozenset({"id", "project_id"})

#: Each text column the agent fills, with the most characters it holds (None: unbounded). Read off
#: the model, so a column added later is repaired without anyone remembering this pass exists.
_LIMITS: dict[str, int | None] = {
    column.name: column.type.length
    for column in AgentImpedimentReport.__table__.columns
    if isinstance(column.type, String) and column.name not in _NOT_TYPED
}
REPAIRABLE_FIELDS: tuple[str, ...] = tuple(_LIMITS)

#: The column the gateway never leaves empty — see the module docstring.
_FILLED_BY_THE_GATEWAY = "reported_by"

REPAIR_REASON = (
    "ADR-144: a field carried the markup of the tool call that wrote the report; removed at "
    "startup. Parameters written inside it filled their empty columns; where one disagreed with "
    "its column, did not fit it, or had no column, the column won and the value is listed under "
    "`discarded`"
)


@dataclass(frozen=True)
class ReportRepair:
    report_id: str
    before: dict[str, str]
    after: dict[str, str]
    #: Parameters written inside a field that were NOT applied, each as written.
    discarded: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ImpedimentRepairOutcome:
    repaired: tuple[ReportRepair, ...]


def plan_report_repair(row: Mapping[str, str | None]) -> ReportRepair | None:
    """What one report becomes; None when none of its markup is the call's."""
    report_id = str(row.get("id") or "")
    before = {field: str(row.get(field) or "") for field in REPAIRABLE_FIELDS}
    after = dict(before)
    discarded: list[tuple[str, str]] = []
    for field in REPAIRABLE_FIELDS:
        text = after[field]
        if "</" not in text:
            continue
        cut = own_closing_tail(field, text)
        if cut is not None:
            after[field] = text[:cut]
            continue
        call = split_glued_call(field, text)
        if call is None or (call.rest and not call.rest_after_blank_line):
            # No glue — or words that run on from the markup: prose quoting a call.
            continue
        # Never longer than what the column already held: see the module docstring.
        after[field] = "\n\n".join(part for part in (call.own, call.rest) if part)
        for name, value in call.parameters:
            if _lands(name, value, after):
                after[name] = value
            else:
                discarded.append((name, value))
    if after == before:
        return None
    return ReportRepair(report_id, before=before, after=after, discarded=tuple(discarded))


def _lands(name: str, value: str, after: dict[str, str]) -> bool:
    """Whether ``name`` written inside a field may take its column — else it is set aside."""
    if name not in _LIMITS:
        return False
    limit = _LIMITS[name]
    if limit is not None and len(value) > limit:
        return False
    current = after[name]
    return not current.strip() or current == value or name == _FILLED_BY_THE_GATEWAY
