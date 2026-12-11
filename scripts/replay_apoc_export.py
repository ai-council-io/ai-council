"""The replay pair of the on-mutation backup's fire — one activity, or the four-step chain before it.

A recorder of its own, beside `gen-replay-history.py` (which stands at its recorded size and takes no more
scenarios). ``ApocExportDebouncerWorkflow`` runs for a project's lifetime, so a
deploy finds it mid-history; a history recorded by the code before ``apoc-export-in-one-activity`` must
still replay.

``apoc-export-one-activity`` — one fire by this tree: the marker and ``export_project_bundle``, nothing else.

``apoc-export-four-steps`` — one fire by the code from BEFORE the patch, which can only be recorded from a
tree without it::

    git worktree add <dir> <commit before the patch>
    PYTHONPATH=<dir>/services/orchestrator/src uv run python scripts/replay_apoc_export.py \\
        --scenario apoc-export-four-steps \\
        --out tests/unit/test_orchestrator/replay_histories/apoc_export_four_steps_legacy.json

The fakes answer by activity NAME, so one set records both trees. Each run fires once (a signal, the
debounce window skipped) and is terminated: the workflow never ends on its own.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

ONE_ACTIVITY = "apoc-export-one-activity"
FOUR_STEPS = "apoc-export-four-steps"
SCENARIOS = (ONE_ACTIVITY, FOUR_STEPS)
#: Spelled here, not imported: the legacy history is recorded from a tree that has no such names.
_PATCH = "apoc-export-in-one-activity"
_FOUR = ["export_convention_knowledge_subgraph", "resolve_authors_to_emails", "build_export_bundle",
         "upload_export_bundle"]
_QUEUE = "replay-apoc-export"
_PID = "replay-project"
_UPLOAD = {"object_key": "k", "bucket": "b", "etag": "", "version_id": "", "size_bytes": 2}


@activity.defn(name="export_convention_knowledge_subgraph")
async def _subgraph(project_id: str) -> dict[str, Any]:
    entry = {"fqn": f"{project_id}::knowledge/note/n", "type": "note", "title": "t", "content": "c",
             "format": "markdown", "tags": "[]", "affected_patterns": "[]", "author_ids": '["u1"]',
             "created_at": "2026-12-03T00:00:00+00:00", "updated_at": "2026-12-03T00:00:00+00:00"}
    return {"conventions": [], "knowledge_entries": [entry]}


@activity.defn(name="resolve_authors_to_emails")
async def _authors(author_ids: list[str]) -> dict[str, str]:
    return dict.fromkeys(author_ids, "a@example.com")


@activity.defn(name="build_export_bundle")
async def _bundle(*_args: Any) -> bytes:  # noqa: ANN401 — the legacy signature, answered by name
    return b"{}"


@activity.defn(name="upload_export_bundle")
async def _upload(project_id: str, bundle: bytes, exported_at_iso: str) -> dict[str, Any]:
    return _UPLOAD


@activity.defn(name="export_project_bundle")
async def _one(project_id: str, exported_at: datetime, exporter_version: str) -> dict[str, Any]:
    return {"conventions": 0, "knowledge_entries": 1, "upload": _UPLOAD}


def _scheduled(history: Any) -> list[str]:  # noqa: ANN401
    events = history.to_json_dict()["events"]
    return [e["activityTaskScheduledEventAttributes"]["activityType"]["name"]
            for e in events if "activityTaskScheduledEventAttributes" in e]


def _marked(history: Any) -> bool:  # noqa: ANN401
    """Whether the history records `_PATCH`: a marker's details are payloads, base64 in the JSON."""
    for event in history.to_json_dict()["events"]:
        details = (event.get("markerRecordedEventAttributes") or {}).get("details") or {}
        for value in details.values():
            for payload in value.get("payloads", []):
                if _PATCH in base64.b64decode(payload.get("data", "")).decode("utf-8", "replace"):
                    return True
    return False


def _check(scenario: str, history: Any) -> None:  # noqa: ANN401
    """Refuse a history that is not the one its name says: the fixture is a claim about a tree."""
    scheduled, marked = _scheduled(history), _marked(history)
    want = (["export_project_bundle"], True) if scenario == ONE_ACTIVITY else (_FOUR, False)
    if (scheduled, marked) != want:
        raise SystemExit(f"{scenario}: recorded {scheduled}, marker {marked}; want {want[0]}, marker {want[1]}")


async def generate(scenario: str, out: Path) -> None:
    from ai_council_shared.workflows import ApocExportDebouncerInput  # noqa: PLC0415 — the tree under PYTHONPATH
    from orchestrator_service.workflows.apoc_export_debouncer import (  # noqa: PLC0415
        ApocExportDebouncerWorkflow,
    )

    async with await WorkflowEnvironment.start_time_skipping() as env, Worker(
        env.client, task_queue=_QUEUE, workflows=[ApocExportDebouncerWorkflow],
        activities=[_subgraph, _authors, _bundle, _upload, _one],
    ):
        handle = await env.client.start_workflow(
            ApocExportDebouncerWorkflow.run, ApocExportDebouncerInput(project_id=_PID),
            id=f"replay-{scenario}", task_queue=_QUEUE,
        )
        await handle.signal(ApocExportDebouncerWorkflow.mutation)
        await env.sleep(60)
        await handle.terminate("fixture recorded")
        history = await handle.fetch_history()
    _check(scenario, history)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


def main() -> None:
    import argparse  # noqa: PLC0415 — only the command line needs it
    import asyncio  # noqa: PLC0415

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", required=True, choices=SCENARIOS)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    asyncio.run(generate(args.scenario, args.out))


if __name__ == "__main__":
    main()
