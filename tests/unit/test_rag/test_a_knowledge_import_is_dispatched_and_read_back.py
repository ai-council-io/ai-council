"""A knowledge import (and a copy) answers with a run at once, and the run is read back (ADR-215).

Until 2026-10-23 `ImportProjectKnowledge` carried the import's answer on its own call, under the
gateway's 570 s transport deadline: 3 361 entries were cut at 569 s and the person read
"DEADLINE_EXCEEDED without saying why". These tests drive the REAL servicer and the REAL registry;
only the import itself is a stand-in, held open by an event so the test decides when it ends.

Seen red on the synchronous servicer: `test_the_call_answers_before_the_import_ends` timed out
waiting for the call to return.
"""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    CopyProjectSelectionRequest,
    CopyProjectSelectionResult,
    GetKnowledgeImportRunRequest,
    ImportProjectKnowledgeRequest,
    ImportProjectKnowledgeResult,
    KnowledgeImportRun,
    KnowledgeImportRunState,
)
from ai_council_shared.export import ExportSource, build_export_envelope
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.copy_project_selection import CopyOutcome, CopySelectionError
from rag_service.export_project_knowledge import ExportFailedError, ProjectNotFoundError
from rag_service.import_project_knowledge import ImportFailedError, ImportProgress, ImportResult
from rag_service.knowledge_import_rpcs import CARRIED_BY_THE_COPY, result_to_proto
from rag_service.servicer import RagServiceImpl

TGT = "tgt-pid"
SRC = "src-pid"


def _bundle() -> bytes:
    return build_export_envelope(
        source=ExportSource(
            project_id=SRC, project_name="Src", canonical_url="https://example.test/src", repositories=(),
        ),
        exporter_mode="user_export", exporter_version="0.1.0",
        exported_at=datetime(2026, 10, 23, tzinfo=UTC),
        conventions=[], knowledge_entries=[], author_resolver=lambda ids: dict.fromkeys(ids, ""),
    )


class _HeldImport:
    """An import that reports progress, then waits until the test releases it."""

    def __init__(self, *, fails_with: Exception | None = None) -> None:
        self.release = asyncio.Event()
        self.calls = 0
        self.fails_with = fails_with

    async def __call__(self, **kwargs: Any) -> ImportResult:
        self.calls += 1
        progress: ImportProgress = kwargs["progress"]
        progress.phase, progress.total, progress.done = "importing", 10, 4
        await self.release.wait()
        if self.fails_with is not None:
            raise self.fails_with
        progress.done, progress.phase = 10, "done"
        return ImportResult(imported_knowledge=10, relinked_knowledge=7, knowledge_links=19)


def _servicer() -> RagServiceImpl:
    return RagServiceImpl(inner=MagicMock())


async def _start(servicer: RagServiceImpl, project_id: str = TGT) -> KnowledgeImportRun:
    return await asyncio.wait_for(
        servicer.import_project_knowledge(ImportProjectKnowledgeRequest(project_id=project_id, bundle=_bundle())),
        timeout=2,
    )


async def _read(servicer: RagServiceImpl, run_id: str, project_id: str = TGT) -> KnowledgeImportRun:
    return await servicer.get_knowledge_import_run(
        GetKnowledgeImportRunRequest(project_id=project_id, run_id=run_id),
    )


async def _finished(servicer: RagServiceImpl, run_id: str) -> KnowledgeImportRun:
    await servicer._knowledge_imports.wait(run_id)
    return await _read(servicer, run_id)


def _held(held: _HeldImport) -> Any:
    return patch("rag_service.knowledge_import_rpcs.import_project_knowledge", new=held)


