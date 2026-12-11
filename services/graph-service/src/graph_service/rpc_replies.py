"""How a graph-service RPC answers: the JSON reply, and a domain refusal raised as the status that
names who fixes it (ADR-148, ADR-128). Shared by every RPC mixin; not a method of one area.
"""

from __future__ import annotations

from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.json_payload import json_payload


def _json_resp(data: object) -> DomainJsonResponse:
    """Wrap a dict/list as a DomainJsonResponse."""
    return DomainJsonResponse(json_payload=json_payload(data))


def _refuse_absent(result: object, what: str) -> None:
    """A read whose domain answered ``not_found`` is refused with NOT_FOUND, naming the address.

    Until 2026-10-14 `get_knowledge` and `get_convention` answered an absent address with status OK
    and `{"error": ...}`; the gateway's read helper hands a payload back as a 200, so every reader
    that branches on status — the host worker's ground check, `stage_knowledge_review_evidence`, a
    sweep by HTTP code — took it for a found entry with no body. The fqn is the one the lookup
    used (qualified), so a reader can tell a wrong project from a wrong entry.
    """
    if isinstance(result, dict) and result.get("not_found"):
        raise GRPCError(GRPCStatus.NOT_FOUND, f"{what}: {result.get('fqn', '')}")


#: The marker a knowledge or convention domain refusal carries, and the status that tells its caller
#: who fixes it. First match wins, so a refusal carrying two markers is read by the stronger one.
#:
#: - ``not_found`` — a wrong address: NOT_FOUND;
#: - ``forbidden`` — somebody else's draft: PERMISSION_DENIED, with the sentence naming whose;
#: - ``already_exists`` — the name or number is held by another entry: ALREADY_EXISTS;
#: - ``conflict`` / ``race`` — the entry changed between the caller's read and this write (a stale
#:   compare-and-set, or found by the probe and gone by the write): ABORTED, read again and redo;
#: - ``precondition`` — the entry is in a state that refuses this call (deleted, not a draft):
#:   FAILED_PRECONDITION;
#: - ``invalid`` — what the call sends would leave the entry malformed (a defect without its status,
#:   severity or component tag): INVALID_ARGUMENT, the writer fixes the input.
_REFUSAL_STATUS: tuple[tuple[str, GRPCStatus], ...] = (
    ("not_found", GRPCStatus.NOT_FOUND),
    ("forbidden", GRPCStatus.PERMISSION_DENIED),
    ("already_exists", GRPCStatus.ALREADY_EXISTS),
    ("conflict", GRPCStatus.ABORTED),
    ("race", GRPCStatus.ABORTED),
    ("precondition", GRPCStatus.FAILED_PRECONDITION),
    ("invalid", GRPCStatus.INVALID_ARGUMENT),
)


def _refuse(result: object) -> None:
    """Raise the status a domain refusal names — BEFORE any audit row, export or event.

    A knowledge or convention write that refused used to answer status OK with ``{"error": ...}``;
    the gateway hands a payload back as a 200, so a UI mutation toasted "deleted" for an entry it
    had not deleted, and the provenance hook logged success for an address that did not exist (the
    convention "a refusal travels as a status, never as a receipt in a success body"). The sentence
    is the domain's own; the address is added when the sentence does not already carry it.

    An ``error`` with no marker is not guessed at: it is an unclassified refusal, raised as INTERNAL
    so it is loud. `test_every_domain_refusal_names_who_fixes_it` keeps that population at zero.
    """
    if not isinstance(result, dict) or not result.get("error"):
        return
    sentence = str(result["error"])
    fqn = str(result.get("fqn") or "")
    message = sentence if not fqn or fqn in sentence else f"{sentence}: {fqn}"
    for marker, status in _REFUSAL_STATUS:
        if result.get(marker):
            raise GRPCError(status, message)
    raise GRPCError(GRPCStatus.INTERNAL, f"unclassified refusal: {message}")


def _refuse_without_project(project_id: str, rpc: str) -> None:
    """A creating RPC refuses an empty project_id before anything reaches the store.

    What it would make belongs to no project, and every reader asks by project: 21 weekly telemetry
    reports sat under project_id "" for five months where no page, hook or search could reach them
    (measured 2026-09-22). An empty id is what a lost variable looks like, so it is the caller's to
    fix — INVALID_ARGUMENT, never a default. Held by
    ``tests/unit/test_graph_service/test_nothing_is_created_outside_a_project.py``, which finds the
    creating handlers itself.
    """
    if not project_id:
        raise GRPCError(
            GRPCStatus.INVALID_ARGUMENT,
            f"{rpc}: project_id is required — what this creates would belong to no project, and "
            "every reader asks by project",
        )
