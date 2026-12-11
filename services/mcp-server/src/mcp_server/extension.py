"""What a build may add to mcp-server (ADR-230): its own tools, their markers and their telemetry extractors.

`McpExtension`'s own methods are the open behaviour: no tools, no markers, no extractors. The build's extension —
an instance of a subclass found by `ai_council_shared.extensions.load_extension` — is loaded once per process by
`build_extension`. `server.py` asks it to register its tools right after the open tool modules are imported, so
the profile, the telemetry wrap, the strict-argument pass and the tool contract judge them like any open tool.

The three things travel together because each is read where the open tools' copy is read:
- `tool_markers` joins the packaged `mcp_tool_profiles.yml` in `marker_registry`, which the profile, the session
  views and the `readOnlyHint` read. A tool the YAML does not name is otherwise kept in every profile, shown in
  every mode (`review` included) and never hinted read-only.
- `fingerprint_extractors` joins the open extractors in `telemetry.fingerprints.REGISTRY`; the PII gate requires
  one per registered tool.

What it does not do:
- It does not reach the skill's tool inventory: `scripts/gen_skill_sections.py` reads the open build, so the
  inventory is the same in the full and the open tree (ADR-236, decision 10).
- It does not reach telemetry-service: "Tool adoption" lists the tools the packaged YAML declares and, after them,
  every tool that was called — an extension's tool with no call in the window is not listed.
- It may not re-mark an open tool: `load_profiles` refuses a marker for a name the YAML already marks.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from typing import TYPE_CHECKING

from ai_council_shared.extensions import load_extension
from ai_council_shared.tools.profiles import MarkerRegistry, ToolMarker, load_profiles

if TYPE_CHECKING:
    from ai_council_shared.telemetry.mcp_middleware import ToolArgsFingerprintExtractor
    from mcp.server.mcpserver import MCPServer


class McpExtension:
    """The contract a build's extension keeps; built with no arguments."""

    def register_tools(self, mcp: MCPServer) -> None:
        """Register the build's tools on ``mcp``; called once, at start-up, before the profile is applied."""
        del mcp

    def tool_markers(self) -> Mapping[str, frozenset[ToolMarker]]:
        """The markers of every tool `register_tools` registers, by tool name."""
        return {}

    def fingerprint_extractors(self) -> Mapping[str, ToolArgsFingerprintExtractor]:
        """The PII-safe argument extractor of every tool `register_tools` registers, by tool name."""
        return {}


@functools.cache
def build_extension() -> McpExtension:
    """This build's extension, loaded once; the contract itself when the build has none."""
    return load_extension("mcp_server", McpExtension)


def marker_registry() -> MarkerRegistry:
    """The tool markers of this build: the packaged YAML (with its overrides) and the extension's own."""
    return load_profiles(extra_tools=build_extension().tool_markers())
