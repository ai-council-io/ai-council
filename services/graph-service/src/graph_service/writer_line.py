"""The writer's line on a knowledge write by an existing entry, and the refusal it can earn (BR-1.2).

Every RPC that addresses an existing entry by fqn calls :func:`refuse_unseen_write` with its
request before the domain touches anything: the request carries the writer's line in the
fields a read takes (`branch`, `repo_id`, `task_id`, `base`), and a writer may change only what a
reader on that line sees (`visibility.unseen_by_writer`). The refusal leaves as a status,
before any audit row or export.

The rule rides `settings.branch_scoped_reads` alone — branch visibility is one policy, for
readers and writers. Every road calls this function whatever the lever says, so the lever is
the one place the rule is switched; `test_every_write_by_an_existing_entry_carries_the_writers_line`
holds that.

A store by title is not refused: :func:`title_search` narrows its search to the writer's line
(BR-1.3), under the same lever. An edit is recorded on the writer's line (:func:`revision_line`,
BR-4.3). Not covered at all: the move (its anchors are the writer's
measured line, and it is the repair for an entry on another branch), import, and the provenance
and knowledge-tree follow-ups of the hook.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.config import settings
from graph_service.domain import visibility
from graph_service.domain.branches import BranchStore
from graph_service.domain.knowledge import write_scope
from graph_service.rpc_replies import _refuse


class CarriesWriterLine(Protocol):
    """A write request: the writer's line in the fields a read states it in, ``base`` included (ADR-233)."""

    @property
    def project_id(self) -> str: ...
    @property
    def branch(self) -> str: ...
    @property
    def repo_id(self) -> str: ...
    @property
    def task_id(self) -> str: ...
    @property
    def base(self) -> str: ...


def _rule_on() -> bool:
    return settings.branch_scoped_reads


def _line_of(request: CarriesWriterLine) -> visibility.WriterLine:
    """The writer's line as the request states it; "every branch" is INVALID_ARGUMENT — nobody writes from there."""
    try:
        return visibility.WriterLine(
            branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base,
        )
    except ValueError as exc:
        raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc


async def refuse_unseen_write(store: BranchStore, request: CarriesWriterLine, fqns: Sequence[str]) -> None:
    """Raise FAILED_PRECONDITION when the writer's line does not see one of ``fqns``.

    A writer naming every branch is INVALID_ARGUMENT: nobody writes from "every line".
    """
    if not _rule_on():
        return
    refusal = await write_scope.refusal_for_unseen(store, request.project_id, list(fqns), _line_of(request))
    _refuse(refusal)


def title_search(request: CarriesWriterLine, *, upsert_by_title: bool) -> bool | write_scope.SeenFrom:
    """How a store by title looks for its entry: among what the writer's line sees while the rule is on (BR-1.3).

    Off, the search spans the project, as every store did before the rule.
    """
    if not upsert_by_title or not _rule_on():
        return upsert_by_title
    return write_scope.SeenFrom(_line_of(request))


def revision_line(request: CarriesWriterLine) -> visibility.WriterLine | None:
    """The line an edit by an existing entry is recorded on (BR-4.3); none while the rule is off — then the edit
    changes the entry's head, as every edit did before branches.
    """
    return _line_of(request) if _rule_on() else None
