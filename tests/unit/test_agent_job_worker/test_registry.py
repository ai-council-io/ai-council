"""Unit tests for the host-activity registry auto-discovery (ADR-055)."""
from __future__ import annotations

import pytest
from agent_job_worker import registry
from agent_job_worker.registry import (
    collect_host_activities,
    register_host_activity,
)


def test_discovers_the_jobs_of_the_activities_package() -> None:
    activities = collect_host_activities()
    names = {getattr(a, "__name__", "") for a in activities}
    # Each job registers itself via the decorator on import.
    assert {"run_ticket_distill", "run_review_group", "run_suggest_branch_name"} <= names


def test_register_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    async def sample() -> None: ...

    # A copy of the process-wide list, taken after every job module has imported: `sample` is no
    # activity, and left in the real list it fails any later test in this process that reads the
    # activities' Temporal definitions (seen under `-n 4`, where the order is not the file order).
    monkeypatch.setattr(registry, "_HOST_ACTIVITIES", list(collect_host_activities()))

    register_host_activity(sample)
    register_host_activity(sample)
    assert collect_host_activities().count(sample) == 1
