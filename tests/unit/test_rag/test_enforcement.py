"""Tests for enforcement tool handlers (BriefingHandler, ConventionCheckHandler, SimilarityHandler)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryResponse
from ai_council_shared.embedding_model import BGE_SMALL_EN, DEFAULT_MODEL, MULTILINGUAL_E5_LARGE
from ai_council_shared.knowledge_ranking import rank_knowledge_entries
from ai_council_shared.knowledge_visibility import NO_LINE as NO_SEARCH_LINE
from ai_council_shared.vector_collections import (
    CODE_ELEMENTS,
    KNOWLEDGE_COLLECTION,
)
from graph_service.domain.claim_delivery import briefing_payload
from rag_service import enforcement
from rag_service.enforcement import (
    _DEPENDENCIES_CYPHER,
    _DEPENDENTS_CYPHER,
    _FINDINGS_FOR_PATH_CYPHER,
    _KNOWLEDGE_TOP_N,
    _RESOLVE_TARGET_CYPHER,
    _SMELLS_FOR_FILE_CYPHER,
    BriefingHandler,
    ConventionCheckHandler,
    SimilarityHandler,
    _primary_label,
)

from tests.graph_query_doubles import query_reply
from tests.unit.test_rag.file_resolution import names_files

# ---------------------------------------------------------------------------
# Helpers / Fakes
# ---------------------------------------------------------------------------

@dataclass
class FakeFqn:
    value: str = ""


@dataclass
class FakeSearchResult:
    fqn: FakeFqn = field(default_factory=FakeFqn)
    text: str = ""
    score: float = 0.0
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass
class FakeSearchResponse:
    results: list[FakeSearchResult] = field(default_factory=list)
    #: The model a real answer names (ADR-199): the floors are read on its scale.
    model: str = DEFAULT_MODEL.name


@dataclass
class FakeDomainJsonResponse:
    json_payload: str = "{}"


def _fake_create_stub(stub_class: Any, _address: str, **_kwargs: Any) -> tuple[Any, Any]:
    """Stand in for the one place the handlers open a peer (AF-76).

    The handlers no longer build a channel per reader; they ask `create_stub` once per
    peer and hand the stub down. Calling `stub_class(...)` here rather than returning a
    fixed double keeps every case below working through the SAME patch of
    `GraphServiceStub` / `VectorServiceStub` it already used — the seam moved, the way a
    test names its peers did not.
    """
    return stub_class(MagicMock()), MagicMock()


def _make_graph_stub(
    query_responses: dict[str, QueryResponse] | None = None,
    context_for_path_response: FakeDomainJsonResponse | None = None,
    project_conventions: list[dict[str, Any]] | None = None,
    entity_conventions: list[dict[str, Any]] | None = None,
    briefing_knowledge: list[dict[str, Any]] | None = None,
    files: tuple[tuple[str, str], ...] = (),
    replaced_approach: list[dict[str, Any]] | None = None,
) -> AsyncMock:
    """Create a fake GraphServiceStub. ``files`` are the ``(layer, stored path)`` pairs a path
    names through ResolveFilePaths — none by default, so a target is looked up as an entity."""
    stub = AsyncMock()
    stub.resolve_file_paths = names_files(*files)

    if query_responses:
        # Match by Cypher substring to return appropriate response.
        async def fake_query(req: Any, **kwargs: Any) -> QueryResponse:
            cypher = getattr(req, "cypher", "")
            for key, resp in query_responses.items():
                if key in cypher:
                    return resp
            return query_reply()

        stub.query = AsyncMock(side_effect=fake_query)
    else:
        stub.query = AsyncMock(return_value=query_reply())

    async def _every_entry_visible(req: Any, **_kwargs: Any) -> FakeDomainJsonResponse:
        # ADR-126: a reader of the vector index asks who may see its knowledge hits. This double
        # is not about visibility, so it lets every one through — the cases that ARE live in
        # tests/unit/test_contracts/test_a_knowledge_hit_reaches_only_who_may_see_it.py.
        return FakeDomainJsonResponse(
            json_payload=json.dumps({"entries": [{"fqn": f} for f in req.fqns]}),
        )

    stub.get_knowledge_batch = AsyncMock(side_effect=_every_entry_visible)

    stub.get_context_for_path = AsyncMock(
        return_value=context_for_path_response or FakeDomainJsonResponse(
            json_payload=json.dumps({"conventions": [], "smells": []}),
        ),
    )
    stub.get_project_conventions = AsyncMock(
        return_value=FakeDomainJsonResponse(
            json_payload=json.dumps(project_conventions or []),
        ),
    )
    stub.get_entity_conventions = AsyncMock(
        return_value=FakeDomainJsonResponse(
            json_payload=json.dumps(entity_conventions or []),
        ),
    )
    # Knowledge for a brief comes from graph-service's own RPC, not from a raw
    # Cypher run here: the branch scope and the draft filter live there
    # (ADR-061 B2.4.c.2).
    # Its shape is the producer's own (`claim_delivery.briefing_payload`), not one typed here.
    stub.get_knowledge_for_briefing = AsyncMock(
        return_value=FakeDomainJsonResponse(
            json_payload=json.dumps(briefing_payload(briefing_knowledge or [], replaced_approach or [])),
        ),
    )
    return stub


def _make_vector_stub(
    results: list[FakeSearchResult] | None = None,
    embed_markers: dict[str, list[float]] | None = None,
) -> AsyncMock:
    """Create a fake VectorServiceStub.

    ``embed_markers`` drives the semantic intent matcher (M9): a text
    containing a marker substring embeds to that marker's vector; texts
    without any marker embed to per-index unique orthogonal-ish vectors so
    they are dissimilar to everything (cosine ~0).
    """
    stub = AsyncMock()
    stub.search = AsyncMock(
        return_value=FakeSearchResponse(results=results or []),
    )

    markers = embed_markers or {}

    class _Emb:
        def __init__(self, values: list[float]) -> None:
            self.values = values

    class _EmbResp:
        def __init__(self, embeddings: list[_Emb]) -> None:
            self.embeddings = embeddings

    # Which one-hot dimension an unmarked text gets. Keyed by the TEXT and shared across
    # calls, not by its index within one request: the intent check embeds the query and the
    # rule fragments in two separate calls now (AF-222), and an index-based dimension made the
    # first text of each call collide at cosine 1.0 — the fake would have reported a conflict
    # between an intent and a rule that share no words at all. A fake that assumes how many
    # batches the caller uses is testing the caller's batching.
    unmarked_dims: dict[str, int] = {}

    async def _embed(req: Any) -> _EmbResp:
        out: list[_Emb] = []
        for text in req.texts:
            low = text.lower()
            vec = None
            for marker, mvec in markers.items():
                if marker in low:
                    vec = list(mvec) + [0.0]
                    break
            if vec is None:
                # one-hot at a per-TEXT dimension → cos 0 with everything else
                dim = len(next(iter(markers.values()), [1.0]))
                slot = unmarked_dims.setdefault(text, len(unmarked_dims))
                vec = [0.0] * (dim + slot) + [1.0]
            out.append(_Emb(vec))
        return _EmbResp(out)

    stub.embed = AsyncMock(side_effect=_embed)
    return stub


# ---------------------------------------------------------------------------
# _primary_label
# ---------------------------------------------------------------------------

class TestPrimaryLabel:
    """The type among a node's labels, read through the shared marker registry.

    The first version skipped a typed set, `{"Entity", "Base"}`: `Base` is no label in this graph
    (`CALL db.labels()` on the stand, 2026-09-30: `Entity` and `BaseEntity` only), and the marker
    ADR-185 added, `BaseEntity`, was not in it — so a module could be briefed as type `BaseEntity`.
    """

    def test_skips_every_marker_in_either_order(self) -> None:
        assert _primary_label(["Entity", "PythonModule", "CodeModule", "BaseEntity"]) == "PythonModule"
        assert _primary_label(["BaseEntity", "CodeModule", "Entity", "PythonModule"]) == "PythonModule"

    def test_a_node_of_markers_only_reads_its_telling_marker(self) -> None:
        assert _primary_label(["Entity", "Finding", "BaseEntity"]) == "Finding"

    def test_a_universal_marker_is_not_a_type(self) -> None:
        assert _primary_label(["Entity"]) == "Unknown"
        assert _primary_label(["BaseEntity", "Entity"]) == "Unknown"

    def test_empty(self) -> None:
        assert _primary_label([]) == "Unknown"


# ---------------------------------------------------------------------------
# BriefingHandler
# ---------------------------------------------------------------------------

class TestBriefingHandler:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("scope", ["explore", "review"])
    async def test_brief_returns_full_context(self, scope: str) -> None:
        """A wide scope aggregates knowledge, conventions, deps, smells, findings and similar code."""
        result, _ = await self._world(scope)

        assert result["target_fqn"] == "proj::python_module/main"
        assert result["target_type"] == "PythonModule"
        assert result["arch_context"]["arch_group"] == "core"
        assert len(result["conventions"]) >= 1
        assert result["conventions"][0]["name"] == "test-driven-development"
        assert len(result["knowledge"]) == 1
        assert result["knowledge"][0]["title"] == "Use gRPC"
        assert len(result["smells"]) == 1
        assert result["smells"][0]["type"] == "god_class"
        # External findings surface alongside native smells (phase 5.2.b), file-keyed.
        assert len(result["findings"]) == 1
        assert result["findings"][0]["source"] == "sonarqube"
        assert result["findings"][0]["kind"] == "python:S3776"
        assert len(result["similar"]) == 1
        # A related entity's type is read off the labels its row carries (ADR-218: a list now,
        # not its JSON text). Both directions read the same fixture row here.
        assert [(d["fqn"], d["node_type"], d["relationship"]) for d in result["dependencies"]] == [
            ("proj::python_module/config", "PythonModule", "depends_on"),
            ("proj::python_module/config", "PythonModule", "depended_by"),
        ]

    @pytest.mark.asyncio
    async def test_the_default_scope_briefs_the_place_and_nothing_around_it(self) -> None:
        """CD-5: `edit` answers with what the base holds about the target — its entries and its
        rules — and does not ask for its neighbours, its problems or code that looks like it. Those
        were 19 % of brief text on keycloak-bench and gave an agent 0.7 names a run
        (`knowledge/note/572982348c904182ac21d13f6d6f807c`)."""
        result, vector = await self._world("edit")

        assert [k["title"] for k in result["knowledge"]] == ["Use gRPC"], "control: the knowledge is gone"
        assert result["conventions"][0]["name"] == "test-driven-development", "control: the rule is gone"
        assert (result["dependencies"], result["smells"], result["findings"], result["similar"]) == (
            [], [], [], []), {k: result[k] for k in ("dependencies", "smells", "findings", "similar")}
        assert not vector.search.await_count, "similar code was searched for a brief that does not carry it"

    @staticmethod
    async def _world(scope: str) -> tuple[dict[str, Any], Any]:
        """One target with something in every section — knowledge, a rule, a dependency, a smell, a
        finding, an architecture group and similar code — briefed at `scope`; and the vector stub."""
        handler = BriefingHandler()

        resolve_resp = query_reply(
            {
                "fqn": "proj::python_module/main",
                "name": "main",
                "labels": ["Entity", "PythonModule"],
                "file_path": "services/app/main.py",
            },
        )
        # BriefingHandler now fetches conventions via the get_entity_conventions
        # RPC (graph-service merges entity + project scope internally), not via
        # raw Cypher. The mock stub is configured through _make_graph_stub's
        # entity_conventions kwarg below.
        entity_conventions_payload = [
            {
                "fqn": "conv::tdd",
                "name": "test-driven-development",
                "description": "Write tests first",
                "severity": "must",
                "category": "code",
            },
        ]
        deps_resp = query_reply(
            {
                "fqn": "proj::python_module/config",
                "name": "config",
                "labels": ["Entity", "PythonModule"],
            },
        )
        smells_resp = query_reply(
            {
                "type": "god_class",
                "severity": "high",
                "description": "Too many methods",
                "entity_fqn": "proj::python_module/main",
            },
        )
        findings_resp = query_reply(
            {
                "source": "sonarqube",
                "kind": "python:S3776",
                "severity": "high",
                "message": "Refactor this function",
                "line": "42",
            },
        )
        arch_resp = query_reply(
            {
                "group_name": "core",
                "style": "layered",
            },
        )

        # NOTE: the findings Cypher contains "NOT f:ArchSmell", so its key must be
        # a findings-only substring ("f:Finding") AND ordered before "ArchSmell" —
        # fake_query returns the first matching key.
        query_responses = {
            _RESOLVE_TARGET_CYPHER: resolve_resp,
            "f:Finding": findings_resp,
            "DEPENDS_ON": deps_resp,
            "ArchSmell": smells_resp,
            "BELONGS_TO": arch_resp,
        }

        vector_results = [
            FakeSearchResult(
                fqn=FakeFqn("proj::similar_module"),
                text="def similar(): pass",
                score=0.8,
                metadata={"name": "similar", "label": "Function"},
            ),
        ]

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):

            graph_stub = _make_graph_stub(
                query_responses,
                entity_conventions=entity_conventions_payload,
                briefing_knowledge=[{
                    "fqn": "proj::knowledge/decision/adr-001",
                    "type": "decision",
                    "title": "Use gRPC",
                    "content": "We chose gRPC for inter-service calls.",
                    "created_at": "2026-04-10T12:00:00+00:00",
                }],
            )
            mock_graph_cls.return_value = graph_stub

            vec_stub = _make_vector_stub(vector_results)
            mock_vec_cls.return_value = vec_stub

            result = await handler.brief("test-proj", "main", scope=scope)
        return result, vec_stub

    @pytest.mark.asyncio
    async def test_brief_unresolved_target(self) -> None:
        """Unresolvable target returns empty brief with message."""
        handler = BriefingHandler()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
        ):
            graph_stub = _make_graph_stub()
            mock_graph_cls.return_value = graph_stub

            result = await handler.brief("test-proj", "nonexistent")

        assert result["target_type"] == "Unknown"
        assert "nonexistent" in result["summary"]

    @pytest.mark.asyncio
    async def test_brief_no_knowledge_prompts_store(self) -> None:
        """When no knowledge exists, summary suggests store_knowledge."""
        handler = BriefingHandler()

        resolve_resp = query_reply(
            {
                "fqn": "proj::mod",
                "name": "mod",
                "labels": ["Entity", "PythonModule"],
            },
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub({_RESOLVE_TARGET_CYPHER: resolve_resp})
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub()

            result = await handler.brief("test-proj", "mod")

        assert "store_knowledge" in result["summary"]

    @pytest.mark.asyncio
    async def test_brief_says_the_code_implements_a_replaced_approach(self) -> None:
        """R-KR-32 crosses rag-service whole (KC-2.8): graph-service judged it over every entry about
        the target, and this end keeps only ten of them, so it carries the judgement rather than redo it."""
        handler = BriefingHandler()
        resolve_resp = query_reply(
            {"fqn": "proj::mod", "name": "mod", "labels": ["Entity", "PythonModule"]},
        )
        replacing = [{"fqn": "proj::knowledge/note/new", "title": "new", "type": "note", "since": "c1"}]

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_graph_cls.return_value = _make_graph_stub(
                {_RESOLVE_TARGET_CYPHER: resolve_resp},
                briefing_knowledge=[{"fqn": "proj::knowledge/note/old", "type": "note", "title": "old"}],
                replaced_approach=replacing,
            )
            mock_vec_cls.return_value = _make_vector_stub()
            result = await handler.brief("test-proj", "mod")

        assert result["replaced_approach"] == replacing
        assert [k["title"] for k in result["knowledge"]] == ["old"]

    @pytest.mark.asyncio
    async def test_a_briefing_payload_this_end_cannot_read_is_a_failed_section(self) -> None:
        """A bare list — graph-service's answer before KC-2.8 — is not «no saved knowledge»: the brief
        says the section failed instead of inviting a second copy of what already exists."""
        handler = BriefingHandler()
        resolve_resp = query_reply(
            {"fqn": "proj::mod", "name": "mod", "labels": ["Entity", "PythonModule"]},
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub({_RESOLVE_TARGET_CYPHER: resolve_resp})
            graph_stub.get_knowledge_for_briefing = AsyncMock(
                return_value=FakeDomainJsonResponse(json_payload=json.dumps([{"fqn": "proj::k", "title": "k"}])),
            )
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub()
            result = await handler.brief("test-proj", "mod")

        assert [d["kind"] for d in result["degraded"]] == ["knowledge"]
        assert result["knowledge"] == [] and result["replaced_approach"] == []
        assert "store_knowledge" not in result["summary"]

    @pytest.mark.asyncio
    async def test_brief_fetches_entity_conventions_via_rpc(self) -> None:
        """BriefingHandler must call graph.get_entity_conventions RPC.

        Regression guard: rag-service used to duplicate ENTITY_CONVENTIONS_CYPHER
        with a boolean `enabled: true` filter while graph-service stores it as
        the string `'true'`. Using the dedicated RPC eliminates the drift.
        The RPC contract (get_conventions_for_entity in graph-service) already
        merges entity-scope and project-scope conventions, so a single call is
        sufficient.
        """
        handler = BriefingHandler()

        resolve_resp = query_reply(
            {
                "fqn": "proj::python_module/client",
                "name": "client",
                "labels": ["Entity", "PythonModule"],
            },
        )
        entity_conventions = [
            {
                "fqn": "conv::tdd",
                "name": "test-driven-development",
                "description": "Write tests first",
                "severity": "must",
                "category": "code",
            },
            {
                "fqn": "conv::db-per-service",
                "name": "database-per-service",
                "description": "Each service owns its database",
                "severity": "must",
                "category": "architecture",
            },
        ]

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub(
                query_responses={_RESOLVE_TARGET_CYPHER: resolve_resp},
                entity_conventions=entity_conventions,
            )
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub()

            result = await handler.brief("test-proj", "client", scope="edit")

        # Dedicated RPC must be invoked exactly once.
        assert graph_stub.get_entity_conventions.await_count == 1

        # Both conventions (merged by graph-service) must appear in the brief.
        conv_names = {c["name"] for c in result["conventions"]}
        assert "test-driven-development" in conv_names
        assert "database-per-service" in conv_names

    @pytest.mark.asyncio
    async def test_entity_conventions_only_drops_project_scope(self) -> None:
        """entity_conventions_only=True drops scope='project', keeps 'entity'.

        Project-wide conventions reach the agent in full via the UserPromptSubmit
        hook, so repeating them in the brief is duplication; entity-bound rules
        (target-specific) must always survive.
        """
        handler = BriefingHandler()
        resolve_resp = query_reply(
            {
                "fqn": "proj::python_module/client",
                "name": "client",
                "labels": ["Entity", "PythonModule"],
            },
        )
        conventions = [
            {"fqn": "conv::bound", "name": "bound-rule", "description": "x",
             "severity": "must", "category": "code", "scope": "entity"},
            {"fqn": "conv::wide", "name": "project-wide-rule", "description": "y",
             "severity": "must", "category": "arch", "scope": "project"},
        ]

        async def _brief(entity_only: bool) -> dict[str, Any]:
            with (
                patch("rag_service.enforcement.create_stub", _fake_create_stub),
                patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
                patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
            ):
                mock_graph_cls.return_value = _make_graph_stub(
                    query_responses={_RESOLVE_TARGET_CYPHER: resolve_resp},
                    entity_conventions=conventions,
                )
                mock_vec_cls.return_value = _make_vector_stub()
                return await handler.brief(
                    "test-proj", "client", entity_conventions_only=entity_only,
                )

        # Default (False) keeps both scopes — safe for callers without the hook.
        kept = {c["name"] for c in (await _brief(False))["conventions"]}
        assert kept == {"bound-rule", "project-wide-rule"}

        # entity_conventions_only=True drops the project-scope one only.
        filtered = {c["name"] for c in (await _brief(True))["conventions"]}
        assert filtered == {"bound-rule"}

    @pytest.mark.asyncio
    async def test_brief_handles_graph_failure_gracefully(self) -> None:
        """Graph-service failure returns empty brief, not exception."""
        handler = BriefingHandler()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
        ):
            graph_stub = AsyncMock()
            graph_stub.query = AsyncMock(side_effect=Exception("connection refused"))
            mock_graph_cls.return_value = graph_stub

            result = await handler.brief("test-proj", "target")

        assert result["target_type"] == "Unknown"


class TestDependencyCypher:
    """The 1-hop dependency Cypher must be granularity-aware and File-aware.

    Regression guard for the empty-dependencies bug: a file-path brief resolves
    to a physical :File node, which carries NO dependency edges — they hang off
    the :CodeModule mapped to the file (MAPPED_TO), and modules relate via
    IMPORTS, not DEPENDS_ON. The old Cypher matched only ``(File)-[:DEPENDS_ON]->``
    and so returned nothing for every file target.
    """

    @pytest.mark.parametrize("cypher", [_DEPENDENCIES_CYPHER, _DEPENDENTS_CYPHER])
    def test_expands_file_to_module_and_matches_import_edges(self, cypher: str) -> None:
        # File → mapped code module hop.
        assert "MAPPED_TO" in cypher
        assert "CodeModule" in cypher
        assert "n:File" in cypher
        # Both dependency granularities, not DEPENDS_ON alone.
        assert "DEPENDS_ON|IMPORTS" in cypher
        # Test-source deps excluded (matches explore_entity / graph-service default).
        assert "is_test" in cypher

    def test_forward_and_reverse_directions_differ(self) -> None:
        # Forward reads (src)-[...]->(dep); reverse reads (dep)-[...]->(target).
        assert "(src)-[:DEPENDS_ON|IMPORTS]->" in _DEPENDENCIES_CYPHER
        assert "-[:DEPENDS_ON|IMPORTS]->(tgt)" in _DEPENDENTS_CYPHER


class TestTheSameGraphBriefsTheSame:
    """Two graphs holding the same rows give the same brief (2026-10-28).

    Measured on an exact copy of keycloak-bench, graph digest equal to its source's: `brief_me_on` for
    `UserResource.java` listed a different twenty of the file's dependencies on each, and its problems of
    equal severity in another order. The dependency statements cut the set with `LIMIT 20` and no
    `ORDER BY`, and the problems were ordered by severity alone — so the answer was whatever order the
    store happened to keep the rows in.
    """

    def test_every_statement_that_cuts_a_set_orders_it_first(self) -> None:
        cutting = {name: cypher for name, cypher in vars(enforcement).items()
                   if name.endswith("_CYPHER") and isinstance(cypher, str) and re.search(r"LIMIT (?!1\b)\d+", cypher)}
        assert len(cutting) >= 4, f"the gate found too few statements to mean anything: {sorted(cutting)}"
        assert [name for name, cypher in cutting.items() if "ORDER BY" not in cypher] == []

    @pytest.mark.parametrize(("cypher", "last_key"), [
        (_DEPENDENCIES_CYPHER, "fqn"),
        (_DEPENDENTS_CYPHER, "fqn"),
        (_SMELLS_FOR_FILE_CYPHER, "s.description"),
        (_FINDINGS_FOR_PATH_CYPHER, "f.message"),
    ])
    def test_rows_of_equal_rank_are_ordered_by_their_own_values(self, cypher: str, last_key: str) -> None:
        order = cypher[cypher.index("ORDER BY"):cypher.index("LIMIT")]
        assert order.rstrip().endswith(last_key), order


class TestKnowledgeRanking:
    """The brief ranks with `ai_council_shared.knowledge_ranking`, not with a copy of it.

    Rewritten 2026-09-08. Three of the five tests that stood here asserted behaviour this
    path deliberately no longer has, and they are kept — inverted — rather than deleted,
    because a removed bias that nothing pins comes back the next time someone "improves"
    the ranking:

    * a RECENCY BONUS (+2 under 7 days, +1 under 30) became an AGE PENALTY. A bonus for
      newness is collected by whatever rewrote a line most recently, which is how four
      curatorial changelogs came to be 70 % of everything the channel delivered.
    * a CONTENT BONUS (+1 for a body over 200 characters) is gone outright. The measured
      correlation between an entry's vocabulary size and its pickup is +0.28, so a length
      bonus teaches "long entries containing identifiers" and calls the result quality.
    * the TIEBREAK is `updated_at` falling back to `created_at` — this path projects only
      the latter, and the fallback is what keeps its tiebreak from being a constant.

    The type table is unchanged, which is the point of the move: two paths, one order.
    """

    def test_brief_knowledge_ranking_by_type(self) -> None:
        """Decision (4) before note (3) before changelog (2) before diagram (1)."""
        now = datetime(2026, 4, 10, tzinfo=UTC)
        entries = [
            {
                "fqn": f"k::{kind}-1",
                "type": kind,
                "title": kind,
                "content": "short",
                "created_at": "2026-04-09T00:00:00+00:00",
            }
            for kind in ("changelog", "diagram", "decision", "note")
        ]

        ranked = rank_knowledge_entries(entries, now=now, top_n=_KNOWLEDGE_TOP_N)

        assert [e["type"] for e in ranked] == ["decision", "note", "changelog", "diagram"]

    def test_a_recent_note_no_longer_outranks_an_older_decision(self) -> None:
        """The inverted test. Under the old +2 recency bonus the note won 5 to 4.

        Both entries are inside the first age step, so age contributes nothing to either
        and the type priority decides — which is the whole intent: being new stopped being
        worth points.
        """
        now = datetime(2026, 4, 10, tzinfo=UTC)
        entries = [
            {
                "fqn": "k::decision-old",
                "type": "decision",
                "title": "Old decision",
                "content": "Short",
                "created_at": "2026-03-01T00:00:00+00:00",
            },
            {
                "fqn": "k::note-recent",
                "type": "note",
                "title": "Fresh note",
                "content": "Short",
                "created_at": "2026-04-08T00:00:00+00:00",
            },
        ]

        ranked = rank_knowledge_entries(entries, now=now, top_n=_KNOWLEDGE_TOP_N)

        assert [e["fqn"] for e in ranked] == ["k::decision-old", "k::note-recent"]

    def test_a_long_body_no_longer_buys_a_place(self) -> None:
        """The inverted test. Under the old +1 content bonus the long entry won.

        It now ranks BELOW the short one, and not by accident: with the scores equal the
        tiebreak prefers the entry that costs the channel less.
        """
        now = datetime(2026, 4, 10, tzinfo=UTC)
        entries = [
            {
                "fqn": "k::note-short",
                "type": "note",
                "title": "Short note",
                "content": "Brief",
                "created_at": "2026-04-01T00:00:00+00:00",
            },
            {
                "fqn": "k::note-long",
                "type": "note",
                "title": "Detailed note",
                "content": "x" * 201,
                "created_at": "2026-04-01T00:00:00+00:00",
            },
        ]

        ranked = rank_knowledge_entries(entries, now=now, top_n=_KNOWLEDGE_TOP_N)

        assert [e["fqn"] for e in ranked] == ["k::note-short", "k::note-long"]

    def test_brief_knowledge_ranking_tiebreaker_by_created_at(self) -> None:
        """Same score: the newer entry first — on `created_at`, which is all this path has."""
        now = datetime(2026, 4, 10, tzinfo=UTC)
        entries = [
            {
                "fqn": "k::note-older",
                "type": "note",
                "title": "Older",
                "content": "Short",
                "created_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "fqn": "k::note-newer",
                "type": "note",
                "title": "Newer",
                "content": "Short",
                "created_at": "2026-02-15T00:00:00+00:00",
            },
        ]

        ranked = rank_knowledge_entries(entries, now=now, top_n=_KNOWLEDGE_TOP_N)

        assert [e["fqn"] for e in ranked] == ["k::note-newer", "k::note-older"]

    def test_brief_knowledge_ranking_truncates_to_top_10(self) -> None:
        """The COUNT stays this path's own — a brief is pulled and read, not pushed."""
        now = datetime(2026, 4, 10, tzinfo=UTC)
        entries = [
            {
                "fqn": f"k::note-{i}",
                "type": "note",
                "title": f"Note {i}",
                "content": "Short",
                "created_at": f"2026-01-{i + 1:02d}T00:00:00+00:00",
            }
            for i in range(15)
        ]

        assert len(rank_knowledge_entries(entries, now=now, top_n=_KNOWLEDGE_TOP_N)) == 10


