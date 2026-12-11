"""Guards for the council-agent slim-bundle invariant + the git_http copy.

council-agent's pyproject deliberately omits ``ai-council-shared`` to stay slim:
the agent depends on the council-agent / proto / bridge packages only. Since
RN-D25 a VM runs the host-runtime venv, which carries ai_council_shared for its
other services, so an ``ai_council_shared`` import in council_agent code would
no longer crash there — it would silently rest on a package the agent never
declared, and break the first install of council-agent on its own. Unit tests
run in the full workspace where ai_council_shared IS installed, so they can't
catch this at runtime — these static guards do.
"""
from __future__ import annotations

import ast
import pathlib

import council_agent


def _toplevel_imports(src: str) -> set[str]:
    mods: set[str] = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module.split(".")[0])
    return mods


# The first-party packages council-agent declares (and the runtime smoke imports:
# `import council_agent, ai_council_proto, claude_bridge`). Any other first-party
# package the agent imports is one it does not declare.
_BUNDLED_FIRST_PARTY = frozenset({"council_agent", "ai_council_proto", "claude_bridge"})


def _workspace_package_names(repo_root: pathlib.Path) -> set[str]:
    """Top-level import names of every workspace package (`packages/*/src/<name>`
    and `services/*/src/<name>`) — i.e. everything "first-party"."""
    names: set[str] = set()
    for base in ("packages", "services"):
        for src in (repo_root / base).glob("*/src"):
            for pkg in src.iterdir():
                if pkg.is_dir() and (pkg / "__init__.py").exists():
                    names.add(pkg.name)
    return names


def test_council_agent_only_imports_bundled_first_party() -> None:
    """Generalised slim-bundle guard: council-agent may import ONLY the
    first-party packages its bundle ships. Importing any other workspace package
    (ai_council_shared, a sibling service, …) would not assemble on a VM. This is
    the test that would have caught the ai_council_shared.git_http regression —
    unit tests run in the full workspace and can't see the missing dep at import."""
    repo_root = pathlib.Path(__file__).resolve().parents[3]
    forbidden = _workspace_package_names(repo_root) - _BUNDLED_FIRST_PARTY
    pkg_dir = pathlib.Path(council_agent.__file__).parent
    offenders: dict[str, list[str]] = {}
    for py in pkg_dir.rglob("*.py"):
        bad = _toplevel_imports(py.read_text(encoding="utf-8")) & forbidden
        if bad:
            offenders[str(py.relative_to(pkg_dir))] = sorted(bad)
    assert not offenders, (
        f"council-agent bundle ships only {sorted(_BUNDLED_FIRST_PARTY)}; these "
        f"files import other first-party packages absent on a VM "
        f"(ModuleNotFoundError → toolkit smoke fails): {offenders}"
    )


def test_git_http_copies_are_identical() -> None:
    """The council-agent-local copy must stay equal in OUTPUT to the shared one
    the orchestrator uses, so the HTTP/2 hardening, the ``insteadOf`` immunity
    and the permanent-error classification are the SAME rule on both sides of
    the slim-bundle split.

    Every public name is compared, not just the first one: the copies drifted
    silently once already, and a helper that exists on one side only is a
    guarantee that the two runtimes disagree about ADR-025 the day it matters.
    """
    from ai_council_shared import git_http as shared
    from council_agent import git_http as agent

    assert sorted(agent.__all__) == sorted(shared.__all__)
    assert agent.resilient_git_http_args() == shared.resilient_git_http_args()
    assert agent.credential_helper_args("u", "t") == shared.credential_helper_args("u", "t")

    url = "https://gl.example.test/group/repo.git"
    assert agent.identity_url_rewrite_args(url) == shared.identity_url_rewrite_args(url)
    assert agent.identity_url_rewrite_args(url, "", url) == shared.identity_url_rewrite_args(
        url, "", url,
    )

    assert agent.PERMANENT_REMOTE_ERROR_PATTERNS == shared.PERMANENT_REMOTE_ERROR_PATTERNS
    assert agent.INSTEADOF_REMEDY_HINT == shared.INSTEADOF_REMEDY_HINT
    for stderr in ("Host key verification failed.", "fatal: HTTP 502", ""):
        assert agent.is_permanent_remote_error(stderr) == shared.is_permanent_remote_error(
            stderr,
        )


def test_identity_rewrite_pins_both_tables() -> None:
    """``insteadOf`` alone is not immunity: ``pushInsteadOf`` is a separate
    table git consults ONLY when pushing, so a rewrite planted there would
    hijack exactly the operation the 2026-08-21 incident died on."""
    from council_agent.git_http import identity_url_rewrite_args

    url = "https://gl.example.test/group/repo.git"
    assert identity_url_rewrite_args(url) == [
        "-c", f"url.{url}.insteadOf={url}",
        "-c", f"url.{url}.pushInsteadOf={url}",
    ]
    # Empty entries are dropped rather than emitting a nonsense ``url..insteadOf``
    # key — callers pass "the remote's pushurl", which is usually unset.
    assert identity_url_rewrite_args("", url, "") == identity_url_rewrite_args(url)
    assert identity_url_rewrite_args() == []
