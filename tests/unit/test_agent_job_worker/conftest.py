"""Keep this worker's suite off the machine's own Claude CLI configuration.

The runner reads ``~/.claude/settings.json`` at every spawn (the job must run the
model and gateway the operator's CLI runs). Without this fixture a developer's own
gateway would reach every fake spawn, and a test would pass or fail depending on who
ran it. A test that needs a settings file points this variable at its own.
"""

from __future__ import annotations

import pytest
from ai_council_shared.host_claude import MODEL_KEYS, SETTINGS_PATH_ENV

#: The variables a developer's own Claude Code session exports. The child's
#: environment applies the PROCESS over the file on purpose, so a suite run from a
#: session powered by a gateway would otherwise see that gateway in every fake spawn.
_AMBIENT_CLI_VARS = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_CUSTOM_HEADERS",
    *MODEL_KEYS,
)


@pytest.fixture(autouse=True)
def _no_host_claude_settings(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:  # noqa: ANN001 — pytest fixture
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(tmp_path / "absent-claude-settings.json"))
    for key in _AMBIENT_CLI_VARS:
        monkeypatch.delenv(key, raising=False)
