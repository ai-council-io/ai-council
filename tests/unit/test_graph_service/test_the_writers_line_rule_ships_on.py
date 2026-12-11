"""The writer's-line rule (program BR, stage BR-1) runs on the configuration an installer produces.

The rule rides the one lever of branch visibility, ``branch_scoped_reads``: a deployment that reads
by branch also refuses a write out of its line, and switching branches off switches both off. These
tests read the defaults where an installer gets them — the settings field and the compose file —
not a patched settings object. Why there is no second lever: the BR-1.5 entry in the knowledge base.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from graph_service import writer_line
from graph_service.config import Settings

REPO = Path(__file__).resolve().parents[3]
COMPOSE = REPO / "infrastructure" / "docker-compose.yml"


def test_there_is_one_lever_of_branch_visibility() -> None:
    """A second lever is how "built and off by default" survives the stage that was meant to end it."""
    assert "branch_scoped_writes" not in Settings.model_fields, (
        "graph-service still has a separate lever for the writer's-line rule; stage BR-1 is closed "
        "and the rule rides `branch_scoped_reads` alone"
    )


def test_the_shipped_settings_judge_a_write_by_the_writers_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_COUNCIL_BRANCH_SCOPED_READS", raising=False)
    shipped = Settings()
    monkeypatch.setattr(writer_line, "settings", shipped)

    assert shipped.branch_scoped_reads is True
    assert writer_line._rule_on() is True, "with the shipped settings a write out of the writer's line is let through"


def test_switching_branch_visibility_off_switches_the_rule_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: one lever means the deployment that turns branches off writes as before branches."""
    monkeypatch.setenv("AI_COUNCIL_BRANCH_SCOPED_READS", "false")
    monkeypatch.setattr(writer_line, "settings", Settings())

    assert writer_line._rule_on() is False


def test_the_installer_compose_turns_branch_visibility_on() -> None:
    """The compose file is what an installer runs; a default there that disagrees is the shipped value."""
    text = COMPOSE.read_text(encoding="utf-8")
    found = re.search(r"AI_COUNCIL_BRANCH_SCOPED_READS:\s*\$\{AI_COUNCIL_BRANCH_SCOPED_READS:-(\w+)\}", text)

    assert found is not None, f"{COMPOSE} no longer passes AI_COUNCIL_BRANCH_SCOPED_READS to graph-service"
    assert found.group(1) == "true"
    assert "AI_COUNCIL_BRANCH_SCOPED_WRITES" not in text
