"""A knowledge import at ten times the largest bundle measured answers at once and finishes whole.

Volume from `tests/scale_profile.py` (the keycloak bundle, 2026-10-23) times `HEADROOM`: 33 680
knowledge entries, 270 rules, 580 610 documents read as evidence, 83 820 patterns — all naming the
source repository `keycloak`, imported into a project whose repository is `keycloak-bench`.

What grows with the bundle, and what holds it:

* the import's own length — one graph call per entry. The call that starts it does not wait for
  it: the graph stand-in below is HELD until the call has answered, so an import that ran inside
  its call would never answer (that is the code before ADR-215, which a transport deadline cut at
  569 s on a tenth of this volume);
* the repository translation — every pattern of every entry, read against that entry's documents;
* the question to the target about what the bundle cannot settle — 13 080 readings of cited paths
  here, sent in slices the server accepts (`TARGET_REACH_SLICE`); a stand-in that refuses a larger
  request, as graph-service does, leaves every one of them in both readings;
* the answer a poll carries — counts and repository names, the same size at any volume.

Seen red with the dispatch reverted (the servicer awaiting the import in the call): the call does
not answer within its bound. Seen red with the readings sent in one request: the stand-in refuses
it and 6 540 cited paths keep both readings.
"""
from __future__ import annotations

import asyncio
import functools
import json
from datetime import UTC, datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    CountPatternReachRequest,
    CountPatternReachResponse,
    GraphServiceStub,
    ImportConventionRequest,
    ImportConventionResponse,
    ImportKnowledgeRequest,
    ImportKnowledgeResponse,
    PatternReachCount,
)
from ai_council_proto.ai_council.rag.v1 import (
    GetKnowledgeImportRunRequest,
    ImportProjectKnowledgeRequest,
    KnowledgeImportRunState,
)
from ai_council_proto.ai_council.state.v1 import GetProjectResponse, Project, Repository
from ai_council_shared.export import (
    TARGET_REACH_SLICE,
    ExportRepository,
    ExportSource,
    RawConvention,
    RawKnowledgeEntry,
    build_export_envelope,
)
from grpclib import GRPCError
from grpclib.const import Status
from rag_service import import_project_knowledge as import_module
from rag_service.import_project_knowledge import ImportServices
from rag_service.servicer import RagServiceImpl

from tests.scale_profile import (
    HEADROOM,
    IMPORT_BUNDLE_CONVENTIONS,
    IMPORT_BUNDLE_DOCUMENTS,
    IMPORT_BUNDLE_ENTRIES,
    IMPORT_BUNDLE_PATTERNS,
    IMPORT_BUNDLE_READINGS_TO_JUDGE,
)

SRC = "11111111-1111-1111-1111-111111111111"
TGT = "22222222-2222-2222-2222-222222222222"
ENTRIES = IMPORT_BUNDLE_ENTRIES * HEADROOM
RULES = IMPORT_BUNDLE_CONVENTIONS * HEADROOM
DOCS_PER_ENTRY = round(IMPORT_BUNDLE_DOCUMENTS / IMPORT_BUNDLE_ENTRIES)
PATTERNS_PER_ENTRY = round(IMPORT_BUNDLE_PATTERNS / IMPORT_BUNDLE_ENTRIES)
#: Entries carrying one cited path the bundle cannot settle: two readings each.
CITING = IMPORT_BUNDLE_READINGS_TO_JUDGE * HEADROOM // 2

#: How long the starting call may take. It parses the bundle and starts a task — seconds at this
#: volume — while the import itself cannot finish until the call has answered.
CALL_BOUND_S = 60.0


def _entry(i: int) -> RawKnowledgeEntry:
    module = f"keycloak/services/m{i}"
    return RawKnowledgeEntry(
        fqn=f"{SRC}::knowledge/note/{i:08d}",
        type="note",
        title=f"entry {i}",
        content="c",
        format="markdown",
        tags="[]",
        affected_patterns=json.dumps([f"file/{module}/F{p}" for p in range(PATTERNS_PER_ENTRY)]),
        author_ids="[]",
        created_at="2026-10-23T00:00:00Z",
        updated_at="2026-10-23T00:00:00Z",
        deleted_at="",
        is_draft="",
        draft_owner_id="",
        documents=[f"{SRC}::file/{module}/F{d}.java" for d in range(DOCS_PER_ENTRY)],
        provenance_files=json.dumps([f"{module}/Cited.java"] if i < CITING else []),
    )


def _rule(i: int) -> RawConvention:
    return RawConvention(
        fqn=f"{SRC}::convention/rule-{i}",
        name=f"rule {i}", description="d", severity="must", category="architecture",
        binding_conditions="", scope="entity", enabled="true", author_ids="[]",
        created_at="2026-10-23T00:00:00Z", updated_at="2026-10-23T00:00:00Z",
        is_draft="", draft_owner_id="", bindings=[],
    )