@pytest.mark.asyncio
class TestAnImportIsDispatched:
    async def test_the_call_answers_before_the_import_ends(self) -> None:
        held = _HeldImport()
        with _held(held):
            servicer = _servicer()
            run = await _start(servicer)
            assert run.state == KnowledgeImportRunState.RUNNING
            assert run.run_id
            assert run.kind == "import"
            assert run.result is None
            held.release.set()
            await servicer._knowledge_imports.wait(run.run_id)

    async def test_a_running_import_says_how_far_it_has_got(self) -> None:
        held = _HeldImport()
        with _held(held):
            servicer = _servicer()
            run = await _start(servicer)
            await asyncio.sleep(0)
            read = await _read(servicer, run.run_id)
            assert (read.state, read.phase, read.entries_done, read.entries_total) == (
                KnowledgeImportRunState.RUNNING, "importing", 4, 10,
            )
            held.release.set()
            await servicer._knowledge_imports.wait(run.run_id)

    async def test_a_finished_import_is_read_back_with_what_it_did(self) -> None:
        held = _HeldImport()
        with _held(held):
            servicer = _servicer()
            run = await _start(servicer)
            held.release.set()
            done = await _finished(servicer, run.run_id)
        assert done.state == KnowledgeImportRunState.COMPLETED
        assert (done.entries_done, done.entries_total, done.phase) == (10, 10, "done")
        assert done.result is not None
        bound = (done.result.imported_knowledge, done.result.relinked_knowledge, done.result.knowledge_links)
        assert bound == (10, 7, 19)
        assert done.copy is None

    async def test_an_import_that_stops_names_its_cause(self) -> None:
        held = _HeldImport(fails_with=ImportFailedError("graph.ImportKnowledge('t::k') failed: unavailable"))
        with _held(held):
            servicer = _servicer()
            run = await _start(servicer)
            held.release.set()
            done = await _finished(servicer, run.run_id)
        assert done.state == KnowledgeImportRunState.FAILED
        assert done.failure_reason == (
            "the knowledge import did not complete: graph.ImportKnowledge('t::k') failed: unavailable"
        )
        assert done.result is None
        # What it got through before it stopped stays readable: a repeat skips those as unchanged.
        assert done.entries_done == 4

    async def test_the_same_bundle_while_it_runs_re_attaches(self) -> None:
        held = _HeldImport()
        with _held(held):
            servicer = _servicer()
            first = await _start(servicer)
            again = await _start(servicer)
            assert again.run_id == first.run_id
            held.release.set()
            await servicer._knowledge_imports.wait(first.run_id)
        assert held.calls == 1

    async def test_another_project_reads_no_such_run(self) -> None:
        held = _HeldImport()
        with _held(held):
            servicer = _servicer()
            run = await _start(servicer)
            other = await _read(servicer, run.run_id, project_id="someone-else")
            assert other.state == KnowledgeImportRunState.UNKNOWN
            assert other.run_id == ""
            held.release.set()
            await servicer._knowledge_imports.wait(run.run_id)

    async def test_an_unknown_run_reads_unknown(self) -> None:
        assert (await _read(_servicer(), "nope")).state == KnowledgeImportRunState.UNKNOWN


@pytest.mark.asyncio
class TestWhatIsRefusedAtTheCall:
    async def test_a_bundle_that_does_not_parse_is_refused_and_starts_nothing(self) -> None:
        held = _HeldImport()
        with _held(held):
            servicer = _servicer()
            with pytest.raises(GRPCError) as exc:
                await servicer.import_project_knowledge(
                    ImportProjectKnowledgeRequest(project_id=TGT, bundle=b"{not json"),
                )
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT
        assert exc.value.message and exc.value.message.startswith("InvalidJSON: ")
        assert held.calls == 0
        assert servicer._knowledge_imports.running(TGT) == []

    async def test_an_import_without_a_project_is_refused(self) -> None:
        with pytest.raises(GRPCError) as exc:
            await _servicer().import_project_knowledge(ImportProjectKnowledgeRequest(project_id="", bundle=_bundle()))
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT

    @pytest.mark.parametrize(
        ("source", "target", "conventions", "said"),
        [
            ("p", "p", ["p::convention/a"], "itself"),
            (SRC, TGT, [], "empty"),
            ("", TGT, ["x::convention/a"], "required"),
        ],
    )
    async def test_an_unusable_copy_is_refused_before_a_run_exists(
        self, source: str, target: str, conventions: list[str], said: str,
    ) -> None:
        servicer = _servicer()
        with pytest.raises(GRPCError) as exc:
            await servicer.copy_project_selection(CopyProjectSelectionRequest(
                source_project_id=source, target_project_id=target, convention_fqns=conventions,
            ))
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT
        assert exc.value.message and said in exc.value.message
        assert servicer._knowledge_imports.running(target) == []


