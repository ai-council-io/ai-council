"""Tests for tool marker and profile system.

TDD: These tests verify that the YAML config, marker registry, and
profile resolution work correctly.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared._resources import resource_path
from ai_council_shared.tools.profiles import (
    MarkerRegistry,
    ToolMarker,
    ToolProfileConfig,
    load_profiles,
)

# Path to the packaged default YAML (ships inside ai_council_shared, ADR-049)
_YAML_PATH = resource_path("mcp_tool_profiles.yml")


# ---------------------------------------------------------------------------
# YAML loading
# ---------------------------------------------------------------------------


class TestYamlLoading:
    """Verify that the packaged YAML loads without errors."""

    def test_default_yaml_exists(self) -> None:
        assert _YAML_PATH.exists(), f"default YAML not found at {_YAML_PATH}"

    def test_loads_without_error(self) -> None:
        registry = load_profiles(_YAML_PATH)
        assert isinstance(registry, MarkerRegistry)

    def test_has_marker_descriptions(self) -> None:
        registry = load_profiles(_YAML_PATH)
        assert len(registry.marker_descriptions) >= 7
        assert "ReadOnly" in registry.marker_descriptions
        assert "Meta" in registry.marker_descriptions

    def test_has_tools(self) -> None:
        registry = load_profiles(_YAML_PATH)
        # We know there are 30 tools in fingerprints.py
        assert len(registry.tool_markers) >= 30

    def test_has_profiles(self) -> None:
        registry = load_profiles(_YAML_PATH)
        expected = {"minimal", "dev", "review", "ops", "all"}
        assert set(registry.profiles.keys()) == expected


# ---------------------------------------------------------------------------
# Marker validation
# ---------------------------------------------------------------------------


class TestMarkerValidation:
    """Verify that every tool has valid markers from the ToolMarker enum."""

    def test_all_markers_are_valid_enum_members(self) -> None:
        registry = load_profiles(_YAML_PATH)
        for tool_name, markers in registry.tool_markers.items():
            for marker in markers:
                assert isinstance(marker, ToolMarker), (
                    f"tool '{tool_name}' has invalid marker type: {type(marker)}"
                )

    def test_every_tool_has_at_least_one_marker(self) -> None:
        registry = load_profiles(_YAML_PATH)
        for tool_name, markers in registry.tool_markers.items():
            assert len(markers) >= 1, f"tool '{tool_name}' has no markers"


# ---------------------------------------------------------------------------
# Profile resolution
# ---------------------------------------------------------------------------


class TestProfileResolution:
    """Verify that profile resolution returns the correct tool sets."""

    @pytest.fixture()
    def registry(self) -> MarkerRegistry:
        return load_profiles(_YAML_PATH)

    def test_minimal_contains_only_readonly(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("minimal")
        for tool_name in tools:
            markers = registry.get_markers(tool_name)
            assert ToolMarker.ReadOnly in markers or ToolMarker.Meta in markers, (
                f"tool '{tool_name}' in minimal profile but not ReadOnly or Meta"
            )

    def test_minimal_excludes_optional(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("minimal")
        for tool_name in tools:
            markers = registry.get_markers(tool_name)
            assert ToolMarker.Optional not in markers, (
                f"tool '{tool_name}' in minimal profile but has Optional marker"
            )

    def test_minimal_excludes_ops(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("minimal")
        for tool_name in tools:
            markers = registry.get_markers(tool_name)
            # Ops-only tools should not be included even if also ReadOnly
            if ToolMarker.Meta not in markers:
                assert markers != {ToolMarker.Ops}, (
                    f"tool '{tool_name}' is Ops-only but in minimal"
                )

    def test_minimal_excludes_write_tools(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("minimal")
        # Write-only tools should not be in minimal
        write_only_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Write in markers and ToolMarker.ReadOnly not in markers
        }
        assert not (tools & write_only_tools), (
            f"minimal profile contains write-only tools: {tools & write_only_tools}"
        )

    def test_minimal_excludes_reflection(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("minimal")
        reflection_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Reflection in markers
        }
        assert not (tools & reflection_tools), (
            f"minimal profile contains reflection tools: {tools & reflection_tools}"
        )

    def test_dev_includes_write_and_reflection(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("dev")
        # Must have at least one Write tool
        write_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Write in markers and ToolMarker.Optional not in markers
        }
        assert write_tools & tools, "dev profile missing non-optional Write tools"
        # Must have Reflection tools
        # A3: HookDelivered reflection tools are excluded from dev — their
        # function is guaranteed by hooks; the rest of Reflection stays.
        reflection_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Reflection in markers
            and ToolMarker.HookDelivered not in markers
        }
        assert reflection_tools.issubset(tools), "dev profile missing Reflection tools"
        hook_delivered = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.HookDelivered in markers
        }
        assert hook_delivered, "expected HookDelivered tools to exist"
        assert not (hook_delivered & tools), (
            "HookDelivered tools must be excluded from the dev profile (A3)"
        )

    def test_dev_excludes_ops(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("dev")
        ops_only_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Ops in markers and ToolMarker.ReadOnly not in markers
        }
        assert not (tools & ops_only_tools), "dev profile contains Ops-only tools"

    def test_review_excludes_write(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("review")
        write_only_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Write in markers and ToolMarker.ReadOnly not in markers
        }
        assert not (tools & write_only_tools), (
            f"review profile contains write-only tools: {tools & write_only_tools}"
        )

    def test_review_includes_reflection(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("review")
        reflection_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Reflection in markers
            and ToolMarker.HookDelivered not in markers
        }
        assert reflection_tools.issubset(tools), "review profile missing Reflection tools"

    def test_ops_includes_ops_tools(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("ops")
        ops_tools = {
            name for name, markers in registry.tool_markers.items()
            if ToolMarker.Ops in markers
        }
        assert ops_tools.issubset(tools), "ops profile missing Ops tools"

    def test_all_includes_everything(self, registry: MarkerRegistry) -> None:
        tools = registry.resolve_tools_for_profile("all")
        assert tools == set(registry.tool_markers.keys()), (
            f"all profile should include every tool, missing: "
            f"{set(registry.tool_markers.keys()) - tools}"
        )

    def test_unknown_profile_raises(self, registry: MarkerRegistry) -> None:
        with pytest.raises(KeyError, match="unknown profile"):
            registry.resolve_tools_for_profile("nonexistent")

    def test_meta_tools_always_included(self) -> None:
        """Tools tagged Meta should survive every profile."""
        registry = load_profiles(_YAML_PATH)
        # Add a synthetic Meta tool to verify
        registry.tool_markers["__test_meta__"] = frozenset({ToolMarker.Meta})
        for profile_name in registry.profiles:
            tools = registry.resolve_tools_for_profile(profile_name)
            assert "__test_meta__" in tools, (
                f"Meta tool missing from profile '{profile_name}'"
            )


# ---------------------------------------------------------------------------
# Specific tool classification
# ---------------------------------------------------------------------------


class TestToolClassification:
    """Verify specific tools have the expected markers."""

    @pytest.fixture()
    def registry(self) -> MarkerRegistry:
        return load_profiles(_YAML_PATH)

    def test_store_knowledge_is_write(self, registry: MarkerRegistry) -> None:
        assert ToolMarker.Write in registry.get_markers("store_knowledge")

    def test_list_projects_is_readonly(self, registry: MarkerRegistry) -> None:
        assert ToolMarker.ReadOnly in registry.get_markers("list_projects")

    def test_ask_question_is_optional(self, registry: MarkerRegistry) -> None:
        markers = registry.get_markers("ask_question")
        assert ToolMarker.Optional in markers
        assert ToolMarker.ReadOnly in markers

    def test_start_analysis_is_ops(self, registry: MarkerRegistry) -> None:
        assert ToolMarker.Ops in registry.get_markers("start_analysis")

    def test_the_completion_checklist_is_hook_delivered_reflection(
        self, registry: MarkerRegistry,
    ) -> None:
        markers = registry.get_markers("think_about_whether_you_are_done")
        assert ToolMarker.Reflection in markers
        assert ToolMarker.HookDelivered in markers

    def test_unknown_tool_returns_empty(self, registry: MarkerRegistry) -> None:
        assert registry.get_markers("nonexistent_tool") == frozenset()


# ---------------------------------------------------------------------------
# Profile config dataclass
# ---------------------------------------------------------------------------


class TestToolProfileConfig:
    def test_frozen(self) -> None:
        config = ToolProfileConfig(
            name="test",
            description="test profile",
            include_markers=frozenset({ToolMarker.ReadOnly}),
            exclude_markers=frozenset(),
        )
        with pytest.raises(AttributeError):
            config.name = "changed"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Override merging
# ---------------------------------------------------------------------------


class TestOverrideMerging:
    """Verify that YAML overrides merge correctly."""

    def test_override_adds_new_tool(self, tmp_path: Path) -> None:
        base = tmp_path / "base.yml"
        base.write_text(
            "markers:\n  ReadOnly:\n    description: read\n"
            "tools:\n  foo: [ReadOnly]\n"
            "profiles:\n  all:\n    description: all\n    include_markers: []\n    exclude_markers: []\n"
        )
        override_dir = tmp_path / ".ai-council"
        override_dir.mkdir()
        override = override_dir / "mcp_tool_profiles.yml"
        override.write_text("tools:\n  bar: [ReadOnly]\n")
        registry = load_profiles(base, project_root=tmp_path)
        assert "foo" in registry.tool_markers
        assert "bar" in registry.tool_markers

    def test_override_replaces_tool_markers(self, tmp_path: Path) -> None:
        base = tmp_path / "base.yml"
        base.write_text(
            "markers:\n  ReadOnly:\n    description: r\n  Write:\n    description: w\n"
            "tools:\n  foo: [ReadOnly]\n"
            "profiles:\n  all:\n    description: all\n    include_markers: []\n    exclude_markers: []\n"
        )
        override_dir = tmp_path / ".ai-council"
        override_dir.mkdir()
        override = override_dir / "mcp_tool_profiles.yml"
        override.write_text("tools:\n  foo: [Write]\n")
        registry = load_profiles(base, project_root=tmp_path)
        assert ToolMarker.Write in registry.get_markers("foo")
        assert ToolMarker.ReadOnly not in registry.get_markers("foo")


# ---------------------------------------------------------------------------
# Cross-check with fingerprints
# ---------------------------------------------------------------------------


class TestExtraTools:
    """The markers a build's extension declares for its own tools (`mcp_server.extension`)."""

    def test_an_extension_tool_joins_the_profiles(self) -> None:
        registry = load_profiles(_YAML_PATH, extra_tools={"probe_tool": frozenset({ToolMarker.Write})})
        assert registry.get_markers("probe_tool") == frozenset({ToolMarker.Write})
        assert "probe_tool" in registry.resolve_tools_for_profile("dev")
        assert "probe_tool" not in registry.resolve_tools_for_profile("review")

    def test_an_extension_may_not_re_mark_an_open_tool(self) -> None:
        with pytest.raises(ValueError, match="brief_me_on"):
            load_profiles(_YAML_PATH, extra_tools={"brief_me_on": frozenset({ToolMarker.Write})})


class TestCrossCheckFingerprints:
    """Every tool in the fingerprint registry should also carry markers — the YAML's or the build extension's."""

    def test_all_fingerprinted_tools_have_markers(self) -> None:
        from mcp_server.extension import marker_registry
        from mcp_server.telemetry.fingerprints import REGISTRY as FP_REGISTRY  # noqa: N811

        fingerprinted = set(FP_REGISTRY.tool_names())
        marked = set(marker_registry().tool_markers.keys())
        missing = fingerprinted - marked
        assert not missing, (
            f"tools with fingerprint extractors but no markers: {sorted(missing)}"
        )