# ---------------------------------------------------------------------------
# ConventionCheckHandler
# ---------------------------------------------------------------------------

class TestConventionCheckHandler:
    @pytest.mark.asyncio
    async def test_check_returns_conventions_for_paths(self) -> None:
        """Verify conventions are returned for each path."""
        handler = ConventionCheckHandler()

        context_resp = FakeDomainJsonResponse(
            json_payload=json.dumps({
                "entity_fqn": "proj::module/config",
                "conventions": [
                    {
                        "fqn": "conv::no-god-service",
                        "name": "no-god-service",
                        "description": "No single service should accumulate",
                        "severity": "must",
                        "category": "architecture",
                    },
                ],
                "smells": [
                    {"type": "feature_envy", "severity": "medium"},
                ],
            }),
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub(
                context_for_path_response=context_resp,
            )
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub()

            result = await handler.check(
                "test-proj",
                paths=["services/api-gateway/src/config.py"],
                intent="add new endpoint",
            )

        assert len(result["results"]) == 1
        pr = result["results"][0]
        assert pr["path"] == "services/api-gateway/src/config.py"
        assert pr["resolved_fqn"] == "proj::module/config"
        assert len(pr["conventions"]) >= 1
        assert pr["conventions"][0]["name"] == "no-god-service"
        assert len(pr["recent_violations"]) == 1

    @pytest.mark.asyncio
    async def test_check_multiple_paths(self) -> None:
        """Verify multiple paths are checked in parallel."""
        handler = ConventionCheckHandler()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub()
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub()

            result = await handler.check(
                "test-proj",
                paths=["file1.py", "file2.py", "file3.py"],
            )

        assert len(result["results"]) == 3

    @pytest.mark.asyncio
    async def test_check_intent_warning(self) -> None:
        """Verify intent conflict detection generates warnings."""
        handler = ConventionCheckHandler()

        context_resp = FakeDomainJsonResponse(
            json_payload=json.dumps({
                "entity_fqn": "proj::service",
                "conventions": [
                    {
                        "fqn": "conv::db-per-service",
                        "name": "database-per-service",
                        "description": "No service must not directly access another service database",
                        "severity": "must",
                        "category": "architecture",
                    },
                ],
                "smells": [],
            }),
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub(
                context_for_path_response=context_resp,
            )
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub(
                embed_markers={"database": [1.0, 0.0]},
            )

            result = await handler.check(
                "test-proj",
                paths=["service.py"],
                intent="directly access another service database",
            )

        assert len(result["warnings"]) >= 1
        assert "database-per-service" in result["warnings"][0]["convention_name"]

    @pytest.mark.asyncio
    async def test_check_no_intent_no_warnings(self) -> None:
        """No intent → no warnings."""
        handler = ConventionCheckHandler()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_graph_cls.return_value = _make_graph_stub()
            mock_vec_cls.return_value = _make_vector_stub()

            result = await handler.check("test-proj", paths=["f.py"])

        assert result["warnings"] == []

    @pytest.mark.asyncio
    async def test_check_fetches_project_conventions_via_rpc(self) -> None:
        """ConventionCheckHandler must call graph.get_project_conventions RPC.

        Regression guard for the filter-drift bug: rag-service used to run raw
        Cypher with `enabled: true` (boolean) while graph-service stores
        `enabled: 'true'` (string), silently returning zero project-scope
        conventions. The canonical path is the dedicated RPC which owns the
        storage format.
        """
        handler = ConventionCheckHandler()

        # Project-scope convention with must-not keyword and vocabulary that
        # will overlap an intent about bypassing circuit breakers.
        project_scope_conventions = [
            {
                "fqn": "conv::resilience",
                "name": "resilience-at-every-boundary",
                "description": (
                    "Every outgoing call must have circuit breaker and retry. "
                    "A failure must not cascade to the caller."
                ),
                "severity": "must",
                "category": "architecture",
            },
        ]
        # get_context_for_path returns only entity-scope conventions (empty
        # here), simulating a file with no direct APPLIES_TO bindings.
        context_resp = FakeDomainJsonResponse(
            json_payload=json.dumps({
                "entity_fqn": "proj::module/client",
                "conventions": [],
                "smells": [],
            }),
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub(
                context_for_path_response=context_resp,
                project_conventions=project_scope_conventions,
            )
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub(
                embed_markers={"circuit breaker": [1.0, 0.0]},
            )

            result = await handler.check(
                "test-proj",
                paths=["client.py"],
                intent="add new outgoing call without circuit breaker retry",
            )

        # The dedicated RPC must be invoked exactly once per check() call.
        assert graph_stub.get_project_conventions.await_count == 1

        # ADR-028 fix: project-wide conventions live at the top level (not
        # multiplied across path results).  The path-bound conventions list
        # stays empty here because no APPLIES_TO bindings exist.
        assert len(result["results"]) == 1
        assert result["results"][0]["conventions"] == []
        project_names = [c["name"] for c in result["project_conventions"]]
        assert "resilience-at-every-boundary" in project_names

        # Intent conflict must emit a warning because the must-convention
        # contains "must not" and its description overlaps the intent
        # vocabulary (circuit, breaker, retry).
        assert any(
            w["convention_name"] == "resilience-at-every-boundary"
            for w in result["warnings"]
        )


class TestIntentWarningPrecision:
    """Regression tests for the intent-warning matcher.

    Covers the user complaint where an unrelated intent
    ("audit response size of the tool itself") triggered five spurious
    warnings, each duplicating the convention's full multi-KB description
    in the `reason` field.

    Two invariants:
      * Vague intents (no domain-specific tokens) emit zero warnings.
      * Warnings emit a short pointer (name + shared topic terms),
        not a copy of the convention description.
    """

    @staticmethod
    def _project_conv(name: str, description: str) -> dict[str, object]:
        return {
            "fqn": f"conv::{name}",
            "name": name,
            "description": description,
            "severity": "must",
            "category": "architecture",
        }

    @pytest.mark.asyncio
    async def test_vague_intent_emits_no_warnings(self) -> None:
        """A generic intent without domain tokens must not match must-rules.

        The convention contains "must not" and shares the words "tool",
        "size", "response" with the intent — under the old heuristic that
        was enough for a warning. Under the new tokenizer, none of those
        words clear the 6-char threshold once stopwords are dropped.
        """
        handler = ConventionCheckHandler()

        project_conv = self._project_conv(
            name="thin-api-gateway",
            description=(
                "API Gateway must be a thin proxy. Business logic must not "
                "live in the gateway. Use rag-service for response shaping "
                "and tool size budgeting."
            ),
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_graph_cls.return_value = _make_graph_stub(
                project_conventions=[project_conv],
            )
            mock_vec_cls.return_value = _make_vector_stub()

            result = await handler.check(
                "test-proj",
                paths=["services/mcp-server/src/mcp_server/tools/enforcement.py"],
                intent="audit response size of the tool itself",
            )

        assert result["warnings"] == []

    @pytest.mark.asyncio
    async def test_specific_intent_still_emits_warning(self) -> None:
        """A specific intent with two domain tokens still fires a warning."""
        handler = ConventionCheckHandler()

        project_conv = self._project_conv(
            name="grpc-channels-shared-helpers",
            description=(
                "Production code must not call grpclib.client.Channel "
                "directly. Open every channel through create_channel in "
                "the shared transport helpers."
            ),
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_graph_cls.return_value = _make_graph_stub(
                project_conventions=[project_conv],
            )
            mock_vec_cls.return_value = _make_vector_stub(
                embed_markers={"grpclib": [1.0, 0.0]},
            )

            result = await handler.check(
                "test-proj",
                paths=["services/api-gateway/src/client.py"],
                intent="construct grpclib.client.Channel directly in the gateway",
            )

        assert any(
            w["convention_name"] == "grpc-channels-shared-helpers"
            for w in result["warnings"]
        )

    @pytest.mark.asyncio
    async def test_warning_reason_does_not_duplicate_description(self) -> None:
        """The warning reason must reference the convention by name, not
        re-emit the convention's full description body. The full text is
        already present once in the `<project_convention>` block.
        """
        handler = ConventionCheckHandler()

        long_description = (
            "Production code must not call grpclib.client.Channel directly. "
            + ("This is the rationale paragraph that explains why. " * 30)
            + "End of long description."
        )
        project_conv = self._project_conv(
            name="grpc-channels-shared-helpers",
            description=long_description,
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_graph_cls.return_value = _make_graph_stub(
                project_conventions=[project_conv],
            )
            mock_vec_cls.return_value = _make_vector_stub(
                embed_markers={"grpclib": [1.0, 0.0]},
            )

            result = await handler.check(
                "test-proj",
                paths=["services/api-gateway/src/client.py"],
                intent="construct grpclib.client.Channel directly in the gateway",
            )

        warnings = [
            w for w in result["warnings"]
            if w["convention_name"] == "grpc-channels-shared-helpers"
        ]
        assert warnings, "Expected one warning for grpc-channels-shared-helpers"
        reason = warnings[0]["reason"]
        # M9: the warning quotes the CONFLICTING FRAGMENT (<=240 chars),
        # never the convention's full multi-KB body.
        assert "End of long description." not in reason
        assert len(reason) < 500
        # But the convention name must appear so the agent knows which rule.
        assert "grpc-channels-shared-helpers" in reason


class TestPositiveExamplesFiltering:
    """The vector-search fallback returns graph-only entity records with no
    real source — either as empty text or as a synthetic descriptor of the
    form ``"<NodeType>: <FQN> | name: <name>"``. Both render as pure FQN
    noise in the formatter and must be dropped server-side.
    """

    @pytest.mark.asyncio
    async def test_results_without_snippet_are_dropped(self) -> None:
        handler = ConventionCheckHandler()

        with_snippet = FakeSearchResult(
            fqn=FakeFqn(value="proj::function/handler"),
            text="def handler(req): return ok(req)",
            score=0.91,
            metadata={"name": "handler", "label": "Function", "file_path": "a.py"},
        )
        without_snippet = FakeSearchResult(
            fqn=FakeFqn(value="proj::module/services.foo"),
            text="",
            score=0.90,
            metadata={"name": "services.foo", "label": "PythonModule"},
        )

        # No patching: the reader takes its peer as an argument now (AF-76).
        examples = await handler._fetch_positive_examples(
            _make_vector_stub(results=[with_snippet, without_snippet]),
            "test-proj",
            "services/foo.py",
        )

        assert len(examples.entries) == 1
        assert examples.entries[0]["fqn"] == "proj::function/handler"
        assert examples.entries[0]["snippet"].startswith("def handler")
        assert examples.degraded is None

    @pytest.mark.asyncio
    async def test_synthetic_descriptor_results_are_dropped(self) -> None:
        """Vector results whose snippet is the entity-descriptor fallback
        (``"PythonModule: <FQN> | name: <name>"`` and friends) carry no
        code and must be dropped just like empty-text results.
        """
        handler = ConventionCheckHandler()

        real_code = FakeSearchResult(
            fqn=FakeFqn(value="proj::function/handler"),
            text="def handler(req): return ok(req)",
            score=0.91,
            metadata={"name": "handler", "label": "Function"},
        )
        synthetic_module = FakeSearchResult(
            fqn=FakeFqn(value="proj::module/services.foo"),
            text=(
                "PythonModule: a1000000::python_module/services.foo "
                "| name: services.foo"
            ),
            score=0.90,
            metadata={"name": "services.foo", "label": "PythonModule"},
        )
        synthetic_package = FakeSearchResult(
            fqn=FakeFqn(value="proj::package/packages.shared"),
            text="PythonPackage: a1000000::python_package/packages.shared",
            score=0.94,
            metadata={"name": "packages.shared", "label": "PythonPackage"},
        )

        # No patching: the reader takes its peer as an argument now (AF-76).
        examples = await handler._fetch_positive_examples(
            _make_vector_stub(results=[real_code, synthetic_module, synthetic_package]),
            "test-proj",
            "services/foo.py",
        )

        assert len(examples.entries) == 1
        assert examples.entries[0]["fqn"] == "proj::function/handler"
        assert examples.degraded is None


class TestFilterProjectConventions:
    """Regression tests for the relevance filter that prevents the
    check_conventions_before_editing dump (140KB+ outputs).

    Rules under test:
      * `must` severity → always included
      * `should` / `note` → included only if name/description shares a
        token (length >= 4) with the intent or any path basename.
    """

    def _conv(self, **kw: object) -> dict[str, object]:
        base: dict[str, object] = {
            "fqn": "conv::x",
            "name": "x",
            "description": "",
            "severity": "should",
            "category": "",
        }
        base.update(kw)
        return base

    def test_must_always_included(self) -> None:
        from rag_service.enforcement import _filter_project_conventions

        convs = [
            self._conv(fqn="conv::1", name="hard-rule", severity="must"),
            self._conv(fqn="conv::2", name="soft-rule", severity="should"),
        ]
        out = _filter_project_conventions(convs, paths=["unrelated.py"], intent="")
        names = {c["name"] for c in out}
        assert "hard-rule" in names
        assert "soft-rule" not in names

    def test_should_included_when_intent_matches(self) -> None:
        from rag_service.enforcement import _filter_project_conventions

        convs = [
            self._conv(
                fqn="conv::caching",
                name="prefer-caching",
                description="Use caching for expensive lookups.",
                severity="should",
            ),
        ]
        out = _filter_project_conventions(
            convs,
            paths=["foo.py"],
            intent="add caching to the recent search results query",
        )
        assert len(out) == 1
        assert out[0]["name"] == "prefer-caching"

    def test_should_included_when_path_basename_matches(self) -> None:
        from rag_service.enforcement import _filter_project_conventions

        convs = [
            self._conv(
                fqn="conv::middleware",
                name="middleware-pattern",
                description="Use middleware for cross-cutting concerns.",
                severity="should",
            ),
        ]
        out = _filter_project_conventions(
            convs,
            paths=["services/api-gateway/middleware/auth.py"],
            intent="",
        )
        assert len(out) == 1

    def test_should_excluded_when_no_overlap(self) -> None:
        from rag_service.enforcement import _filter_project_conventions

        convs = [
            self._conv(
                fqn="conv::frontend",
                name="frontend-typography",
                description="Use Inter font for UI labels.",
                severity="should",
            ),
        ]
        out = _filter_project_conventions(
            convs,
            paths=["services/parser-service/src/parser_service/main.py"],
            intent="add new tree-sitter language adapter",
        )
        assert out == []

    def test_short_tokens_do_not_cause_false_positives(self) -> None:
        from rag_service.enforcement import _filter_project_conventions

        # Both convention and path share "py" (3 chars) but no >=4 char token.
        convs = [
            self._conv(
                fqn="conv::short",
                name="abc",
                description="def go go go",
                severity="should",
            ),
        ]
        out = _filter_project_conventions(
            convs, paths=["py.py"], intent="def",
        )
        assert out == []


class TestProjectConventionsTopLevel:
    """End-to-end (handler-level) regression for the no-multiply behaviour."""

    @pytest.mark.asyncio
    async def test_project_conventions_returned_once_top_level(self) -> None:
        """Project-wide conventions must appear in `project_conventions`, NOT
        be duplicated into every path result.  Without this, the response
        size grew O(N_paths × N_project_conventions)."""
        from rag_service.enforcement import ConventionCheckHandler

        handler = ConventionCheckHandler()
        project_scope = [
            {
                "fqn": "conv::must1",
                "name": "must-one",
                "description": "must rule",
                "severity": "must",
                "category": "",
            },
            {
                "fqn": "conv::must2",
                "name": "must-two",
                "description": "must rule",
                "severity": "must",
                "category": "",
            },
        ]
        context_resp = FakeDomainJsonResponse(
            json_payload=json.dumps({
                "entity_fqn": "proj::a",
                "conventions": [],
                "smells": [],
            }),
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            graph_stub = _make_graph_stub(
                context_for_path_response=context_resp,
                project_conventions=project_scope,
            )
            mock_graph_cls.return_value = graph_stub
            mock_vec_cls.return_value = _make_vector_stub()

            result = await handler.check(
                "test-proj",
                paths=["a.py", "b.py", "c.py"],
                intent="",
            )

        # Three path results, each with EMPTY path-bound conventions.
        assert len(result["results"]) == 3
        for pr in result["results"]:
            assert pr["conventions"] == [], (
                "project-wide conventions must not be duplicated into path "
                f"results; got {pr['conventions']}"
            )
        # Project-wide must conventions appear exactly once at top level.
        names = [c["name"] for c in result["project_conventions"]]
        assert sorted(names) == ["must-one", "must-two"]


# ---------------------------------------------------------------------------
# SimilarityHandler
# ---------------------------------------------------------------------------

class TestSimilarityHandler:
    @pytest.mark.asyncio
    async def test_find_returns_ranked_results(self) -> None:
        """Verify results are sorted by score descending."""
        handler = SimilarityHandler()

        code_results = [
            FakeSearchResult(
                fqn=FakeFqn("proj::cls_a"),
                text="class A: ...",
                score=0.7,
                metadata={"name": "A", "label": "Class", "path": "a.py"},
            ),
            FakeSearchResult(
                fqn=FakeFqn("proj::cls_b"),
                text="class B: ...",
                score=0.9,
                metadata={"name": "B", "label": "Class", "path": "b.py"},
            ),
        ]

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            vec_stub = _make_vector_stub(code_results)
            mock_vec_cls.return_value = vec_stub

            result = await handler.find(
                "test-proj",
                description="A handler class",
                entity_type="Class",
                line=NO_SEARCH_LINE,
            )

        assert len(result["results"]) == 2
        # Sorted by score descending.
        assert result["results"][0]["fqn"] == "proj::cls_b"
        assert result["results"][0]["score"] == 0.9
        assert result["results"][1]["fqn"] == "proj::cls_a"

    @pytest.mark.asyncio
    async def test_find_respects_limit(self) -> None:
        """Verify limit caps results."""
        handler = SimilarityHandler()

        code_results = [
            FakeSearchResult(
                fqn=FakeFqn(f"proj::fn_{i}"),
                text=f"def fn_{i}(): ...",
                score=0.5 + i * 0.01,
                metadata={"name": f"fn_{i}", "label": "Function"},
            )
            for i in range(10)
        ]

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_vec_cls.return_value = _make_vector_stub(code_results)

            result = await handler.find(
                "test-proj",
                description="a function",
                limit=3,
                line=NO_SEARCH_LINE,
            )

        assert len(result["results"]) <= 3

    @pytest.mark.asyncio
    async def test_find_with_entity_type_filter(self) -> None:
        """Verify entity_type is passed to vector filter."""
        handler = SimilarityHandler()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            vec_stub = _make_vector_stub()
            mock_vec_cls.return_value = vec_stub

            await handler.find(
                "test-proj",
                description="a class",
                entity_type="Class",
                line=NO_SEARCH_LINE,
            )

        call_args = vec_stub.search.call_args_list[0]
        search_req = call_args[0][0]
        assert search_req.filter["label"] == "Class"

    @pytest.mark.asyncio
    async def test_find_handles_vector_failure(self) -> None:
        """Vector-service failure returns empty results, not exception."""
        handler = SimilarityHandler()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            vec_stub = AsyncMock()
            vec_stub.search = AsyncMock(side_effect=Exception("timeout"))
            mock_vec_cls.return_value = vec_stub

            result = await handler.find("test-proj", "something", line=NO_SEARCH_LINE)

        assert result["results"] == []
        assert result["total_searched"] == 0

    @pytest.mark.asyncio
    async def test_find_default_limit(self) -> None:
        """Default limit is 10 when not specified."""
        handler = SimilarityHandler()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_vec_cls.return_value = _make_vector_stub()

            await handler.find("test-proj", "something", limit=0, line=NO_SEARCH_LINE)

        call_args = mock_vec_cls.return_value.search.call_args_list[0]
        search_req = call_args[0][0]
        assert search_req.limit == 10

    @pytest.mark.asyncio
    async def test_find_enriches_results_with_linked_knowledge(self) -> None:
        """Code results get knowledge entries linked via DOCUMENTS edges.

        Verifies that when architecture vector search yields FQNs (the gate),
        `_enrich_with_knowledge` asks graph-service's GetKnowledgeForBriefing
        for each code result and populates `result["knowledge"]` from the
        answer. It goes through that RPC rather than a raw Cypher so the branch
        scope and the draft filter apply here too (ADR-061 B2.4.c.2).
        """
        handler = SimilarityHandler()

        code_results = [
            FakeSearchResult(
                fqn=FakeFqn("proj::handler_a"),
                text="class HandlerA: ...",
                score=0.85,
                metadata={"name": "HandlerA", "label": "Class", "path": "a.py"},
            ),
            FakeSearchResult(
                fqn=FakeFqn("proj::handler_b"),
                text="class HandlerB: ...",
                score=0.80,
                metadata={"name": "HandlerB", "label": "Class", "path": "b.py"},
            ),
        ]
        # architecture collection returns SOMETHING — gates enrichment.
        arch_results = [
            FakeSearchResult(
                fqn=FakeFqn("proj::handler_a"),
                text="architecture doc",
                score=0.70,
                metadata={},
            ),
        ]

        def fake_search(req: Any, **_: Any) -> FakeSearchResponse:
            if req.collection_name == "code_elements":
                return FakeSearchResponse(results=code_results)
            return FakeSearchResponse(results=arch_results)

        vec_stub = AsyncMock()
        vec_stub.search = AsyncMock(side_effect=fake_search)

        # graph-service returns 1 knowledge entry for any FQN — every code
        # result should end up with 1 knowledge entry attached.
        graph_stub = _make_graph_stub(briefing_knowledge=[{
            "fqn": "knowledge::decision-routing",
            "type": "decision",
            "title": "Use strategy pattern for handlers",
            "content": "x" * 250,  # > 200 to verify truncation
            "created_at": "2026-04-10T12:00:00+00:00",
        }])


        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub", return_value=vec_stub),
            patch("rag_service.enforcement.GraphServiceStub", return_value=graph_stub),
        ):
            result = await handler.find(
                "test-proj",
                description="a handler class",
                line=NO_SEARCH_LINE,
            )

        assert len(result["results"]) == 2
        # Both code results must carry the linked knowledge entry.
        for r in result["results"]:
            assert len(r["knowledge"]) == 1, (
                f"result {r['fqn']} was not enriched with knowledge"
            )
            k = r["knowledge"][0]
            assert k["title"] == "Use strategy pattern for handlers"
            assert k["type"] == "decision"
            # Enricher truncates content to 200 chars.
            assert len(k["content"]) == 200
        # Graph was asked once per code result, through the dedicated RPC.
        assert graph_stub.get_knowledge_for_briefing.await_count == 2

    @pytest.mark.asyncio
    async def test_linked_knowledge_does_not_depend_on_the_semantic_search(self) -> None:
        """An empty semantic knowledge search must NOT switch off linked-knowledge enrichment.

        This replaces a test that pinned the opposite, and the behaviour it pinned was a
        defect (AF-144). `find()` runs two independent questions — "what code is like this
        description" and "what has been written about this description" — and it used the
        second one's emptiness as an on/off gate for enriching the first one's rows with the
        knowledge ATTACHED to them. So whether a caller saw their project's own notes about
        `HandlerA` turned on whether a semantic search for their prose happened to hit
        something. Worse, that search was pointed at the `architecture` collection, which
        holds no knowledge at all, so on every installation the gate was closed.

        The saving it claimed was real but tiny (N graph calls) and bought with a wrong
        answer; the enrichment is what the tool exists for.
        """
        handler = SimilarityHandler()

        code_results = [
            FakeSearchResult(
                fqn=FakeFqn("proj::handler_a"),
                text="class HandlerA: ...",
                score=0.85,
                metadata={"name": "HandlerA", "label": "Class"},
            ),
        ]

        def fake_search(req: Any, **_: Any) -> FakeSearchResponse:
            if req.collection_name == CODE_ELEMENTS:
                return FakeSearchResponse(results=code_results)
            return FakeSearchResponse(results=[])  # nothing written about this description

        vec_stub = AsyncMock()
        vec_stub.search = AsyncMock(side_effect=fake_search)

        graph_stub = _make_graph_stub()

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub", return_value=vec_stub),
            patch("rag_service.enforcement.GraphServiceStub", return_value=graph_stub),
        ):
            result = await handler.find("test-proj", "a handler class", line=NO_SEARCH_LINE)

        assert len(result["results"]) == 1
        assert result["matched_knowledge"] == []
        # The enrichment ran anyway — one graph call per code row.
        assert graph_stub.get_knowledge_for_briefing.await_count == 1

    @pytest.mark.asyncio
    async def test_the_knowledge_search_reads_the_knowledge_collection(self) -> None:
        """The AF-144 regression, pinned on the collection the search is actually sent to.

        Control case included: the code half must keep reading `code_elements`, so a change
        that simply pointed everything at the knowledge collection would fail here too.
        """
        handler = SimilarityHandler()
        seen: list[str] = []

        def fake_search(req: Any, **_: Any) -> FakeSearchResponse:
            seen.append(req.collection_name)
            if req.collection_name == KNOWLEDGE_COLLECTION:
                return FakeSearchResponse(results=[
                    FakeSearchResult(
                        fqn=FakeFqn("proj::knowledge/decision/abc"),
                        text="Why the gateway stays a thin proxy",
                        score=0.71,
                        metadata={"title": "No smart gateway", "type": "decision"},
                    ),
                ])
            return FakeSearchResponse(results=[])

        vec_stub = AsyncMock()
        vec_stub.search = AsyncMock(side_effect=fake_search)

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub", return_value=vec_stub),
            patch("rag_service.enforcement.GraphServiceStub", return_value=_make_graph_stub()),
        ):
            result = await handler.find("test-proj", "a thin api gateway", line=NO_SEARCH_LINE)

        assert KNOWLEDGE_COLLECTION in seen, (
            "the knowledge half searched " + repr(seen) + " — it must read the collection "
            "that holds knowledge, which is the whole of AF-144"
        )
        assert CODE_ELEMENTS in seen, "the code half stopped reading code_elements"
        assert [k["title"] for k in result["matched_knowledge"]] == ["No smart gateway"]

    @staticmethod
    async def _find_answered_by(model: str, knowledge_score: float, code_score: float) -> dict[str, Any]:
        handler = SimilarityHandler()

        def fake_search(req: Any, **_: Any) -> FakeSearchResponse:
            if req.collection_name == KNOWLEDGE_COLLECTION:
                return FakeSearchResponse(results=[FakeSearchResult(
                    fqn=FakeFqn("proj::knowledge/decision/abc"), text="t", score=knowledge_score,
                    metadata={"title": "No smart gateway", "type": "decision"},
                )], model=model)
            return FakeSearchResponse(results=[FakeSearchResult(
                fqn=FakeFqn("proj::python_function/m.f"), text="def f(): ...", score=code_score,
                metadata={"name": "f", "label": "Function"},
            )], model=model)

        vec_stub = AsyncMock()
        vec_stub.search = AsyncMock(side_effect=fake_search)
        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub", return_value=vec_stub),
            patch("rag_service.enforcement.GraphServiceStub", return_value=_make_graph_stub()),
        ):
            return await handler.find("test-proj", "a thin api gateway", line=NO_SEARCH_LINE)

    @pytest.mark.asyncio
    async def test_the_knowledge_floor_is_the_answering_models(self) -> None:
        """ADR-199: 0.70 clears bge-small's relevance floor (0.62) and not e5-large's (0.73). The
        registry says bge for every collection; an answer from e5 is read on e5's scale."""
        on_bge = await self._find_answered_by(BGE_SMALL_EN.name, 0.70, 0.9)
        on_e5 = await self._find_answered_by(MULTILINGUAL_E5_LARGE.name, 0.70, 0.9)

        assert [k["title"] for k in on_bge["matched_knowledge"]] == ["No smart gateway"]
        assert on_e5["matched_knowledge"] == [], "an e5 cosine was cut by bge-small's floor"

    @pytest.mark.asyncio
    async def test_a_code_floor_cuts_only_on_the_model_it_was_measured_on(self) -> None:
        """0.2 is under the code-similarity floor measured on bge-small (0.3); an answer from a
        model nobody measured it on is carried, not cut by another distribution's number."""
        on_bge = await self._find_answered_by(BGE_SMALL_EN.name, 0.9, 0.2)
        on_e5 = await self._find_answered_by(MULTILINGUAL_E5_LARGE.name, 0.9, 0.2)

        assert on_bge["results"] == []
        assert [r["fqn"] for r in on_e5["results"]] == ["proj::python_function/m.f"]

    @pytest.mark.asyncio
    async def test_find_enriches_results_with_detected_patterns(self) -> None:
        """Code results get detected L7 patterns via IMPLEMENTS_PATTERN edges.

        Verifies that `_enrich_with_patterns` runs a single batched
        `_PATTERNS_FOR_ENTITY_CYPHER` query with all code-result FQNs and
        populates `result["patterns"]` from the returned rows. Must be a
        single graph call (UNWIND over $fqns), not N per-result calls,
        to keep latency under the 500ms roadmap target.
        """
        handler = SimilarityHandler()

        code_results = [
            FakeSearchResult(
                fqn=FakeFqn("proj::handler_a"),
                text="class HandlerA: ...",
                score=0.85,
                metadata={"name": "HandlerA", "label": "Class", "path": "a.py"},
            ),
            FakeSearchResult(
                fqn=FakeFqn("proj::handler_b"),
                text="class HandlerB: ...",
                score=0.80,
                metadata={"name": "HandlerB", "label": "Class", "path": "b.py"},
            ),
            FakeSearchResult(
                fqn=FakeFqn("proj::handler_c"),
                text="class HandlerC: ...",
                score=0.75,
                metadata={"name": "HandlerC", "label": "Class", "path": "c.py"},
            ),
        ]

        def fake_search(req: Any, **_: Any) -> FakeSearchResponse:
            if req.collection_name == "code_elements":
                return FakeSearchResponse(results=code_results)
            return FakeSearchResponse(results=[])

        vec_stub = AsyncMock()
        vec_stub.search = AsyncMock(side_effect=fake_search)

        # Batched pattern response: handler_a → two patterns, handler_b → one,
        # handler_c → no rows at all.  DISTINCT is applied in Cypher, but the
        # fake stub returns rows directly and the handler must deduplicate.
        patterns_resp = query_reply(
            {"fqn": "proj::handler_a", "type": "repository"},
            {"fqn": "proj::handler_a", "type": "factory"},
            # Duplicate row — handler must dedupe per-FQN.
            {"fqn": "proj::handler_a", "type": "factory"},
            {"fqn": "proj::handler_b", "type": "singleton"},
        )
        graph_stub = _make_graph_stub(
            query_responses={"IMPLEMENTS_PATTERN": patterns_resp},
        )


        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub", return_value=vec_stub),
            patch("rag_service.enforcement.GraphServiceStub", return_value=graph_stub),
        ):
            result = await handler.find("test-proj", "a handler class", line=NO_SEARCH_LINE)

        assert len(result["results"]) == 3
        by_fqn = {r["fqn"]: r for r in result["results"]}
        assert sorted(by_fqn["proj::handler_a"]["patterns"]) == ["factory", "repository"]
        assert by_fqn["proj::handler_b"]["patterns"] == ["singleton"]
        assert by_fqn["proj::handler_c"]["patterns"] == []

        # Single batched cypher call, not one per result.
        pattern_calls = [
            c for c in graph_stub.query.call_args_list
            if "IMPLEMENTS_PATTERN" in getattr(c[0][0], "cypher", "")
        ]
        assert len(pattern_calls) == 1, (
            f"expected 1 batched pattern query, got {len(pattern_calls)}"
        )
        req = pattern_calls[0][0][0]
        assert "UNWIND" in req.cypher, "pattern enrichment must UNWIND $fqns"
        # gRPC map<string,string> forces JSON encoding; graph-service decodes
        # via _parse_query_params, but the wire value must be a JSON array.
        fqns_param = json.loads(req.parameters["fqns"])
        assert set(fqns_param) == {
            "proj::handler_a", "proj::handler_b", "proj::handler_c",
        }
        assert req.parameters["pid"] == "test-proj"

    @pytest.mark.asyncio
    async def test_find_skips_pattern_enrichment_when_no_results(self) -> None:
        """Empty code results → no pattern query (nothing to enrich)."""
        handler = SimilarityHandler()

        vec_stub = AsyncMock()
        vec_stub.search = AsyncMock(
            return_value=FakeSearchResponse(results=[]),
        )
        graph_stub = _make_graph_stub()


        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.VectorServiceStub", return_value=vec_stub),
            patch("rag_service.enforcement.GraphServiceStub", return_value=graph_stub),
        ):
            result = await handler.find("test-proj", "nothing", line=NO_SEARCH_LINE)

        assert result["results"] == []
        graph_stub.query.assert_not_called()


class TestIntentSemanticMatching:
    """M9 evidence: keyword overlap missed the real conflict and produced a
    false one. Semantic matching must flag 'No smart API gateway' for a
    business-logic-in-gateway intent and stay silent about the unrelated
    container-verification convention despite shared words."""

    @staticmethod
    def _conv(name: str, description: str) -> dict[str, object]:
        return {
            "fqn": f"conv::{name}",
            "name": name,
            "description": description,
            "severity": "must",
            "category": "architecture",
        }

    @pytest.mark.asyncio
    async def test_real_conflict_found_false_one_silent(self) -> None:
        handler = ConventionCheckHandler()
        thin_gateway = self._conv(
            "No smart API gateway",
            "API Gateway must be a thin proxy. Business logic, LLM calls, "
            "domain operations belong in domain services.",
        )
        containers = self._conv(
            "Always verify through project containers, not standalone dev servers",
            "When verifying a service, always rebuild and run the project's "
            "Docker container directly and check the gateway there.",
        )

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_graph_cls.return_value = _make_graph_stub(
                project_conventions=[thin_gateway, containers],
            )
            # Semantic fake: only "business logic" aligns intent and rule;
            # the containers rule shares surface words but no marker.
            mock_vec_cls.return_value = _make_vector_stub(
                embed_markers={"business logic": [1.0, 0.0]},
            )

            result = await handler.check(
                "test-proj",
                paths=["services/api-gateway/src/api_gateway/routes/projects.py"],
                intent="add business logic aggregation directly in the gateway route",
            )

        names = [w["convention_name"] for w in result["warnings"]]
        assert "No smart API gateway" in names
        assert all("containers" not in n for n in names)
        reason = result["warnings"][0]["reason"]
        assert "similarity" in reason
        assert "Conflicting fragment" in reason
        # Since CD-3 the MCP check leaves the project-wide rules out by default, so the warning may
        # not promise a block "above": it names where the rule is in either case.
        assert "block above" not in reason, reason
        assert "list_conventions()" in reason, reason

    @pytest.mark.asyncio
    async def test_embed_failure_fails_open(self) -> None:
        handler = ConventionCheckHandler()
        conv = self._conv("some-rule", "Something must not happen here.")

        with (
            patch("rag_service.enforcement.create_stub", _fake_create_stub),
            patch("rag_service.enforcement.GraphServiceStub") as mock_graph_cls,
            patch("rag_service.enforcement.VectorServiceStub") as mock_vec_cls,
        ):
            mock_graph_cls.return_value = _make_graph_stub(
                project_conventions=[conv],
            )
            stub = _make_vector_stub()
            stub.embed = AsyncMock(side_effect=RuntimeError("embedder down"))
            mock_vec_cls.return_value = stub

            result = await handler.check(
                "test-proj", paths=["x.py"], intent="do something must not",
            )

        assert result["warnings"] == []
