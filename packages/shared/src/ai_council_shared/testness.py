"""Shared test-source detection for analysis and read paths (M6).

Single source of truth for the question "does this path / FQN belong to
test code or test fixtures?". Used by the analysis-worker write path (to
mark nodes with ``is_test``), by L5 pattern detection (patterns whose
participants are all test code), by L0 stack detection (manifests inside
test fixtures must not contribute to the project technology stack), and
by read-side filters.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath

#: Directory names that mark everything beneath them as test code.
TEST_DIR_PARTS: frozenset[str] = frozenset({
    "tests", "test", "__tests__", "testdata", "spec", "specs", "e2e",
})

#: Words that mark test code when they OPEN a directory name or an FQN segment — `testsuite`,
#: `test-framework`, `testing-utils`, Odoo's `test_mail_enterprise` addon.
#:
#: What it gets wrong: a product whose DOMAIN is testing — a test-management tool, a QA platform, a
#: fixture library — names its own production code `testing`, `test_runs`, `testsuite`, and this
#: rule takes that code out of every architecture-facing read (L4 groups, L7 subsystems, L9
#: reliability, blast radius, `exclude_tests`), silently: nothing comes back empty to notice it by.
#: No project on the stand is such a product (measured 2026-09-23); the exact names above carry the
#: same risk for a package called `test` or `spec`.
#:
#: What it does not see: a test word that comes LATER in the name. `git_test` is a project and
#: `attestation` a feature, so a later word cannot decide — and with it go `load_test`, `e2e_tests`
#: and the .NET `ServiceLib.Tests`, which stay production. `testografsdk` (an SDK for the Testograf
#: service) is why the word must be whole, not a prefix; `e2e-encryption` why `e2e` counts only as
#: a whole name.
#:
#: Measured 2026-09-23 over every project on the stand (ADR-155): each directory name the first word
#: newly marks is test code or a test fixture — Keycloak's `testsuite` (588 files), `test-framework`
#: (382), `testsuite-providers` (165), Odoo's `test_*` addons, `testing-utils` mocks.
TEST_LEADING_WORDS: frozenset[str] = frozenset({"test", "tests", "testing", "testsuite", "testframework"})

_WORD_SEPARATOR = re.compile(r"[-_.]")


def _names_test_code(name: str) -> bool:
    """Whether one directory name or FQN segment marks test code: as a whole, or by its first word."""
    lowered = name.lower()
    return lowered in TEST_DIR_PARTS or _WORD_SEPARATOR.split(lowered, maxsplit=1)[0] in TEST_LEADING_WORDS


_TEST_FILE_PREFIXES = ("test_",)
_TEST_FILE_MARKERS = (".test.", ".spec.", "_test.")
_TEST_FILE_NAMES = ("conftest.py",)


def is_test_path(path: str) -> bool:
    """True when a repo-relative file path points into test code/fixtures."""
    if not path:
        return False
    p = PurePosixPath(str(path).replace("\\", "/"))
    if any(_names_test_code(part) for part in p.parts[:-1]):
        return True
    name = p.name.lower()
    if name in _TEST_FILE_NAMES:
        return True
    if name.startswith(_TEST_FILE_PREFIXES):
        return True
    return any(marker in name for marker in _TEST_FILE_MARKERS)


def is_test_fqn(fqn: str) -> bool:
    """True when an entity FQN's importable part points into test code.

    Works on canonical path-style FQNs (``<pid>::python_class/tests.unit.x.TestY``,
    ``ts_module/ui.src.__tests__.app``) — dotted segments mirror the file path.
    Namespace-style FQNs (C# / C++ / PHP) carry no path information; callers
    must use :func:`is_test_path` on the node's ``file_path`` for those.
    """
    if not fqn:
        return False
    tail = fqn.split("::", 1)[-1]
    importable = tail.split("/", 1)[-1] if "/" in tail else tail
    return any(_names_test_code(segment) for segment in importable.split("."))


def is_test_node(fqn: str, properties: Mapping[str, object]) -> bool:
    """Whether a node is test code — the rule the write path marks by, in one place.

    An explicit ``is_test`` decides (L1 marks namespaces whose declaring files are all tests,
    and L2 re-carries that mark); without one, the node's ``file_path``/``path`` or its FQN
    decides. `analysis_worker.storage.node_row` marks the graph by this rule, and a layer
    that judges "production" in memory (L9 reliability) asks the same question — two copies of
    the rule would call one package production in the score and test code in the graph.
    """
    if "is_test" in properties:
        value = properties["is_test"]
        return value is True or value == "true"
    path = properties.get("file_path") or properties.get("path") or ""
    return is_test_path(str(path)) or is_test_fqn(fqn)


def test_only_namespaces(
    declarations: list[tuple[str, str]],
    separator: str = ".",
) -> set[str]:
    """Namespaces declared EXCLUSIVELY in test files.

    ``declarations`` is a list of (repo-relative file path, namespace)
    pairs. Each file contributes to its namespace and every ancestor
    prefix. A namespace whose declaring files are all test paths is test
    noise (fixture namespaces like Shop.Models carry no path in their
    FQN, so this is the only reliable signal).
    """
    ns_flags: dict[str, list[bool]] = {}
    for path, namespace in declarations:
        if not namespace:
            continue
        parts = namespace.split(separator)
        flag = is_test_path(path)
        for i in range(1, len(parts) + 1):
            prefix = separator.join(parts[:i])
            ns_flags.setdefault(prefix, []).append(flag)
    return {ns for ns, flags in ns_flags.items() if flags and all(flags)}
