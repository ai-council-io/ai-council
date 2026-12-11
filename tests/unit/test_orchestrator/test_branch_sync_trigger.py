"""The branch sync is wired into analysis, and wired in SAFELY (ADR-061 B1.5).

The replay fixtures prove histories recorded before this step still replay. What
they cannot prove is *why* — a future edit that drops the patch gate would keep
them passing right up until a real in-flight analysis replays on prod and dies
with NON_DETERMINISTIC_ERROR (2026-07-08: workflow-task retry at ~1/min for four
days until a manual terminate).
"""
from __future__ import annotations

import inspect

from orchestrator_service.workflows import analyze_project


class TestTheStepIsGated:
    def test_the_sync_sits_behind_a_patch(self) -> None:
        src = inspect.getsource(analyze_project)
        assert "BRANCH_SYNC_PATCH" in src
        assert "workflow.patched(BRANCH_SYNC_PATCH)" in src

    def test_the_patch_id_is_stable(self) -> None:
        """Renaming it re-opens the gate for every history recorded under the old
        id — the same divergence the gate exists to prevent."""
        assert analyze_project.BRANCH_SYNC_PATCH == "branch-graph-sync"

    # Three assertions used to live here and no longer do — repos-only dispatch, the
    # id-less repository being dropped, and the swallow-without-retry. Each of them was
    # a grep for a line of source, and each is now checked by running the step:
    # `test_analyze_project_modes.py::TestTheRepositoryStepsOfAnAnalysis`. A grep says the
    # line is present; it cannot say the step reached the activity with those repositories,
    # and while every input in that file was single-repo, nothing did (audit AF-203).
    #
    # What stays here is what only a source read can carry: a patch gate matters on REPLAY,
    # against a history recorded before the step existed, so no live run can exercise it.


class TestTaskBranchRegistration:
    """The sweep cannot see a task's branch: it is created inside the VM stand,
    and Council's clone will not have it until someone pushes (ADR-061 B1.5.a)."""

    def test_it_is_gated_too(self) -> None:
        from orchestrator_service.workflows import task_lifecycle

        src = inspect.getsource(task_lifecycle)
        assert task_lifecycle.TASK_BRANCH_REGISTER_PATCH == "register-task-branch"
        assert "workflow.patched(TASK_BRANCH_REGISTER_PATCH)" in src

    def test_it_only_fires_for_a_new_branch(self) -> None:
        """A task working ON an existing branch did not create anything, and has
        no parent relation to record."""
        from orchestrator_service.workflows import task_lifecycle

        src = inspect.getsource(task_lifecycle)
        assert "inp.base_branch != inp.branch" in src

    def test_it_writes_the_parent_as_a_fact(self) -> None:
        """The task was TOLD what to cut from. Marking that inferred would throw
        away the one certain parent the system ever gets (ADR-061 §7)."""
        from orchestrator_service.activities import sync_branches as mod

        src = inspect.getsource(mod.register_task_branch)
        assert "parent_inferred=False" in src
        assert "additive=True" in src

    def test_it_claims_no_commits(self) -> None:
        """A brand-new branch has none. Borrowing the base's tip would say the
        branch already contains code it does not."""
        from orchestrator_service.activities import sync_branches as mod

        assert 'tip_sha=""' in inspect.getsource(mod.register_task_branch)
