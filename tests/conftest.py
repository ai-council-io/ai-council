"""Shared test fixtures for AI Council."""

from __future__ import annotations

import pytest

# Every test runs hooks the way Claude Code does: under a private state root, with a session
# (ADR-123). The fixtures are autouse and found by name.
from tests.hook_invocation_gate import (  # noqa: F401
    hook_invocation_gate,
    hook_state_root,
    hook_state_root_session,
)

# A loop-pause test measures over what it builds, not over the process's past (tests/loop_pause.py).
# Requested by name; worst_pause_while refuses a test that did not.
from tests.loop_pause import frozen_history  # noqa: F401

# Every test leaves the embedding-model registry as it found it (KC-2.26). Hooks, found by name.
from tests.model_registry_gate import pytest_runtest_setup, pytest_runtest_teardown  # noqa: F401


@pytest.fixture
def project_id() -> str:
    """Test project ID."""
    return "test-project-001"


@pytest.fixture
def sample_python_files(tmp_path):
    """Create sample Python files for testing."""
    # Simple package structure
    pkg_dir = tmp_path / "src" / "myapp"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("")

    (pkg_dir / "models.py").write_text(
        "from dataclasses import dataclass\n\n"
        "@dataclass\n"
        "class User:\n"
        "    name: str\n"
        "    email: str\n"
    )

    (pkg_dir / "service.py").write_text(
        "from myapp.models import User\n\n"
        "class UserService:\n"
        "    def get_user(self, user_id: int) -> User:\n"
        "        return User(name='test', email='test@test.com')\n"
    )

    utils_dir = pkg_dir / "utils"
    utils_dir.mkdir()
    (utils_dir / "__init__.py").write_text("")
    (utils_dir / "helpers.py").write_text(
        "def format_name(name: str) -> str:\n"
        "    return name.strip().title()\n"
    )

    return tmp_path
