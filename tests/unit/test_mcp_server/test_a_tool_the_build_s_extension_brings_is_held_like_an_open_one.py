"""A tool a build's extension registers is placed, hinted and judged like an open tool (ADR-236, decision 11).

`mcp_server.extension.McpExtension` is how a paid build brings its tools. The open tools take their place from
`mcp_tool_profiles.yml`, which may not name a paid tool (the open tree names no roadmap), so the extension brings
the markers itself. Without them a tool is kept in every profile, shown in every mode — `review`, which hides the
writers, included — and never hinted read-only (RM-0.4, support 3).

The extension here is real: a module `mcp_server_ee` written into a temporary directory and put first on the
PYTHONPATH of a subprocess, the way an installed paid layer is found (`ai_council_shared.extensions`). Nothing is
patched inside the server; every subprocess imports `mcp_server.server` as a deployment does.

What it does not see: an installed paid layer — none exists for mcp-server yet; when one does, the gates read it
through the same `full_roster` / `served_tools` subprocesses on the developer's tree.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]

_READER = "probe_extension_read"
_WRITER = "probe_extension_write"

#: The extension, as a paid build would ship it; `MARKED` decides whether it declares its tools' markers.
_EXTENSION = '''
from ai_council_shared.tools.profiles import ToolMarker
from mcp_server.extension import McpExtension

MARKED = {marked}


async def probe_extension_read(project: str) -> str:
    """Call to read the probe value this test's extension publishes.

    Args:
        project: Project name or UUID.
    """
    return project


async def probe_extension_write(project: str, value: str) -> str:
    """Call to keep a probe value with this test's extension.

    Args:
        project: Project name or UUID.
        value: The value to keep.
    """
    return value


class _Extractor:
    def extract(self, args):
        return {{"project_provided": "true" if args.get("project") else "false"}}


class ProbeExtension(McpExtension):
    def register_tools(self, mcp):
        mcp.tool()(probe_extension_read)
        mcp.tool()(probe_extension_write)

    def tool_markers(self):
        if not MARKED:
            return {{}}
        return {{
            "probe_extension_read": frozenset({{ToolMarker.ReadOnly}}),
            "probe_extension_write": frozenset({{ToolMarker.Write}}),
        }}

    def fingerprint_extractors(self):
        return {{"probe_extension_read": _Extractor(), "probe_extension_write": _Extractor()}}


extension = ProbeExtension()
'''

#: Runs in the subprocess under the profile its environment names: what that server registers, what a session
#: in `review` mode may call, what `tools/list` hints, and which tools telemetry has an extractor for.
_PROBE = '''
import asyncio, json
import mcp_server.server as s
from mcp_server.mode_manager import ToolView, init_mode_manager
from mcp_server.telemetry.fingerprints import REGISTRY

registered = sorted(s.mcp.registered_tool_names())
manager = init_mode_manager(profile_name=s.ACTIVE_PROFILE)
in_review = manager.visible(ToolView(context="standalone", profile=s.ACTIVE_PROFILE, modes=("review",)), registered)
s._bootstrap_strict_arguments()
s._bootstrap_tool_contract()
served = asyncio.run(s.mcp.list_tools())
print(json.dumps({
    "registered": registered,
    "in_review": sorted(in_review),
    "read_only_hint": sorted(t.name for t in served if t.annotations and t.annotations.read_only_hint),
    "extractors": sorted(REGISTRY.tool_names()),
}))
'''


def _extension_on_path(tmp_path: Path, *, marked: bool) -> dict[str, str]:
    """An environment whose PYTHONPATH finds the test's `mcp_server_ee` first."""
    (tmp_path / "mcp_server_ee.py").write_text(_EXTENSION.format(marked=marked), encoding="utf-8")
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(tmp_path), os.environ.get("PYTHONPATH", "")])),
        "AI_COUNCIL_API_TOKEN": "",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
    }


def _probe(env: dict[str, str], profile: str) -> dict[str, list[str]]:
    done = subprocess.run(  # noqa: S603 - our own interpreter and probe
        [sys.executable, "-c", _PROBE], capture_output=True, text=True, check=False,
        env={**env, "AI_COUNCIL_MCP_TOOL_PROFILE": profile}, cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    answer: dict[str, list[str]] = json.loads(done.stdout.strip().splitlines()[-1])
    return answer


def test_an_extension_s_tool_takes_its_place_in_the_profile_the_mode_and_the_hint(tmp_path: Path) -> None:
    env = _extension_on_path(tmp_path, marked=True)
    everything = _probe(env, "all")

    # The control: the extension was found and its tools registered — every assertion below needs it.
    assert {_READER, _WRITER} <= set(everything["registered"])
    assert "brief_me_on" in everything["registered"]

    # The profile `review` keeps readers and drops writers; it judges the extension's tools by their markers.
    review_profile = _probe(env, "review")
    assert _READER in review_profile["registered"]
    assert _WRITER not in review_profile["registered"], "the profile kept a writer it has no markers for"

    # A session in `review` mode hides the writers, the extension's included.
    assert _READER in everything["in_review"]
    assert _WRITER not in everything["in_review"], "the review mode showed a writer it has no markers for"

    # A client is told which of them only reads.
    assert _READER in everything["read_only_hint"]
    assert _WRITER not in everything["read_only_hint"]

    # Telemetry has an extractor for each, so the PII gate can judge them.
    assert {_READER, _WRITER} <= set(everything["extractors"])


def _gates(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """The real gates of the tool contract and of telemetry privacy, run on a build with this extension."""
    return subprocess.run(  # noqa: S603 - our own interpreter and test files
        [
            sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "tests/unit/test_mcp_server/test_pii_gate.py",
            "tests/unit/test_mcp_server/test_every_tool_contract_reaches_the_client.py",
        ],
        capture_output=True, text=True, check=False, env=env, cwd=ROOT,
    )


def test_the_gates_judge_an_extension_s_tool_and_refuse_one_without_markers(tmp_path: Path) -> None:
    (tmp_path / "marked").mkdir()
    (tmp_path / "unmarked").mkdir()

    marked = _gates(_extension_on_path(tmp_path / "marked", marked=True))
    assert marked.returncode == 0, marked.stdout[-4000:]

    unmarked = _gates(_extension_on_path(tmp_path / "unmarked", marked=False))
    assert unmarked.returncode != 0, "the gates passed a tool that carries no markers"
    assert "test_every_registered_tool_is_declared_with_its_markers" in unmarked.stdout
    assert _READER in unmarked.stdout


def _load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_skill_sections", ROOT / "scripts" / "gen_skill_sections.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_skill_documents_the_open_build_whatever_extension_is_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The skill's inventory is the same in the full tree and the open one (ADR-236, decision 10)."""
    env = _extension_on_path(tmp_path, marked=True)
    monkeypatch.setenv("PYTHONPATH", env["PYTHONPATH"])

    documented = {tool.name for tool in _load_generator().load_registry().tools}

    assert "brief_me_on" in documented, "the generator read no registry"
    assert not {_READER, _WRITER} & documented, "the skill would name a tool only the build's extension brings"
