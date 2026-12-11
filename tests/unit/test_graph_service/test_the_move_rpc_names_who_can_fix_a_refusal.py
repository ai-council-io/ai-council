"""`MoveKnowledge` over gRPC: every refusal carries the status that names its fixer (ADR-116).

A refusal that falls through as UNKNOWN reaches the author as "internal server error" — the
one reading that invites a retry that cannot succeed (convention
`a-caller-fault-grpc-status-never-falls-through-to-500`). So each reason the domain can raise
must map to its own status, and the population of reasons is DERIVED from the domain module
rather than listed here: a list in this file would be written by the author who forgot the
new reason in the servicer.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import KnowledgeAnchor, MoveKnowledgeRequest
from graph_service.domain.knowledge import lifecycle as knowledge_lifecycle
from graph_service.servicer import GraphServiceImpl
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import GRPCError

from tests.knowledge_modules import knowledge_namespace

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
FQN = f"{PID}::knowledge/note/misfiled"
CALLER = "aaaaaaaa-0000-0000-0000-000000000001"

_EXPECTED = {
    knowledge_lifecycle.MOVE_REFUSED_NOT_FOUND: GRPCStatus.NOT_FOUND,
    knowledge_lifecycle.MOVE_REFUSED_DELETED: GRPCStatus.FAILED_PRECONDITION,
    knowledge_lifecycle.MOVE_REFUSED_NOT_AUTHOR: GRPCStatus.PERMISSION_DENIED,
    knowledge_lifecycle.MOVE_REFUSED_NO_TARGET: GRPCStatus.INVALID_ARGUMENT,
    # HK-D25: a line chosen for an entry that offers none — the caller fixes it by moving it another way.
    knowledge_lifecycle.MOVE_REFUSED_NOT_HELD: GRPCStatus.FAILED_PRECONDITION,
    # A line the entry does not offer: the caller picks one of the lines the refusal names.
    knowledge_lifecycle.MOVE_REFUSED_LINE_NOT_OFFERED: GRPCStatus.INVALID_ARGUMENT,
}


def _reasons() -> list[str]:
    reasons = [
        value for name, value in knowledge_namespace().items()
        if name.startswith("MOVE_REFUSED_") and isinstance(value, str)
    ]
    assert reasons, "no MOVE_REFUSED_* constants found — the derivation is looking at nothing"
    return reasons


def _servicer() -> tuple[GraphServiceImpl, Any]:
    repo = MagicMock()
    repo.query = AsyncMock(return_value=[])
    servicer = GraphServiceImpl(repository=repo)
    audit = AsyncMock()
    servicer._audit = audit  # noqa: SLF001 — the audit seam is what this test observes
    servicer._apoc_export = AsyncMock()  # noqa: SLF001
    return servicer, audit


def _request() -> MoveKnowledgeRequest:
    return MoveKnowledgeRequest(
        project_id=PID, fqn=FQN,
        anchors=[KnowledgeAnchor(repo_id=REPO, branch="PROJ-10831", commit_sha="")],
        caller_user_id=CALLER, caller_may_move_any=True,
    )


def test_every_refusal_the_domain_can_raise_has_a_status_here() -> None:
    """The derived half: a reason added to the domain and not to this table fails here,
    naming it, instead of reaching an author as an internal error."""
    assert sorted(_reasons()) == sorted(_EXPECTED)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", _reasons())
async def test_a_refusal_arrives_with_its_status_and_its_own_words(
    reason: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refuse(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise knowledge_lifecycle.KnowledgeMoveRefused(reason, f"the domain's sentence for {reason}")

    monkeypatch.setattr(knowledge_lifecycle, "move_knowledge", refuse)
    servicer, audit = _servicer()

    with pytest.raises(GRPCError) as raised:
        await servicer.move_knowledge(_request())

    assert raised.value.status == _EXPECTED[reason]
    assert raised.value.message == f"the domain's sentence for {reason}"
    audit.emit.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_request_reaches_the_domain_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """Five fields, and the admin flag is the one a silent default would invert."""
    seen: dict[str, Any] = {}

    async def record(_repo: Any, project_id: str, fqn: str, ask: Any) -> dict[str, Any]:  # noqa: ANN401
        seen.update(project_id=project_id, fqn=fqn, **vars(ask))
        return {"fqn": fqn, "moved": True, "anchored_before": ["PROJ-10853"],
                "anchored_branches": ["PROJ-10831"]}

    monkeypatch.setattr(knowledge_lifecycle, "move_knowledge", record)
    servicer, _audit = _servicer()

    await servicer.move_knowledge(_request())

    assert seen["project_id"] == PID
    assert seen["fqn"] == FQN
    assert seen["caller_user_id"] == CALLER
    assert seen["caller_may_move_any"] is True
    [anchor] = seen["anchors"]
    assert (anchor.repo_id, anchor.branch, anchor.commit_sha) == (REPO, "PROJ-10831", "")


@pytest.mark.asyncio
async def test_a_move_is_audited_with_where_it_went(monkeypatch: pytest.MonkeyPatch) -> None:
    async def moved(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"fqn": FQN, "moved": True, "anchored_before": ["PROJ-10853"],
                "anchored_branches": ["PROJ-10831"]}

    monkeypatch.setattr(knowledge_lifecycle, "move_knowledge", moved)
    servicer, audit = _servicer()

    await servicer.move_knowledge(_request())

    audit.emit.assert_awaited_once()
    call = audit.emit.await_args.kwargs
    assert call["action"] == "move"
    assert call["actor_id"] == CALLER
    assert call["payload_before"] == {"branches": ["PROJ-10853"]}
    assert call["payload_after"] == {"branches": ["PROJ-10831"]}


@pytest.mark.asyncio
async def test_a_move_that_changed_nothing_is_not_audited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the test above: an audit row per call, moved or not, would make the
    journal claim moves that never happened."""
    async def unchanged(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"fqn": FQN, "moved": False, "unchanged": True,
                "anchored_before": ["PROJ-10831"], "anchored_branches": ["PROJ-10831"]}

    monkeypatch.setattr(knowledge_lifecycle, "move_knowledge", unchanged)
    servicer, audit = _servicer()

    await servicer.move_knowledge(_request())

    audit.emit.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_chosen_line_reaches_the_domain_and_its_lifted_hold_is_audited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HK-D25: the line an agent chose for a held entry is the field the domain judges, so it must arrive; a hold the
    choice lifted is a change of the entry even when the branches read the same, so it leaves an audit row."""
    seen: dict[str, Any] = {}

    async def chosen(_repo: Any, _pid: str, _fqn: str, ask: Any) -> dict[str, Any]:  # noqa: ANN401
        seen["chosen_line"] = ask.chosen_line
        return {"fqn": FQN, "moved": False, "anchored_before": ["PROJ-10831"],
                "anchored_branches": ["PROJ-10831"], "hold_released": True}

    monkeypatch.setattr(knowledge_lifecycle, "move_knowledge", chosen)
    servicer, audit = _servicer()
    request = _request()
    request.chosen_line = "PROJ-10831"

    await servicer.move_knowledge(request)

    assert seen["chosen_line"] == "PROJ-10831"
    call = audit.emit.await_args.kwargs
    assert call["payload_before"] == {"branches": ["PROJ-10831"], "held": True}
    assert call["payload_after"] == {"branches": ["PROJ-10831"], "held": False, "chosen_line": "PROJ-10831"}