@pytest.fixture(scope="module")
def bundle() -> bytes:
    return build_export_envelope(
        source=ExportSource(
            project_id=SRC, project_name="keycloak", canonical_url="https://github.com/keycloak/keycloak.git",
            repositories=(ExportRepository(name="keycloak", canonical_url="https://github.com/keycloak/keycloak.git"),),
        ),
        exporter_mode="user_export", exporter_version="0.1.0",
        exported_at=datetime(2026, 10, 23, tzinfo=UTC),
        conventions=[_rule(i) for i in range(RULES)],
        knowledge_entries=[_entry(i) for i in range(ENTRIES)],
        author_resolver=lambda ids: dict.fromkeys(ids, ""),
    )


class _Graph:
    """Answers every import as written and bound — but only once released."""

    def __init__(self) -> None:
        self.released = asyncio.Event()
        self.knowledge = 0
        self.sample: ImportKnowledgeRequest | None = None
        self.reach_sizes: list[int] = []

    async def count_pattern_reach(
        self, req: CountPatternReachRequest, *, timeout: float | None = None,
    ) -> CountPatternReachResponse:
        """As graph-service: a request past the slice is refused; the target holds the renamed paths."""
        del timeout
        if len(req.patterns) > TARGET_REACH_SLICE:
            raise GRPCError(Status.INVALID_ARGUMENT, f"{len(req.patterns)} patterns in one request")
        self.reach_sizes.append(len(req.patterns))
        return CountPatternReachResponse(
            counted=[PatternReachCount(pattern=p, entities=int(p.startswith("keycloak-bench/"))) for p in req.patterns],
            holds_code=True,
        )

    async def import_convention(self, req: ImportConventionRequest) -> ImportConventionResponse:
        await self.released.wait()
        return ImportConventionResponse(final_fqn=req.target_fqn, relinked=False)

    async def import_knowledge(self, req: ImportKnowledgeRequest) -> ImportKnowledgeResponse:
        await self.released.wait()
        self.knowledge += 1
        self.sample = self.sample or req
        return ImportKnowledgeResponse(final_fqn=req.target_fqn, relinked=True, link_count=DOCS_PER_ENTRY)


def _services(graph: _Graph) -> ImportServices:
    state = MagicMock()
    state.get_project = AsyncMock(return_value=GetProjectResponse(
        project=Project(id=TGT, repositories=[Repository(name="keycloak-bench")]),
    ))
    indexer = MagicMock()
    indexer.index = AsyncMock(return_value="point")
    stub = cast("GraphServiceStub", graph)  # the stand-in answers the three calls the import makes
    return ImportServices(graph=lambda: (stub, MagicMock()), state=lambda: (state, MagicMock()), indexer=indexer)


@pytest.mark.asyncio
async def test_ten_times_keycloak_answers_at_once_and_imports_every_entry(bundle: bytes) -> None:
    graph = _Graph()
    real_import = functools.partial(import_module.import_project_knowledge, services=_services(graph))
    with patch("rag_service.knowledge_import_rpcs.import_project_knowledge", new=real_import):
        servicer = RagServiceImpl(inner=MagicMock())
        started = await asyncio.wait_for(
            servicer.import_project_knowledge(ImportProjectKnowledgeRequest(project_id=TGT, bundle=bundle)),
            timeout=CALL_BOUND_S,
        )
        assert started.state == KnowledgeImportRunState.RUNNING
        graph.released.set()
        await servicer._knowledge_imports.wait(started.run_id)
        done = await servicer.get_knowledge_import_run(
            GetKnowledgeImportRunRequest(project_id=TGT, run_id=started.run_id),
        )

    assert done.state == KnowledgeImportRunState.COMPLETED, done.failure_reason
    assert (done.entries_done, done.entries_total) == (ENTRIES + RULES, ENTRIES + RULES)
    assert done.result is not None
    assert (done.result.imported_knowledge, done.result.imported_conventions) == (ENTRIES, RULES)
    assert graph.knowledge == ENTRIES
    assert (done.result.relinked_knowledge, done.result.knowledge_links) == (ENTRIES, ENTRIES * DOCS_PER_ENTRY)
    # Every pattern was renamed by the evidence its own documents carried — none kept both readings.
    assert done.result.repository_renames == {"keycloak": "keycloak-bench"}
    assert done.result.references_rewritten >= ENTRIES * PATTERNS_PER_ENTRY
    assert done.result.references_kept_both == 0
    # The target was asked about every cited path, in slices it accepts, and settled each one.
    assert sum(graph.reach_sizes) == IMPORT_BUNDLE_READINGS_TO_JUDGE * HEADROOM
    assert max(graph.reach_sizes) <= TARGET_REACH_SLICE
    assert graph.sample is not None
    assert all(p.startswith("file/keycloak-bench/") for p in json.loads(graph.sample.affected_patterns))
    # The poll's answer does not grow with the bundle: counts and repository names.
    assert len(bytes(done)) < 4096
