"""Overlay identity (ADR-061 §5, B4.1).

An overlay's nodes live under a synthetic ``project_id``. That is not a trick:
every query in graph-service already filters by ``project_id``, so a base read
excludes overlay nodes without a single query being edited. The rejected
alternative — an ``overlay_id`` property plus ``WHERE ... IS NULL`` in hundreds
of places — is unsafe by construction, because one missed query leaks a task's
nodes into the shared graph and nothing reports it.
"""
from __future__ import annotations

import pytest
from ai_council_shared.overlays import (
    base_project_id,
    branch_overlay_id,
    branch_overlay_key,
    is_overlay_project_id,
    overlay_prefix,
    overlay_project_id,
    task_overlay_id,
    task_overlay_key,
)

PID = "11111111-1111-1111-1111-111111111111"
TASK = "60f2cb65-812c-4bd3-822b-0c89afb90d56"


class TestOverlayIdentity:
    def test_an_overlay_is_scoped_under_its_project(self) -> None:
        overlay = task_overlay_id(PID, TASK)
        assert overlay.startswith(PID)
        assert TASK in overlay

    def test_it_is_recognisable_as_an_overlay(self) -> None:
        assert is_overlay_project_id(task_overlay_id(PID, TASK))
        assert not is_overlay_project_id(PID)

    def test_the_real_project_can_be_recovered(self) -> None:
        """A caller holding an overlay id must be able to reach the base graph —
        reading through layers starts there (ADR-061 §5)."""
        assert base_project_id(task_overlay_id(PID, TASK)) == PID

    def test_a_plain_project_id_is_its_own_base(self) -> None:
        assert base_project_id(PID) == PID

    def test_two_tasks_of_one_project_do_not_share_an_overlay(self) -> None:
        """Two agents on one project must not see each other's working copies —
        the whole reason the phase exists."""
        assert task_overlay_id(PID, "task-a") != task_overlay_id(PID, "task-b")

    def test_an_overlay_cannot_be_layered_on_an_overlay(self) -> None:
        """Nesting would make ``base_project_id`` ambiguous and the teardown
        (a project-data delete) hit the wrong scope."""
        overlay = task_overlay_id(PID, TASK)
        with pytest.raises(ValueError, match="already an overlay"):
            overlay_project_id(overlay, task_overlay_key("task-b"))

    @pytest.mark.parametrize(
        ("project", "task"),
        [("", TASK), (PID, ""), ("", "")],
    )
    def test_half_an_identity_is_refused(self, project: str, task: str) -> None:
        """An overlay id missing either half would collide with the base project
        or with every other overlay.

        Driven through `task_overlay_id`: the raw-string call this file used to
        make is now unwritable, which is the fix for D3 — see
        `test_a_task_overlay_is_torn_down_where_it_was_written.py`.
        """
        with pytest.raises(ValueError):
            task_overlay_id(project, task)


class TestOverlayKeys:
    """A branch overlay and a task overlay of the SAME branch are different
    places: a task's work tree holds changes nobody else can see, and merging
    the two would publish them to everyone reading that branch (ADR-061 §4)."""

    def test_a_branch_key_is_scoped_to_its_repository(self) -> None:
        """Two repositories of one project routinely both have `main`; one key
        for both would serve one repository's graph as the other's."""
        assert branch_overlay_key("repo-a", "main") != branch_overlay_key(
            "repo-b", "main",
        )

    def test_a_branch_key_ignores_the_tip(self) -> None:
        """Keying on the tip would mean a new, empty overlay after every push —
        correct for a moment and useless in general, since the point is to have
        the difference ready when someone reads."""
        assert branch_overlay_key("repo-a", "feat/x").value == "branch/repo-a/feat/x"

    def test_a_task_overlay_is_not_its_branch_overlay(self) -> None:
        assert task_overlay_key("t-1") != branch_overlay_key("repo-a", "feat/x")

    def test_a_slash_in_the_branch_name_survives(self) -> None:
        key = branch_overlay_key("repo-a", "feat/x")
        assert overlay_project_id(PID, key).endswith("branch/repo-a/feat/x")

    def test_half_a_branch_key_is_refused(self) -> None:
        for repo, branch in (("", "main"), ("repo-a", "")):
            try:
                branch_overlay_key(repo, branch)
            except ValueError:
                continue
            raise AssertionError(f"accepted ({repo!r}, {branch!r})")

    def test_a_task_key_without_a_task_is_refused(self) -> None:
        try:
            task_overlay_key("")
        except ValueError:
            return
        raise AssertionError("accepted an empty task id")


class TestOverlayPrefix:
    """Everything a project owns beyond its base graph sits under one prefix (ADR-180).

    Deleting a project matched its ``project_id`` EXACTLY, so every ``<pid>::overlay/…``
    scope outlived it: measured 2026-09-28, 1.58 million nodes of 18 deleted projects, every
    one of them in a branch overlay. The purge now also takes this prefix — so the prefix must
    take all of a project's overlays and nothing of any other project's.
    """

    def test_every_overlay_of_the_project_is_under_it(self) -> None:
        prefix = overlay_prefix("p1")
        assert task_overlay_id("p1", "t1").startswith(prefix)
        assert branch_overlay_id("p1", "repo-1", "feature/x").startswith(prefix)

    def test_a_project_whose_id_extends_another_is_not_under_it(self) -> None:
        # A prefix that stopped at the id would take p10's overlays together with p1's.
        assert not task_overlay_id("p10", "t1").startswith(overlay_prefix("p1"))
        assert not branch_overlay_id("p10", "r", "main").startswith(overlay_prefix("p1"))

    def test_the_base_scope_itself_is_not_under_it(self) -> None:
        assert not "p1".startswith(overlay_prefix("p1"))

    def test_an_overlay_has_no_overlays_of_its_own(self) -> None:
        with pytest.raises(ValueError, match="overlay"):
            overlay_prefix(task_overlay_id("p1", "t1"))

    def test_a_missing_project_is_refused(self) -> None:
        # An empty id would give "::overlay/" — the overlays of NO project, which a purge
        # must never be pointed at.
        with pytest.raises(ValueError, match="project"):
            overlay_prefix("")
