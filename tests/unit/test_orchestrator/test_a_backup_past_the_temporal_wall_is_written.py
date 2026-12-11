"""A project whose knowledge is past Temporal's 2 MiB payload wall is still backed up.

The on-mutation backup (`ApocExportDebouncerWorkflow`, ADR-023) passed the project's whole subgraph and then
the bundle's bytes between four activities. Temporal refuses a payload past 2 MiB ("Complete result exceeds
size limit"), and ai_council's knowledge is ~55 M characters (2026-12-03), so the backup could finish only for
a project with almost nothing in it (`knowledge/note/e059226cb21e4289ad48662d14b0ac97`). A fire is now one
activity, `export_project_bundle`, that returns a receipt.

Driven on a real Temporal server (`WorkflowEnvironment.start_local`), whose wall is the stand's: a test server
that accepted any payload could not tell the two versions apart. The control arm runs the four-step chain
(`_ONE_ACTIVITY_PATCH` answered ``False``, as for a history recorded before it) on the same server and the same
project, and must be refused there — otherwise this file proves nothing about the wall.

What it does not see: the graph, state-service and object storage are stood in for; the subgraph read, the
authors and the project's name come from fakes, and the bundle goes to the filesystem sink.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.export import ExportSource, RawKnowledgeEntry
from ai_council_shared.export.queries import SubgraphExportResult
from ai_council_shared.workflows import ApocExportDebouncerInput
from orchestrator_service.activities import build_export_bundle as build_module
from orchestrator_service.activities import export_bundle as bundle_module
from orchestrator_service.activities import export_subgraph as subgraph_module
from orchestrator_service.activities import resolve_authors as authors_module
from orchestrator_service.config import settings
from orchestrator_service.workflows import apoc_export_debouncer as debouncer
from temporalio import workflow
from temporalio.client import WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from tests.waiting import wait_until_awaited

_QUEUE = "backup-past-the-wall"
_PID = "11111111-2222-3333-4444-555555555555"
WALL_BYTES = 2 * 1024 * 1024
#: Entries of 100 KB each: 3 MiB of knowledge, past the wall by half, far under ai_council's real size.
_ENTRIES = 30
_BODY = "x" * 100_000


def _subgraph() -> SubgraphExportResult:
    entries = [
        RawKnowledgeEntry(
            fqn=f"{_PID}::knowledge/note/n{i}", type="note", title=f"note {i}", content=_BODY,
            format="markdown", tags="[]", affected_patterns="[]", author_ids="[]",
            created_at="2026-12-03T00:00:00+00:00", updated_at="2026-12-03T00:00:00+00:00",
        )
        for i in range(_ENTRIES)
    ]
    return SubgraphExportResult(conventions=[], knowledge_entries=entries)


@pytest.fixture
def stood_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """The graph, state-service and storage of both roads replaced; the bundle lands under the returned dir."""

    async def read(_project_id: str, **_kw: Any) -> SubgraphExportResult:  # noqa: ANN401
        return _subgraph()

    async def source(project_id: str) -> ExportSource:
        return ExportSource(project_id=project_id, project_name="big", canonical_url="local://big", repositories=())

    async def emails(_ids: list[str]) -> dict[str, str]:
        return {}

    for module in (subgraph_module, bundle_module):
        monkeypatch.setattr(module, "read_export_subgraph", read)
    for module in (build_module, bundle_module):
        monkeypatch.setattr(module, "project_source", source)
    for module in (authors_module, bundle_module):
        monkeypatch.setattr(module, "emails_of", emails)
    monkeypatch.setattr(settings, "apoc_export_bucket", "")
    monkeypatch.setattr(settings, "apoc_export_local_dir", str(tmp_path))
    monkeypatch.setattr(debouncer, "_DEBOUNCE_SECONDS", 0.2)
    yield tmp_path


async def _fire(env: WorkflowEnvironment, name: str) -> WorkflowHandle[Any, Any]:
    handle = await env.client.start_workflow(
        debouncer.ApocExportDebouncerWorkflow.run,
        ApocExportDebouncerInput(project_id=_PID, exporter_version="test"),
        id=f"apoc-export-{name}", task_queue=_QUEUE,
    )
    await handle.signal(debouncer.ApocExportDebouncerWorkflow.mutation)
    return handle


def _worker(env: WorkflowEnvironment) -> Worker:
    return Worker(
        env.client, task_queue=_QUEUE, workflows=[debouncer.ApocExportDebouncerWorkflow],
        activities=[
            subgraph_module.export_convention_knowledge_subgraph, authors_module.resolve_authors_to_emails,
            build_module.build_export_bundle, debouncer.upload_export_bundle, bundle_module.export_project_bundle,
        ],
        # Unsandboxed so the patched debounce window and fakes are the ones the workflow sees.
        workflow_runner=UnsandboxedWorkflowRunner(),
    )


async def _history(handle: WorkflowHandle[Any, Any]) -> list[dict[str, Any]]:
    history = await handle.fetch_history()
    return json.loads(history.to_json())["events"]


async def _until(handle: WorkflowHandle[Any, Any], done: Any, timeout: float = 90) -> list[dict[str, Any]]:  # noqa: ANN401
    """The history that satisfied ``done`` — the accepted reading itself, not a later fetch."""
    accepted: list[list[dict[str, Any]]] = []

    async def satisfied() -> bool:
        events = await _history(handle)
        if done(events):
            accepted.append(events)
        return bool(accepted)

    await wait_until_awaited(satisfied, "the workflow history to show the export's outcome", budget_s=timeout)
    return accepted[0]


#: How the wall answers: the server's words ("Complete result exceeds size limit", the stand) or the SDK's, which
#: checks the server's limit before it sends (`PayloadsTooLarge`, TMPRL1103 — this test's server).
_WALL_WORDS = ("size limit", "PayloadsTooLarge")


def _refused_by_size(events: list[dict[str, Any]]) -> bool:
    key = "activityTaskFailedEventAttributes"
    failed = [json.dumps(event[key]) for event in events if key in event]
    return any(word in text for text in failed for word in _WALL_WORDS)


def _largest_payload(events: list[dict[str, Any]]) -> int:
    import base64  # noqa: PLC0415 — only this reading needs it

    sizes = [0]
    for event in events:
        for key in ("activityTaskScheduledEventAttributes", "activityTaskCompletedEventAttributes"):
            attrs = event.get(key) or {}
            for field in ("input", "result"):
                payloads = (attrs.get(field) or {}).get("payloads", [])
                sizes.append(sum(len(base64.b64decode(p.get("data", ""))) for p in payloads))
    return max(sizes)


async def test_a_backup_past_the_wall_is_written_and_no_payload_reaches_it(stood_in: Path) -> None:
    async with await WorkflowEnvironment.start_local() as env, _worker(env):
        handle = await _fire(env, "one-activity")
        written = lambda _e: any(stood_in.rglob("*.json"))  # noqa: E731
        events = await _until(handle, written)
        await handle.terminate("test done")

    bundles = list(stood_in.rglob("*.json"))
    assert len(bundles) == 1
    assert bundles[0].stat().st_size > WALL_BYTES, "the project is not past the wall — the test proves nothing"
    assert len(json.loads(bundles[0].read_text())["knowledge_entries"]) == _ENTRIES
    assert _largest_payload(events) < 4096, "the bundle or the subgraph crossed an activity boundary"


async def test_the_four_step_chain_is_refused_by_the_same_server(
    stood_in: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: what a fire was before the patch. Its subgraph result is past the wall, and the server
    says so — the instrument above can see the wall it claims the new road stays under."""
    monkeypatch.setattr(workflow, "patched", lambda _patch_id: False)
    async with await WorkflowEnvironment.start_local() as env, _worker(env):
        handle = await _fire(env, "four-steps")
        events = await _until(handle, _refused_by_size)
        await handle.terminate("test done")

    assert _refused_by_size(events)
    assert not list(stood_in.rglob("*.json")), "the chain wrote a bundle past the wall"
