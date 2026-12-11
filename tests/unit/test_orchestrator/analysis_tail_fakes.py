"""The tail steps of ``AnalyzeProjectWorkflow``, faked once for every file that runs it.

Steps 1.5 and 2.5–2.8 are each wrapped in their own ``except Exception`` and declared
non-critical, because none of them should be able to fail an analysis. That same swallow is
what made them invisible in tests: a file that ran the workflow without registering them saw
"activity not registered", the step ate it, and the run reported ``completed``. Five files
did exactly that — including the two whose names say *clone_e2e* and *full_pipeline* —
and between them they were skipping language back-fill, edge versioning, the batch
watermark, the branch sweep and external-source resolution while claiming to exercise the
pipeline end to end (audit AF-203).

``conftest.py``'s ``_a_swallowed_step_is_a_failed_test`` now makes that loud everywhere in
this directory. This module is the other half: the fakes it takes to answer it, in one place
rather than five, so a step added to the tail tomorrow is registered once.

Each fake returns the REAL result type with the real shape. That is not tidiness: Temporal
decodes an activity's result against the declared annotation inside the workflow sandbox, so
a fake trimmed to what one assertion reads agrees with whatever hint the author happened to
write — which is how a ``dict[str, int]`` on ``version_project_edges`` reached production and
stranded seven analyses at 61% (2026-08-18).

A file that needs to ASSERT on one of these steps defines its own recording fake instead and
leaves the shared one out of its worker — two activities of the same name in one worker is
an error, so the choice is explicit either way.
"""

from __future__ import annotations

from typing import Any

from ai_council_shared.analysis_contract import ExternalSourceSelectionInput
from orchestrator_service.activities.detect_languages import DetectLanguagesResult
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
from orchestrator_service.workflows.sync_branches import SyncBranchesInput
from temporalio import activity, workflow


@activity.defn(name="detect_and_persist_languages")
async def fake_detect_and_persist_languages(
    project_id: str, project_path: str,
) -> DetectLanguagesResult:
    """Step 1.5 (ADR-040) — runs whenever the input carries no languages."""
    return DetectLanguagesResult(languages=["python"], persisted=True)


@activity.defn(name="version_project_edges")
async def fake_version_project_edges(
    project_id: str, full_scope: bool, branch: str = "", repo_id: str = "",
) -> dict[str, Any]:
    """Step 2.6c — runs in EVERY mode, so every run of the workflow reaches it."""
    return {
        "unchanged": 0,
        "changed": 0,
        "appeared": 0,
        "disappeared": 0,
        "out_of_scope": 0,
        "applied_at_count": 0,
        "scope": project_id,
        "kinds": ["DEPENDS_ON"],
        "at": "2026-01-01T00:00:00Z",
        "full_scope": full_scope,
        "observed": 0,
        "scope_fqns": 0,
        "branch": branch,
    }


@activity.defn(name="sync_project_branches")
async def fake_sync_project_branches(
    project_id: str,
    repos: list[RepoToSync],
    known_parents: dict[str, str] | None = None,
    owner_user_id: str = "",
) -> BranchSyncResult:
    """Step 2.6b — repos-mode only (ADR-046)."""
    return BranchSyncResult(repos_synced=len(repos))


@activity.defn(name="set_project_last_batch_sha")
async def fake_set_project_last_batch_sha(project_id: str, sha: str) -> bool:
    """Step 2.7 — the batch dedup watermark and the "metrics as of" timestamp."""
    return True


@activity.defn(name="set_repository_batch_sha")
async def fake_set_repository_batch_sha(repository_id: str, sha: str) -> bool:
    """Step 2.7's per-repo half (ADR-046 M3.2) — repos-mode only."""
    return True


@activity.defn(name="get_enabled_external_sources")
async def fake_no_external_sources(
    job: ExternalSourceSelectionInput,
) -> list[dict[str, str]]:
    """Step 2.8 — the empty case, which is what "no external source configured" means.

    Runs on the ANALYSIS queue, not the main one.
    """
    return []


@workflow.defn(name="SyncBranchesWorkflow", sandboxed=False)
class FastFakeBranchSync:
    """The child step 2.6d starts, answering at once.

    ``sandboxed=False`` because it lives under a pytest module: the workflow sandbox
    re-imports the defining module per task, and re-importing a test module hangs on the
    plugin machinery.
    """

    @workflow.run
    async def run(self, inp: SyncBranchesInput) -> BranchSyncResult:
        return BranchSyncResult()
