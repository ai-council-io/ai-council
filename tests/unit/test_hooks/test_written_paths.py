"""`telemetry_written_paths` must not read a document's prose as shell code.

The module had NO tests, which is how this shipped: it was written to close AF-331 (a
heredoc write recorded no `file_edit` event at all) and its author checked that writes are
FOUND, never that prose is not.

Measured 2026-08-26, from the MCP Live panel rather than from any check here: `file_edit`
rows carrying `file_path: Ось`, `file_path: **СЛОВАРЬ`, `file_path: по`. A heredoc body is
data, `>` is the markdown blockquote marker, and the scanner read every quoted line's first
word as a redirection target.

Both directions are asserted here on purpose. A fix that silences prose by narrowing what
counts as a write would pass the first half and destroy the module's reason to exist — so
every write shape it claims to recognise has a control below.
"""
from __future__ import annotations

import functools
import os
import subprocess
import tempfile

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env


@functools.cache
def _home() -> str:
    """A HOME of the test's own: the program reads its places, and the hooks' root follows HOME."""
    return tempfile.mkdtemp(prefix="written-paths-home-")


def written(command: str) -> list[str]:
    """Ask the real extraction — the hook program's, since HK-3.1 — the way the hook does."""
    out = subprocess.run(  # noqa: S603
        [str(program()), "written-paths"],
        input=command,
        env={**os.environ, **hook_isolation_env(), "HOME": _home()},
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in out.stdout.splitlines() if line]


# The four shapes reproduced before the fix. Each is a line of ordinary Russian or English
# prose inside a heredoc; none is a redirection.
PROSE = [
    pytest.param("> Единственная величина, которую хотелось бы померить", "Единственная",
                 id="markdown-blockquote"),
    pytest.param(">> вложенная цитата тоже", "вложенная", id="nested-blockquote"),
    pytest.param("assert wrong >= FLOOR", "=", id="bare-comparison"),
    pytest.param("текст\n> по построению", "по", id="quote-after-a-newline"),
]


@pytest.mark.parametrize(("body", "leaked"), PROSE)
def test_a_heredoc_body_is_not_read_as_shell(body: str, leaked: str) -> None:
    paths = written(f"cat > doc.md <<'EOF'\n{body}\nEOF")
    assert leaked not in paths, (
        f"prose inside a heredoc produced the written path {leaked!r}. A heredoc body is "
        "data, not shell code — `>` there is a blockquote marker."
    )


def test_the_opener_line_still_carries_its_redirection() -> None:
    """The control for the check above: stripping bodies must not strip the write itself.

    Without this, 'drop the whole heredoc' would pass every prose test and delete the
    capability AF-331 added.
    """
    assert written("cat > doc.md <<'EOF'\n> quoted\nEOF") == ["doc.md"]


WRITE_SHAPES = [
    pytest.param("cat > docs/a.md <<'EOF'\nx\nEOF", "docs/a.md", id="redirect"),
    pytest.param("echo hi | tee build/out.log", "build/out.log", id="tee"),
    pytest.param('sed -i "s/a/b/" scripts/x.sh', "scripts/x.sh", id="sed-i"),
    pytest.param('python3 - <<PY\nPath("docs/b.md").write_text(s)\nPY', "docs/b.md",
                 id="write_text-inside-a-heredoc"),
    pytest.param('python3 - <<PY\nopen("docs/c.md", "w").write(s)\nPY', "docs/c.md",
                 id="open-w-inside-a-heredoc"),
]


@pytest.mark.parametrize(("command", "expected"), WRITE_SHAPES)
def test_every_write_shape_the_module_claims_is_still_found(command: str, expected: str) -> None:
    """Two of these live INSIDE heredoc bodies, which is why bodies are kept for the
    python scan and dropped only for the shell scan."""
    assert expected in written(command)


def test_a_terminator_ends_the_body_rather_than_the_command() -> None:
    """A redirection AFTER a heredoc must still be seen — otherwise the stripper would eat
    the rest of a multi-command line and under-report every write following one."""
    command = "cat > first.md <<'EOF'\n> quoted\nEOF\necho done > second.log"
    assert written(command) == ["first.md", "second.log"]

# --- the shape that actually produced the defect, contributed by session ai-council-c0 ---
#
# They measured their own night: 34 files written through a heredoc, 15 of them carrying a
# markdown blockquote at the start of a line, 33 such lines. Their command shape is a real
# input rather than a fixture invented by whoever wrote the fix — which is what makes it
# worth pinning separately.
#
# Their PREDICTION was that the fix leaves `$D/file.md` and drops the quotes. Measured, it
# leaves NOTHING: the redirect target is a variable, and a variable is this module's oldest
# declared blind spot (AF-331). So on their traffic the module under-reports rather than
# over-reports — a different gap, and the safe direction. Recorded because the difference
# between "what the author of the fix expects" and "what the mechanism does" is the only
# thing a test can carry forward.


def test_the_real_traffic_shape_drops_the_quoted_prose() -> None:
    command = 'cat > "$D/file.md" <<\'EOF\'\n> a quoted line\n> a second one\nEOF'
    assert written(command) == [], (
        "the target is a variable, so nothing can be named — and no word of the quoted "
        "prose may be named either"
    )


def test_the_same_shape_with_a_literal_path_still_reports_the_write() -> None:
    """The control for the case above: it must fail for the VARIABLE, not for the quotes.

    Without this, a fix that simply dropped every quoted redirect target would pass the
    test above and lose a whole class of real writes.
    """
    command = 'cat > "docs/file.md" <<\'EOF\'\n> a quoted line\nEOF'
    assert written(command) == ["docs/file.md"]
