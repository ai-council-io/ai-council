"""ModeManager: per-connection tool views resolved from the shipped YAML (ADR-192).

The views are pure functions of the profile/modes YAML and the registered set, so every
expectation below is DERIVED from those files — the markers a tool carries, the tools a profile
resolves to — and none is a list typed by hand. The old version of this file carried a list of
31 tool names that had long stopped being the server's.

What these tests cannot see: a real connection, a real client. The two-session behaviour is in
`test_one_session_mode_never_reaches_another.py`, which drives the real server.
"""
from __future__ import annotations

import gc
from datetime import UTC, datetime
from pathlib import Path

import pytest
from ai_council_shared.tools.profiles import ToolMarker, load_profiles
from mcp_server.mode_manager import (
    ModeManager,
    ToolView,
    get_mode_manager,
    init_mode_manager,
    load_modes_config,
)

_REGISTRY = load_profiles()


def _markers(name: str) -> frozenset[ToolMarker]:
    return _REGISTRY.get_markers(name)


#: What the server registers under the shipped `dev` profile — derived, not listed.
_DEV_REGISTERED = frozenset(_REGISTRY.resolve_tools_for_profile("dev"))

#: A tool no YAML classifies; the server keeps such tools, and so must every view.
_UNCLASSIFIED = "a_tool_the_yaml_never_heard_of"


class _Connection:
    """Stands in for the SDK Connection: a view is keyed by identity and held weakly."""


@pytest.fixture()
def manager() -> ModeManager:
    contexts, mode_configs = load_modes_config()
    return ModeManager(
        _marker_registry=_REGISTRY,
        _default_profile="dev",
        _default_context="standalone",
        _contexts=contexts,
        _mode_configs=mode_configs,
        _protected_tools=frozenset({"switch_mode"}),
    )


def _writes(names: frozenset[str]) -> frozenset[str]:
    return frozenset(
        n for n in names
        if ToolMarker.Write in _markers(n) and ToolMarker.Meta not in _markers(n)
    )


def test_the_population_is_real() -> None:
    """The control: the derived sets must hold the tools this file reasons about."""
    assert "store_knowledge" in _writes(_DEV_REGISTERED)
    assert "get_knowledge" in _DEV_REGISTERED
    assert "switch_mode" in _DEV_REGISTERED


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------


class TestModesYamlLoading:
    def test_loads_contexts(self) -> None:
        contexts, _ = load_modes_config()
        assert {"standalone", "claude-code", "cursor", "ide-assistant"} <= set(contexts)

    def test_loads_modes(self) -> None:
        _, modes = load_modes_config()
        assert {"analyze", "review", "onboarding", "refactor", "write"} <= set(modes)

    def test_review_removes_write(self) -> None:
        _, modes = load_modes_config()
        assert ToolMarker.Write in modes["review"].remove_markers

    def test_missing_yaml_is_an_empty_config(self, tmp_path: Path) -> None:
        assert load_modes_config(tmp_path / "absent.yml") == ({}, {})


# ---------------------------------------------------------------------------
# resolve — what a session asks for
# ---------------------------------------------------------------------------


class TestResolve:
    def test_modes_replace_and_keep_their_order(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, modes=["write", "review"])
        assert view.modes == ("write", "review")

    def test_omitted_modes_are_kept(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, modes=["review"])
        assert manager.resolve(view, context="cursor").modes == ("review",)

    def test_empty_modes_reset(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, modes=["review"])
        assert manager.resolve(view, modes=[]).modes == ()

    def test_context_sets_its_profile(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, context="ide-assistant")
        assert (view.context, view.profile) == ("ide-assistant", "review")

    def test_an_unknown_mode_is_refused_with_the_valid_ones(self, manager: ModeManager) -> None:
        with pytest.raises(ValueError, match="unknown mode 'dev'.*review"):
            manager.resolve(manager.default_view, modes=["dev"])

    def test_an_unknown_context_is_refused_with_the_valid_ones(self, manager: ModeManager) -> None:
        with pytest.raises(ValueError, match="unknown context 'nope'.*standalone"):
            manager.resolve(manager.default_view, context="nope")

    def test_resolve_does_not_store(self, manager: ModeManager) -> None:
        connection = _Connection()
        manager.resolve(manager.view_of(connection), modes=["review"])
        assert manager.view_of(connection) == manager.default_view


