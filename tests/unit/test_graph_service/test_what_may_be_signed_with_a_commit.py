"""Which fingerprints may be signed with a commit — the rule of `domain.described_commit` (KR-66).

The database here is a double, so these tests hold the rule's branches and nothing the database
decides: that a node written after the record is left out of the answer is the statement's own
``WHERE``, pinned on a real Neo4j by
``tests/integration/test_a_verdict_is_signed_with_the_commit_the_graph_describes_neo4j.py``.

The double spells each row from the ``RETURN`` of the statement it was handed, so a column the
product stops returning fails here instead of being supplied by the fixture.
"""

from __future__ import annotations

import re
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.graph.v1 import DescribedCommit, RecordDescribedCommitsRequest
from graph_service.described_commit_rpcs import DescribedCommitRpcs
from graph_service.domain import claims, described_commit
from graph_service.domain.claims import UNKNOWN_FINGERPRINT, CodeCheck
from graph_service.repository import Neo4jRepository
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

PROJECT = "proj-1"
MAIN = {"fqn": "proj-1::branch/repo-1/main", "is_base": True}
FEATURE = {"fqn": "proj-1::branch/repo-1/feature", "is_base": False}
P, P2 = "commit-p", "commit-p2"
F, G = "python_function/m.f", "python_function/m.g"
RECORDED_AT = "2026-11-23T10:00:00.000Z"
BEFORE, AFTER = "2026-11-23T09:59:59.000Z", "2026-11-23T10:00:01.000Z"


def _columns(cypher: str) -> list[str]:
    return re.findall(r"\bAS (\w+)", cypher.split("RETURN")[-1])


