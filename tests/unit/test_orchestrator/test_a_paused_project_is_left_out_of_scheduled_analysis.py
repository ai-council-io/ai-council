"""A project whose scheduled analysis is switched off is listed as paused (owner decision 2026-10-28).

Three scheduled passes rewrite a project without anybody asking: the nightly full analysis
(``nightly-analysis-sweep``), the hourly branch sweep (``branch-overlay-sweep``) and the commit poll
(``project-main-poll``), which queues an analysis — and with it a branch pass — whenever the default
branch moves on the forge. The first two read ``list_all_projects_for_analysis``, the poll reads
``list_forge_projects_for_poll``. A project kept as a frozen reference — the original a benchmark
copies before every measurement — has to stay exactly as it is.

The switch is ``settings.scheduled_analysis.enabled`` on the project row. Both rosters carry what
the row says, read from the REAL state-service ``Project`` message, and each sweep decides from it
(``test_nightly_analysis_workflow.py``, ``test_branch_overlay_sweep.py``,
``test_project_main_poll_workflow.py``). The poll was left out at first, and four switched-off
projects were analysed on the morning of 2026-10-29 because their upstreams had moved.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.state.v1 import ListProjectsResponse, Project, Repository
from orchestrator_service.activities import project_poll
from orchestrator_service.activities.project_poll import scheduled_analysis_enabled
from temporalio.testing import ActivityEnvironment


class TestTheSwitchAsTheRowHoldsIt:
    @pytest.mark.parametrize("settings", [
        {},
        {"review": {"model": "m"}},
        {"scheduled_analysis": {}},
        {"scheduled_analysis": {"enabled": True}},
    ])
    def test_no_switch_or_a_switch_left_on_keeps_the_project_scheduled(self, settings: dict) -> None:
        """Absent is the installation's default — every project analysed, as before the switch."""
        assert scheduled_analysis_enabled(json.dumps(settings)) is True

    @pytest.mark.parametrize("enabled", [False, "false", "False"])
    def test_a_switch_turned_off_pauses_it_in_every_spelling_the_row_may_hold(self, enabled: object) -> None:
        """The settings route stores whatever JSON it is handed, so a ``"false"`` written by a script
        means what its writer meant. Read as on, it is a freeze the person believes is in force."""
        assert scheduled_analysis_enabled(json.dumps({"scheduled_analysis": {"enabled": enabled}})) is False

    def test_an_empty_settings_column_is_the_default(self) -> None:
        assert scheduled_analysis_enabled("") is True


def _state(projects: list[Project]) -> MagicMock:
    state = MagicMock()
    state.list_projects = AsyncMock(return_value=ListProjectsResponse(
        projects=projects,
        pagination=PaginatedResponse(total=len(projects), page=1, page_size=500),
    ))
    return state


async def test_the_roster_carries_the_switch_from_the_project_row(monkeypatch: pytest.MonkeyPatch) -> None:
    paused = Project(id="p-frozen", provider="local",
                     settings_json=json.dumps({"scheduled_analysis": {"enabled": False}}))
    plain = Project(id="p-plain", provider="local", settings_json="{}")
    state = _state([paused, plain])
    monkeypatch.setattr(project_poll, "create_stub", lambda *_a, **_k: (state, MagicMock()))
    monkeypatch.setattr(project_poll, "close_channel_safely", AsyncMock())

    roster = await ActivityEnvironment().run(project_poll.list_all_projects_for_analysis)

    assert {p.project_id: p.scheduled_analysis for p in roster} == {"p-frozen": False, "p-plain": True}


def _forge_project(project_id: str, settings: dict) -> Project:
    """A project the commit poll lists: an owner and one forge repository it can address."""
    return Project(
        id=project_id, owner_id="u-1", provider="github", settings_json=json.dumps(settings),
        repositories=[Repository(
            id=f"{project_id}-r1", project_id=project_id, name="repo", provider="github",
            canonical_url=f"https://github.com/o/{project_id}.git", provider_repo_id=f"o/{project_id}",
            default_branch="main", last_polled_sha="old",
        )],
    )


async def test_the_poll_roster_carries_the_switch_from_the_project_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """The poll lists a switched-off project instead of dropping it, so the sweep can name it."""
    state = _state([
        _forge_project("p-frozen", {"scheduled_analysis": {"enabled": False}}),
        _forge_project("p-plain", {}),
    ])
    monkeypatch.setattr(project_poll, "create_stub", lambda *_a, **_k: (state, MagicMock()))
    monkeypatch.setattr(project_poll, "close_channel_safely", AsyncMock())

    roster = await ActivityEnvironment().run(project_poll.list_forge_projects_for_poll)

    assert {p.project_id: p.scheduled_analysis for p in roster} == {"p-frozen": False, "p-plain": True}
