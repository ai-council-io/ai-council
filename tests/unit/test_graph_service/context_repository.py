"""A repository double for `graph_service.domain.context.get_context_for_path`, answering by QUERY.

Not by call order: a double fed a list of answers in the order the producer happened to ask
breaks with a bare `StopIteration` the day the producer asks one query more, and names nothing.
ADR-186 was that day — the path resolution moved to `file_scope` and asked differently. This one
answers each query the producer is known to ask, and refuses any other by name, so a producer
that grows a query fails here with the query in the message.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from unittest.mock import AsyncMock

from graph_service.domain import claim_delivery, context, conventions, file_scope
from graph_service.domain.knowledge import queries as knowledge_queries


def context_repository(
    project_id: str,
    *,
    path: str = "",
    stored: str = "",
    file_fqn: str = "",
    modules: Sequence[str] = (),
    contents: Sequence[str] = (),
    bound_rules: Sequence[dict[str, Any]] = (),
    path_rules: Sequence[dict[str, Any]] = (),
    knowledge_rows: Sequence[dict[str, Any]] = (),
    arch: Sequence[dict[str, Any]] = (),
    smells: Sequence[dict[str, Any]] = (),
    findings: Sequence[dict[str, Any]] = (),
    cochange: Sequence[dict[str, Any]] = (),
) -> AsyncMock:
    """The repository of one project holding, when ``file_fqn`` is given, one file at ``path``.

    ``bound_rules`` are rows as `conventions._PARENT_CHAIN_CYPHER` projects them — each names the
    entity it reached in ``at``. ``contents`` are what the file and its modules define.
    No entry carries a review mark here (KC-2.8 reads them on a real graph).
    """
    stored = stored or path

    def resolve(cypher: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        """As the two resolution queries answer: by a stored spelling, or by the FQN's suffix."""
        if not file_fqn:
            return []
        return [
            {"path": want["path"], "layer": project_id, "fqn": file_fqn, "stored": stored,
             "modules": list(modules)}
            for want in params["wanted"]
            if (
                stored in want["spellings"] if cypher == file_scope.PATH_FILES_CYPHER
                else file_fqn.endswith(want["suffix"])
            )
        ]

    answers: dict[str, list[dict[str, Any]]] = {
        conventions._PARENT_CHAIN_CYPHER: list(bound_rules),
        conventions.PATH_CONVENTIONS_CYPHER: list(path_rules),
        file_scope.CONTENTS_CYPHER: [{"fqns": [*modules, file_fqn, *contents]}] if file_fqn else [],
        context.ARCH_GROUP_BY_FQN_CYPHER: list(arch),
        context.SMELLS_BY_PATH_CYPHER: list(smells),
        context.EXTERNAL_FINDINGS_BY_PATH_CYPHER: list(findings),
        knowledge_queries.KNOWLEDGE_FOR_ENTITIES_CYPHER: list(knowledge_rows),
        context.COCHANGE_BY_FILE_CYPHER: list(cochange),
        claim_delivery.ANY_POSITION_CYPHER: [],
        # No entry here was distilled from a ticket (R-KR-47).
        claim_delivery.HISTORY_CYPHER: [],
        claim_delivery.UNCOMMITTED_CYPHER: [],
        # No entry here was written from a branch nobody measured (HK-D25 rule 8).
        claim_delivery.LINE_UNMEASURED_CYPHER: [],
    }

    async def query(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher in (file_scope.PATH_FILES_CYPHER, file_scope.PATH_SUFFIX_FILES_CYPHER):
            return resolve(cypher, params)
        assert cypher in answers, f"get_context_for_path asked a query this double does not know: {cypher[:160]}"
        return answers[cypher]

    repo = AsyncMock()
    repo.query = AsyncMock(side_effect=query)
    return repo
