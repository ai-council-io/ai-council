"""The developer-VM bundle's import closure is a contract, and it is invisible here.

A developer VM runs the agent from a three-wheel bundle — ``ai_council_proto`` +
``claude_bridge`` + ``council_agent`` — and nothing else from this monorepo. In
particular it has **no** ``ai_council_shared``: keeping that package off the VM
is a deliberate choice recorded in ``services/claude-bridge/pyproject.toml``
(the ``service`` extra exists precisely so the Council-side surface, which does
use shared, stays out of the agent install).

Every test in this repo runs with ``ai_council_shared`` installed, so a stray
``import ai_council_shared`` in runner-core code passes unit tests, passes
pyright, and then fails on every VM at import time. That happened on
2026-07-28: a one-line import of a single string constant
(``mcp_config.SERVER_NAME``) landed in ``claude_code_runner``, and the toolkit
update failed its pre-swap smoke test on the VM with
``ModuleNotFoundError: No module named 'ai_council_shared'``. The blue/green
guard held and no VM was left broken, but nothing in CI had a chance to say so.

These tests reproduce the VM's closure by blocking the package and importing the
agent entry point in a subprocess — the same import the updater's smoke test
performs when it runs ``council-agent --version``.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

# The exact import the VM performs. ``council_agent.main`` pulls the dispatcher,
# which pulls ``claude_bridge.claude_code_runner`` — the whole runner core.
_VM_IMPORT_PROBE = textwrap.dedent(
    """
    import sys

    BLOCKED = "ai_council_shared"


    class _Blocker:
        \"\"\"Reproduce the VM: the package simply is not installed.\"\"\"

        def find_module(self, fullname, path=None):  # legacy API, harmless
            return None

        def find_spec(self, fullname, path=None, target=None):
            if fullname == BLOCKED or fullname.startswith(BLOCKED + "."):
                raise ModuleNotFoundError(
                    f"No module named {fullname!r}", name=fullname,
                )
            return None


    # Drop anything already imported so the blocker actually bites.
    for name in [m for m in sys.modules if m.split(".")[0] == BLOCKED]:
        del sys.modules[name]
    sys.meta_path.insert(0, _Blocker())

    import __TARGET_MODULE__  # noqa: F401

    print("OK")
    """,
)


def _import_under_vm_closure(module: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", _VM_IMPORT_PROBE.replace("__TARGET_MODULE__", module)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


class TestRunnerCoreImportClosure:
    def test_agent_entry_point_imports_without_ai_council_shared(self) -> None:
        """What the updater's smoke test does, before it can reach a VM."""
        result = _import_under_vm_closure("council_agent.main")
        assert result.returncode == 0, (
            "council_agent.main cannot be imported without ai_council_shared, so "
            "every developer-VM toolkit install will fail its pre-swap smoke "
            "test. Move the offending import to the Council-side surface, or "
            "duplicate the value with a drift test.\n\n" + result.stderr
        )

    def test_runner_core_imports_without_ai_council_shared(self) -> None:
        result = _import_under_vm_closure("claude_bridge.claude_code_runner")
        assert result.returncode == 0, (
            "claude_bridge.claude_code_runner is runner CORE and ships to the "
            "developer VM without ai_council_shared.\n\n" + result.stderr
        )

    def test_the_probe_actually_blocks(self) -> None:
        """A guard that cannot fail guards nothing — prove the blocker bites."""
        result = _import_under_vm_closure("ai_council_shared.mcp_config")
        assert result.returncode != 0
        assert "ai_council_shared" in result.stderr


class TestCouncilMcpServerNameDoesNotDrift:
    def test_local_constant_matches_shared(self) -> None:
        """The runner core duplicates the name instead of importing it; this is
        the pin that keeps the copy honest."""
        from ai_council_shared.mcp_config import SERVER_NAME
        from claude_bridge.claude_code_runner import _COUNCIL_MCP_SERVER_NAME

        assert _COUNCIL_MCP_SERVER_NAME == SERVER_NAME
