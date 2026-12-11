"""Every ``TicketRecord`` the sweep writes carries every field, or says why not (ADR-056, ADR-173).

``UpsertTicketRecord`` REPLACES the whole row. A writer that builds a record without a field
writes that field's default over what was stored — and the defect has happened field by field:
the fingerprint and the graph FQN wiped by a distillation stamp (hence the re-supply in
``advance_ticket_distill``), and on 2026-09-28 the reading version was added to the record with
four writers in this module, each able to drop it and send the ticket back to be read again.

So the population is DERIVED from both sides: the fields from the proto message, the writers
from the module's own source (every ``TicketRecord(...)`` call, and the attributes set on it
afterwards in the same function). A writer that leaves a field out must name it here, with the
reason — a decision, not an oversight. A field added to the message later fails every writer
that does not carry it, until each one decides.

What it cannot see: a writer outside ``orchestrator_service.activities.ticket_source_poll`` (the
module named below is the only one that builds a ``TicketRecord`` today — the first test holds
that), and a field set to the WRONG value.
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path

from ai_council_proto.ai_council.state.v1 import TicketRecord
from orchestrator_service.activities import ticket_source_poll

#: writer -> {field it leaves at the default: why that is right}.
DELIBERATELY_UNSET: dict[str, dict[str, str]] = {
    "_project": {
        "distill_error": "a body written now has not been distilled, so nothing has failed yet",
        "knowledge_fqn": "a changed body is distilled again; its note is named when it is",
        "last_distilled_at": "the body written now has never been distilled",
    },
    "advance_ticket_distill": {
        "distill_error": "a distillation that succeeded clears the last one's error",
    },
    "_rearm_shared_distill_notes": {
        "knowledge_fqn": "cleared on purpose: the reconcile would re-assert the shared note",
        "last_distilled_at": "the note it pointed at is another ticket's",
    },
}


def _writers() -> dict[str, set[str]]:
    """``function -> fields it sets`` for every ``TicketRecord(...)`` built in the module."""
    source = Path(inspect.getsourcefile(ticket_source_poll) or "").read_text()
    tree = ast.parse(source)
    out: dict[str, set[str]] = {}
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(func):
            if not (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "TicketRecord"
            ):
                continue
            (target,) = node.targets
            assert isinstance(target, ast.Name), f"{func.name}: build the record into a name"
            fields = {kw.arg for kw in node.value.keywords if kw.arg}
            fields |= {
                assign.targets[0].attr for assign in ast.walk(func)
                if isinstance(assign, ast.Assign)
                and isinstance(assign.targets[0], ast.Attribute)
                and isinstance(assign.targets[0].value, ast.Name)
                and assign.targets[0].value.id == target.id
            }
            assert func.name not in out, f"{func.name} builds two records — name them apart"
            out[func.name] = fields
    return out


def test_the_writers_are_found_where_they_are() -> None:
    # The instrument's own control: a walk that found nothing would pass everything.
    assert set(_writers()) == {
        "_project", "_advance_updated_on_watermark", "_rearm_shared_distill_notes",
        "advance_ticket_distill",
    }
    for path in Path(inspect.getsourcefile(ticket_source_poll) or "").parents[1].rglob("*.py"):
        if path.name != "ticket_source_poll.py" or path.parent.name != "activities":
            assert "TicketRecord(" not in path.read_text(), (
                f"{path} builds a TicketRecord — bring it under this gate"
            )


def test_every_writer_carries_every_field_or_says_why_not() -> None:
    fields = {f.name for f in dataclasses.fields(TicketRecord)}
    for writer, sets in _writers().items():
        unset = DELIBERATELY_UNSET.get(writer, {})
        missing = fields - sets - set(unset)
        assert not missing, (
            f"{writer} writes a TicketRecord without {sorted(missing)} — UpsertTicketRecord "
            "replaces the whole row, so each is written as its default over what was stored. "
            "Carry it, or name it in DELIBERATELY_UNSET with the reason"
        )
        stale = set(unset) & sets
        assert not stale, f"{writer} now sets {sorted(stale)}: drop it from DELIBERATELY_UNSET"
        for field, reason in unset.items():
            assert field in fields, f"{writer}: {field} is not a TicketRecord field"
            assert len(reason.split()) >= 5, f"{writer}.{field}: say why, not just that"