@pytest.mark.asyncio
async def test_a_copy_is_dispatched_and_read_back_with_its_own_outcome() -> None:
    release = asyncio.Event()

    async def held_copy(selection: Any, *, progress: ImportProgress) -> CopyOutcome:
        assert selection.target_project_id == TGT
        progress.total = 3
        await release.wait()
        progress.done = 3
        return CopyOutcome(copied=2, adopted=1, imported=ImportResult(imported_conventions=3, convention_links=5))

    with patch("rag_service.knowledge_import_rpcs.copy_selection", new=held_copy):
        servicer = _servicer()
        run = await asyncio.wait_for(servicer.copy_project_selection(CopyProjectSelectionRequest(
            source_project_id=SRC, target_project_id=TGT, convention_fqns=[f"{SRC}::convention/a"],
        )), timeout=2)
        assert (run.state, run.kind) == (KnowledgeImportRunState.RUNNING, "copy")
        release.set()
        done = await _finished(servicer, run.run_id)
    assert done.state == KnowledgeImportRunState.COMPLETED
    assert done.copy is not None and (done.copy.copied, done.copy.adopted) == (2, 1)
    assert done.result is not None and done.result.convention_links == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "status"),
    [
        (CopySelectionError("cannot copy a project's selection onto itself"), GRPCStatus.INVALID_ARGUMENT),
        (ProjectNotFoundError("project src-pid not found"), GRPCStatus.NOT_FOUND),
        (ExportFailedError("graph-service classify failed: down"), GRPCStatus.UNAVAILABLE),
        (ImportFailedError("state-service could not name the target project's repositories"), GRPCStatus.UNAVAILABLE),
    ],
)
async def test_a_preview_answers_its_refusal_as_a_status(raised: Exception, status: GRPCStatus) -> None:
    async def refusing(*_args: Any, **_kwargs: Any) -> Any:
        raise raised

    with patch("rag_service.knowledge_import_rpcs.preview_selection_copy", new=refusing), \
            pytest.raises(GRPCError) as exc:
        await _servicer().preview_project_selection_copy(CopyProjectSelectionRequest(
            source_project_id=SRC, target_project_id=TGT, convention_fqns=[f"{SRC}::convention/a"],
        ))
    assert exc.value.status == status
    assert exc.value.message == str(raised)


# ---------------------------------------------------------------------------
# The wire carries what the import produced — derived from the producer, not listed
# ---------------------------------------------------------------------------


def _wire_fields(cls: type) -> set[str]:
    return {f.name for f in dataclasses.fields(cls)}


def test_every_field_the_import_produces_crosses_the_wire_or_rides_with_the_copy() -> None:
    produced = _wire_fields(ImportResult)
    on_the_wire = _wire_fields(ImportProjectKnowledgeResult)
    assert produced - CARRIED_BY_THE_COPY == on_the_wire, (
        f"produced, not on the wire: {sorted(produced - CARRIED_BY_THE_COPY - on_the_wire)}; "
        f"on the wire, never produced: {sorted(on_the_wire - produced)}"
    )
    # What the import's own result leaves out, the copy's carries.
    copy_fields = _wire_fields(CopyProjectSelectionResult)
    assert {name.split("_")[0] for name in CARRIED_BY_THE_COPY} <= copy_fields


def test_every_produced_value_arrives_by_value() -> None:
    """Each field set to a value of its own, so a field copied into the wrong slot shows."""
    values: dict[str, Any] = {}
    for i, f in enumerate(dataclasses.fields(ImportResult), start=1):
        if f.name == "repository_renames":
            values[f.name] = {"keycloak": "keycloak-bench"}
        elif f.name == "unmapped_repositories":
            values[f.name] = ("docs",)
        elif f.name == "repositories_named":
            values[f.name] = True
        else:
            values[f.name] = i
    wire = result_to_proto(ImportResult(**values))
    for name, value in values.items():
        if name in CARRIED_BY_THE_COPY:
            continue
        expected = list(value) if isinstance(value, tuple) else value
        assert getattr(wire, name) == expected, name