# ---------------------------------------------------------------------------
# visible — what a view lists and may call
# ---------------------------------------------------------------------------


class TestVisible:
    def test_the_default_view_sees_everything_registered(self, manager: ModeManager) -> None:
        registered = _DEV_REGISTERED | {_UNCLASSIFIED}
        assert manager.visible(manager.default_view, registered) == registered

    def test_review_hides_exactly_the_write_tools(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, modes=["review"])
        shown = manager.visible(view, _DEV_REGISTERED)
        assert _DEV_REGISTERED - shown == _writes(_DEV_REGISTERED)
        assert "switch_mode" in shown

    def test_a_later_mode_overrides_an_earlier_one(self, manager: ModeManager) -> None:
        read_only = manager.resolve(manager.default_view, modes=["write", "review"])
        writable = manager.resolve(manager.default_view, modes=["review", "write"])
        assert not _writes(manager.visible(read_only, _DEV_REGISTERED))
        assert _writes(manager.visible(writable, _DEV_REGISTERED)) == _writes(_DEV_REGISTERED)

    def test_a_view_never_exceeds_what_is_registered(self, manager: ModeManager) -> None:
        """`refactor` adds every Write tool — including ones the dev profile left unregistered."""
        view = manager.resolve(manager.default_view, modes=["refactor"])
        assert manager.visible(view, _DEV_REGISTERED) <= _DEV_REGISTERED
        write_tools_anywhere = frozenset(
            n for n, m in _REGISTRY.tool_markers.items() if ToolMarker.Write in m
        )
        assert write_tools_anywhere - _DEV_REGISTERED, "the control needs a Write tool dev leaves out"

    def test_unclassified_tools_stay_visible(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, modes=["review"])
        assert _UNCLASSIFIED in manager.visible(view, _DEV_REGISTERED | {_UNCLASSIFIED})

    def test_a_context_narrows_to_its_profile(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, context="ide-assistant")
        assert manager.visible(view, _DEV_REGISTERED) == (
            frozenset(_REGISTRY.resolve_tools_for_profile("review")) & _DEV_REGISTERED
        ) | {"switch_mode"}


# ---------------------------------------------------------------------------
# Per-connection storage
# ---------------------------------------------------------------------------


class TestViewsBelongToConnections:
    def test_one_connections_view_is_not_anothers(self, manager: ModeManager) -> None:
        first, second = _Connection(), _Connection()
        manager.set_view(first, manager.resolve(manager.default_view, modes=["review"]))
        assert manager.view_of(first).modes == ("review",)
        assert manager.view_of(second) == manager.default_view

    def test_a_default_view_leaves_no_entry(self, manager: ModeManager) -> None:
        connection = _Connection()
        manager.set_view(connection, manager.resolve(manager.default_view, modes=["review"]))
        manager.set_view(connection, manager.resolve(manager.view_of(connection), modes=[]))
        assert manager.live_views() == []

    def test_a_view_goes_with_its_connection(self, manager: ModeManager) -> None:
        connection = _Connection()
        manager.set_view(connection, manager.resolve(manager.default_view, modes=["review"]))
        assert len(manager.live_views()) == 1
        del connection
        gc.collect()
        assert manager.live_views() == []

    def test_no_connection_reads_the_default(self, manager: ModeManager) -> None:
        assert manager.view_of(None) == manager.default_view


# ---------------------------------------------------------------------------
# refusal — the sentence a refused call carries
# ---------------------------------------------------------------------------


