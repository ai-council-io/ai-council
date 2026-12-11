"""Tests for MCP server feature flag gating.

Verifies that the ``_flag_enabled`` helper and the module-level
``ENFORCEMENT_TOOLS_ENABLED`` / ``REFLECTION_TOOLS_ENABLED`` constants
correctly parse environment variables.
"""
from __future__ import annotations

import os
from unittest.mock import patch

import pytest

# ---------------------------------------------------------------------------
# _flag_enabled unit tests
# ---------------------------------------------------------------------------


def _get_flag_enabled():
    """Import the helper fresh (module-level constants are snapshot)."""
    from mcp_server.server import _flag_enabled

    return _flag_enabled


class TestFlagEnabled:
    @pytest.mark.parametrize(
        ("env_value", "expected"),
        [
            ("true", True),
            ("True", True),
            ("TRUE", True),
            ("1", True),
            ("yes", True),
            ("on", True),
            ("false", False),
            ("False", False),
            ("0", False),
            ("no", False),
            ("off", False),
        ],
    )
    def test_parses_env_values(self, env_value: str, expected: bool) -> None:
        fn = _get_flag_enabled()
        with patch.dict(os.environ, {"TEST_FLAG": env_value}):
            assert fn("TEST_FLAG") is expected

    def test_default_true_when_unset(self) -> None:
        fn = _get_flag_enabled()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_FLAG_UNSET", None)
            assert fn("TEST_FLAG_UNSET") is True

    def test_default_false_override(self) -> None:
        fn = _get_flag_enabled()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_FLAG_UNSET2", None)
            assert fn("TEST_FLAG_UNSET2", default=False) is False

    def test_whitespace_stripped(self) -> None:
        fn = _get_flag_enabled()
        with patch.dict(os.environ, {"TEST_FLAG": "  true  "}):
            assert fn("TEST_FLAG") is True


# ---------------------------------------------------------------------------
# Module-level flag constants
# ---------------------------------------------------------------------------


def test_enforcement_flag_defaults_to_true() -> None:
    """ENFORCEMENT_TOOLS_ENABLED should be True when env var is absent."""
    from mcp_server.server import ENFORCEMENT_TOOLS_ENABLED

    # In test env the var is not set, so default applies.
    if os.getenv("AI_COUNCIL_ENFORCEMENT_TOOLS_ENABLED") is None:
        assert ENFORCEMENT_TOOLS_ENABLED is True


def test_reflection_flag_defaults_to_true() -> None:
    """REFLECTION_TOOLS_ENABLED should be True when env var is absent."""
    from mcp_server.server import REFLECTION_TOOLS_ENABLED

    if os.getenv("AI_COUNCIL_REFLECTION_TOOLS_ENABLED") is None:
        assert REFLECTION_TOOLS_ENABLED is True


def test_enforcement_tools_registered_when_enabled() -> None:
    """When flag is True (default), enforcement tools should be in FastMCP."""
    from mcp_server.server import ENFORCEMENT_TOOLS_ENABLED, mcp

    if not ENFORCEMENT_TOOLS_ENABLED:
        pytest.skip("enforcement tools disabled in test env")

    tools = mcp._tool_manager._tools  # noqa: SLF001
    enforcement_names = {
        "brief_me_on",
        "check_conventions_before_editing",
        "find_similar_implementations",
    }
    registered = set(tools.keys())
    assert enforcement_names.issubset(registered), (
        f"missing enforcement tools: {enforcement_names - registered}"
    )
