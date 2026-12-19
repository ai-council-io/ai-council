"""The branch reaches the graph through the write path (ADR-061, B2.4.a).

A thin proxy can still get one thing wrong here, and it is the thing that
matters: dropping the branch silently. An entry that arrives without one is not
rejected — it is bound to the project's default branches, which is where entries
are visible today. So a lost branch does not fail loudly, it quietly publishes
work to the wrong place.

The route function is called directly: what is under test is the mapping from
request body to the gRPC message, not FastAPI's dependency wiring.
"""

from __future__ import annotations

import json
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.pattern_matching import normalize_pattern_for_match
from api_gateway.routes.knowledge import create_knowledge
from api_gateway.schemas.knowledge import KnowledgeAnchorIn, KnowledgeCreate, KnowledgeCreateAnchorIn
from api_gateway.writer_line import WriterLine
from pydantic import ValidationError

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "22222222-2222-2222-2222-222222222222"
REPO_B = "33333333-3333-3333-3333-333333333333"


def _request() -> MagicMock:
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.create_knowledge = AsyncMock(
        return_value=type("R", (), {"json_payload": json.dumps({"fqn": "k1"})})(),
    )
    pool.rag = AsyncMock()

    request = MagicMock()
    request.app.state.grpc_pool = pool
    request.state.user_id = "u-1"
    request.state.user_draft_mode = False
    # What `remember_writer_line` keeps when the caller states no line (BR-1.1).
    request.state.writer_line = WriterLine()
    return request


def _body(anchors: list[KnowledgeCreateAnchorIn] | None = None) -> KnowledgeCreate:
    # Every field spelled out: pyright does not read a positional default in
    # ``Field(...)`` as a default, which is why every construction of these
    # schemas in the suite is explicit.
    return KnowledgeCreate(
        type="note",
        title="t",
        content="c",
        format="markdown",
        upsert_by_title=False,
        anchors=anchors or [],
    )


async def _sent(request: MagicMock) -> Any:
    call = request.app.state.grpc_pool.graph.create_knowledge.await_args
    assert call is not None, "the route never reached graph-service"
    return call.args[0]


@pytest.mark.asyncio
class TestAnchorsOnTheWritePath:
    @pytest.mark.parametrize("path", ["README.md", "CHANGES.rst", "./docs/Release [v2].md"])
    async def test_a_file_path_reaches_graph_as_an_exact_binding(self, path: str) -> None:
        request = _request()
        body = KnowledgeCreate.model_validate({
            "title": "An opaque title",
            "content": "An opaque body",
            "anchors": [{"repo_id": REPO_A, "branch": "main", "path": path}],
            "affected_patterns": ["OtherEntity"],
        })

        await create_knowledge(request, PID, body)

        sent = await _sent(request)
        assert [(a.repo_id, a.branch) for a in sent.anchors] == [(REPO_A, "main")]
        existing, pattern = json.loads(sent.affected_patterns)
        assert existing == "OtherEntity"
        regex = normalize_pattern_for_match(pattern)
        assert regex is not None
        file_path = path.removeprefix("./")
        assert re.fullmatch(regex, f"{PID}::file/{file_path}")
        assert not re.fullmatch(regex, f"{PID}::file/other/{file_path}")
        assert not re.fullmatch(regex, f"{PID}::file/other::file/{file_path}")
        assert not re.fullmatch(regex, f"{PID}::file/{file_path}.bak")

    async def test_an_explicit_branch_travels(self) -> None:
        request = _request()

        await create_knowledge(
            request, PID,
            _body([KnowledgeCreateAnchorIn(repo_id=REPO_A, branch="feat/x", commit_sha="")]),
        )

        sent = await _sent(request)
        assert [(a.repo_id, a.branch) for a in sent.anchors] == [(REPO_A, "feat/x")]

    async def test_a_caller_that_says_nothing_sends_nothing(self) -> None:
        """Empty means "I know nothing about branches", and the server binds to
        the project defaults. Inventing a branch here would put the decision in
        the one place with the least information."""
        request = _request()

        await create_knowledge(request, PID, _body())

        sent = await _sent(request)
        assert list(sent.anchors) == []
        assert sent.affected_patterns == ""

    async def test_an_explicit_empty_pattern_list_stays_empty_without_file_paths(self) -> None:
        request = _request()
        body = KnowledgeCreate.model_validate({"title": "T", "content": "README.md", "affected_patterns": []})

        await create_knowledge(request, PID, body)

        assert (await _sent(request)).affected_patterns == "[]"

    async def test_a_multi_repo_entry_keeps_every_pair(self) -> None:
        """One agent turn edits several repositories, and the entry belongs to all
        of their branches (ADR-061 §1). Collapsing them to one would be wrong
        exactly where multi-repo stops being an edge case."""
        request = _request()

        await create_knowledge(
            request, PID,
            _body([
                KnowledgeCreateAnchorIn(repo_id=REPO_A, branch="feat/x", commit_sha=""),
                KnowledgeCreateAnchorIn(
                    repo_id=REPO_B, branch="feat/x", commit_sha="abc",
                ),
            ]),
        )

        sent = await _sent(request)
        assert [(a.repo_id, a.commit_sha) for a in sent.anchors] == [
            (REPO_A, ""), (REPO_B, "abc"),
        ]


class TestTheSchemaRefusesAnAmbiguousAnchor:
    @pytest.mark.parametrize("path", ["/README.md", "../README.md", "", "."])
    def test_a_path_must_name_a_project_relative_file(self, path: str) -> None:
        with pytest.raises(ValidationError, match="project-relative file"):
            KnowledgeCreateAnchorIn(repo_id=REPO_A, branch="main", commit_sha="", path=path)

    def test_a_branch_without_a_repository(self) -> None:
        """A branch name alone is not an identity: two repositories of one project
        routinely both call it `main`."""
        with pytest.raises(ValidationError):
            KnowledgeAnchorIn(repo_id="", branch="main", commit_sha="")

    def test_a_repository_without_a_branch(self) -> None:
        with pytest.raises(ValidationError):
            KnowledgeAnchorIn(repo_id=REPO_A, branch="", commit_sha="")