class TestRefusal:
    def test_a_visible_tool_is_not_refused(self, manager: ModeManager) -> None:
        assert manager.refusal(manager.default_view, "store_knowledge", _DEV_REGISTERED) is None

    def test_a_hidden_tool_names_the_mode_and_the_way_back(self, manager: ModeManager) -> None:
        view = ToolView(
            context="standalone", profile="dev", modes=("review",),
            switched_at=datetime(2026, 9, 30, 19, 1, 48, tzinfo=UTC),
        )
        refusal = manager.refusal(view, "store_knowledge", _DEV_REGISTERED)
        assert refusal is not None and refusal.hidden_by_view
        assert "mode 'review'" in refusal.text
        assert "19:01:48" in refusal.text
        assert "switch_mode(modes=[])" in refusal.text
        assert "other sessions are not affected" in refusal.text

    def test_a_tool_hidden_by_a_context_names_the_context(self, manager: ModeManager) -> None:
        view = manager.resolve(manager.default_view, context="ide-assistant")
        refusal = manager.refusal(view, "store_knowledge", _DEV_REGISTERED)
        assert refusal is not None
        assert "context 'ide-assistant'" in refusal.text
        assert "switch_mode(context='standalone')" in refusal.text

    def test_a_tool_the_profile_left_out_names_the_profile(self, manager: ModeManager) -> None:
        left_out = sorted(set(_REGISTRY.tool_markers) - _DEV_REGISTERED)
        assert left_out, "the control needs a tool the dev profile leaves out"
        refusal = manager.refusal(manager.default_view, left_out[0], _DEV_REGISTERED)
        assert refusal is not None and not refusal.hidden_by_view
        assert "profile 'dev'" in refusal.text
        assert "AI_COUNCIL_MCP_TOOL_PROFILE" in refusal.text

    def test_a_name_nobody_knows_is_left_to_the_sdk(self, manager: ModeManager) -> None:
        assert manager.refusal(manager.default_view, "no_such_tool", _DEV_REGISTERED) is None


# ---------------------------------------------------------------------------
# /config
# ---------------------------------------------------------------------------


class TestConfigSnapshot:
    def test_it_lists_only_sessions_with_their_own_view(self, manager: ModeManager) -> None:
        switched, untouched = _Connection(), _Connection()
        manager.set_view(untouched, manager.default_view)
        manager.set_view(switched, ToolView(
            context="standalone", profile="dev", modes=("review",),
            switched_at=datetime(2026, 9, 30, 19, 1, 48, tzinfo=UTC),
            client_session="3ed65ecf-67c4-4637-b791-68ffba3cfda1",
        ))
        snapshot = manager.config_snapshot(_DEV_REGISTERED)
        assert snapshot["modes_scope"] == "session"
        assert snapshot["total_registered"] == len(_DEV_REGISTERED)
        [row] = snapshot["sessions_with_own_view"]
        assert row["session"] == "3ed65ecf"
        assert row["modes"] == ["review"]
        assert row["visible_tool_count"] == len(_DEV_REGISTERED) - len(_writes(_DEV_REGISTERED))
        assert set(row["hidden_tools"]) == _writes(_DEV_REGISTERED)
        assert row["since"].startswith("2026-09-30T19:01:48")

    def test_no_user_or_company_is_named(self, manager: ModeManager) -> None:
        connection = _Connection()
        manager.set_view(connection, manager.resolve(manager.default_view, modes=["review"]))
        [row] = manager.config_snapshot(_DEV_REGISTERED)["sessions_with_own_view"]
        assert set(row) == {
            "session", "context", "profile", "modes", "visible_tool_count", "hidden_tools", "since",
        }


def test_init_sets_the_process_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    import mcp_server.mode_manager as mode_manager

    # Restored after the test: a manager left behind would change what later tests stamp.
    monkeypatch.setattr(mode_manager, "_mode_manager", None)
    manager = init_mode_manager(profile_name="dev", context_name="standalone")
    assert get_mode_manager() is manager
    assert manager.default_view == ToolView(context="standalone", profile="dev")