class _Graph:
    """Neo4j for the rule's two reads: the line's record, and the nodes not written after it."""

    def __init__(
        self, *, described: tuple[str | None, str | None] | None = None,
        nodes: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        self.described = described
        self.nodes = nodes or {}
        self.asked: list[str] = []
        self.statements: list[list[str]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher is described_commit.DESCRIBED_CYPHER:
            self.asked.append(params["line"])
            return [] if self.described is None else [dict(zip(_columns(cypher), self.described, strict=True))]
        assert cypher is described_commit.NOT_REWRITTEN_CYPHER, "a statement this double does not hold"
        self.statements.append(list(params["fqns"]))
        return [
            dict(zip(_columns(cypher), (fqn, self.nodes[fqn][0]), strict=True))
            for fqn in params["fqns"]
            if fqn in self.nodes and self.nodes[fqn][1] <= params["described_at"]
        ]


def _repo(graph: _Graph) -> Neo4jRepository:
    return cast("Neo4jRepository", graph)


def _node(identity: str) -> str:
    return f"{PROJECT}::{identity}"


async def _not_vouched(graph: _Graph, line: dict[str, Any], commit: str, read: dict[str, str | None]) -> set[str]:
    return set(await described_commit.not_vouched(_repo(graph), PROJECT, line, commit, read))


class TestALineTheRuleDoesNotJudge:
    async def test_a_line_with_an_overlay_is_signed_as_before_and_nothing_is_read(self) -> None:
        graph = _Graph(described=(P2, RECORDED_AT))

        assert await _not_vouched(graph, FEATURE, P, {F: "fp-f"}) == set()
        assert graph.asked == []

    async def test_with_nothing_to_sign_nothing_is_read(self) -> None:
        graph = _Graph(described=(P2, RECORDED_AT))

        assert await _not_vouched(graph, MAIN, P, {F: None, G: UNKNOWN_FINGERPRINT}) == set()
        assert graph.asked == []

    async def test_a_base_line_nobody_described_is_signed_on_its_tip(self) -> None:
        """No record is not "never compared": every check of such a project would stand pending."""
        graph = _Graph(described=(None, None), nodes={_node(F): ("fp-f", AFTER)})

        assert await _not_vouched(graph, MAIN, P, {F: "fp-f"}) == set()
        assert graph.statements == []

    async def test_a_base_line_the_graph_does_not_hold_is_signed_as_before(self) -> None:
        graph = _Graph(described=None)

        assert await _not_vouched(graph, MAIN, P, {F: "fp-f"}) == set()
        assert graph.asked == [MAIN["fqn"]]


class TestABaseLineWithARecord:
    async def test_described_at_another_commit_it_vouches_for_nothing_measured(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f", BEFORE)})

        assert await _not_vouched(graph, MAIN, P2, {F: "fp-f", G: None}) == {F}
        assert graph.statements == [], "the nodes are not read: no node can be P2's while the graph describes P"

    async def test_a_node_written_after_the_record_is_not_vouched_for(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f", AFTER), _node(G): ("fp-g", BEFORE)})

        assert await _not_vouched(graph, MAIN, P, {F: "fp-f", G: "fp-g"}) == {F}

    async def test_a_fingerprint_other_than_the_one_the_signer_read_is_not_vouched_for(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f-of-p", BEFORE)})

        assert await _not_vouched(graph, MAIN, P, {F: "fp-f-read-off-something-else"}) == {F}

    async def test_a_node_the_graph_no_longer_holds_is_not_vouched_for(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT))

        assert await _not_vouched(graph, MAIN, P, {F: "fp-f"}) == {F}

    async def test_a_node_written_before_the_record_is_vouched_for_at_the_described_commit(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f", BEFORE), _node(G): ("fp-g", RECORDED_AT)})

        assert await _not_vouched(graph, MAIN, P, {F: "fp-f", G: "fp-g"}) == set()
        assert graph.statements == [[_node(F), _node(G)]]

    async def test_the_nodes_are_read_in_statements_of_the_size_the_symbol_read_uses(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(described_commit, "NODES_STATEMENT_FQNS", 2)
        identities = [f"python_function/m.f{n}" for n in range(5)]
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(i): ("fp", BEFORE) for i in identities})

        assert await _not_vouched(graph, MAIN, P, dict.fromkeys(identities, "fp")) == set()
        assert [len(statement) for statement in graph.statements] == [2, 2, 1]

    def test_the_statement_size_is_the_symbol_reads_own(self) -> None:
        assert described_commit.NODES_STATEMENT_FQNS is claims.NODES_STATEMENT_FQNS


class TestWhatTheSignersAreHanded:
    async def test_a_withheld_fingerprint_is_spelled_not_compared_and_the_rest_is_as_read(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f", AFTER), _node(G): ("fp-g", BEFORE)})
        unmeasured = "python_function/m.h"

        signed = await described_commit.signable(
            _repo(graph), PROJECT, MAIN, P, {F: "fp-f", G: "fp-g", unmeasured: None},
        )

        assert signed == {F: UNKNOWN_FINGERPRINT, G: "fp-g", unmeasured: None}

    async def test_fingerprints_grouped_by_entry_take_one_judgement(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f", AFTER), _node(G): ("fp-g", BEFORE)})

        signed = await described_commit.signable_by_entry(
            _repo(graph), PROJECT, MAIN, P, {"entry-1": {F: "fp-f", G: "fp-g"}, "entry-2": {F: "fp-f"}},
        )

        assert signed == {"entry-1": {F: UNKNOWN_FINGERPRINT, G: "fp-g"}, "entry-2": {F: UNKNOWN_FINGERPRINT}}
        assert len(graph.asked) == 1

    async def test_a_check_is_judged_at_its_own_commit(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f", BEFORE)})
        check = CodeCheck(commit=P2, fingerprints={F: "fp-f"}, unresolved_names=("m.gone",))

        signed = await described_commit.signable_check(_repo(graph), PROJECT, MAIN, check)

        assert signed == CodeCheck(commit=P2, fingerprints={F: UNKNOWN_FINGERPRINT}, unresolved_names=("m.gone",))

    async def test_a_check_the_graph_vouches_for_comes_back_itself(self) -> None:
        graph = _Graph(described=(P, RECORDED_AT), nodes={_node(F): ("fp-f", BEFORE)})
        check = CodeCheck(commit=P, fingerprints={F: "fp-f"})

        assert await described_commit.signable_check(_repo(graph), PROJECT, MAIN, check) is check


def test_the_node_is_judged_by_the_fingerprint_expression_the_signer_read_it_by() -> None:
    """The rule compares what it reads with what the signer read: two expressions would be two
    fingerprints of one node."""
    (expression,) = re.findall(r"(coalesce\([^)]*\)) AS fingerprint", claims.NODES_CYPHER)

    assert f"{expression} AS fingerprint" in described_commit.NOT_REWRITTEN_CYPHER


class _BaseLines:
    """Neo4j for `described_commit.RECORD_CYPHER`: the base lines the graph holds, by repository."""

    def __init__(self, *repo_ids: str) -> None:
        self.repo_ids = set(repo_ids)
        self.described: dict[str, str] = {}
        self.projects: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        assert cypher is described_commit.RECORD_CYPHER, "a statement this double does not hold"
        (column,) = _columns(cypher)
        self.projects.append(params["project_id"])
        held = {repo_id: sha for repo_id, sha in params["commits"].items() if repo_id in self.repo_ids}
        self.described.update(held)
        return [{column: repo_id} for repo_id in held]


class _GraphService(DescribedCommitRpcs):
    def __init__(self, lines: _BaseLines) -> None:
        self._repo = cast("Neo4jRepository", lines)


def _request(project_id: str = PROJECT, **commits: str) -> RecordDescribedCommitsRequest:
    return RecordDescribedCommitsRequest(
        project_id=project_id,
        commits=[DescribedCommit(repo_id=repo_id.replace("_", "-"), sha=sha) for repo_id, sha in commits.items()],
    )


class TestTheRpcAnAnalysisEndsWith:
    async def test_the_reply_names_the_lines_that_took_the_record_and_the_repositories_with_none(self) -> None:
        lines = _BaseLines("repo-1", "repo-2")

        reply = await _GraphService(lines).record_described_commits(_request(repo_2=P2, repo_1=P, repo_9=P))

        assert (reply.recorded_repo_ids, reply.without_base_line) == (["repo-1", "repo-2"], ["repo-9"])
        assert lines.described == {"repo-1": P, "repo-2": P2}
        assert lines.projects == [PROJECT]

    @pytest.mark.parametrize(
        "request_",
        [
            pytest.param(_request("", repo_1=P), id="no-project"),
            pytest.param(_request(), id="no-commit"),
            pytest.param(_request(repo_1=""), id="a-commit-without-a-sha"),
            pytest.param(
                RecordDescribedCommitsRequest(project_id=PROJECT, commits=[DescribedCommit(repo_id="", sha=P)]),
                id="a-commit-without-a-repository",
            ),
        ],
    )
    async def test_a_request_that_names_no_line_or_no_commit_is_refused_before_the_graph_is_touched(
        self, request_: RecordDescribedCommitsRequest,
    ) -> None:
        lines = _BaseLines("repo-1")

        with pytest.raises(GRPCError) as refused:
            await _GraphService(lines).record_described_commits(request_)

        assert refused.value.status is GRPCStatus.INVALID_ARGUMENT
        assert lines.projects == []
