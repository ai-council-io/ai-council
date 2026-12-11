"""A multi-line quoted argument is DATA, not shell code (AF-382).

`_telemetry_shell_code` strips heredoc bodies for exactly this reason. A quoted
string that opens on one line and closes on another is the same kind of thing and
was not stripped, so each of its inner lines was read as shell code on its own.

Measured 2026-08-27 on the live telemetry table: 552 garbage `file_path` rows on
one day against 339 real paths, values like `now(` (from `now() - interval …`) and
`2>` (from `2>&1`). The session id on those rows was the session running the very
commands that produced them.

The controls are the point. Fixing over-collection here can silently create
UNDER-collection — the defect the extractor was written to remove — so the suite
asserts both directions: the quoted body contributes nothing, AND a real path is
still found before it, after it, and inside a heredoc.
"""

from __future__ import annotations

import functools
import os
import subprocess
import tempfile

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env


@functools.cache
def _extraction_home() -> str:
    """A HOME of the test's own for the program's extraction: it reads its places, and the hooks'
    root follows HOME."""
    return tempfile.mkdtemp(prefix="written-paths-home-")


def _written(command: str) -> list[str]:
    """Run the real extractor — the hook program's, since HK-3.1. A fake would only echo the author's belief."""
    done = subprocess.run(  # noqa: S603
        [str(program()), "written-paths"],
        input=command, capture_output=True, text=True, check=False,
        env={**os.environ, **hook_isolation_env(), "HOME": _extraction_home()},
    )
    return [line for line in done.stdout.splitlines() if line.strip()]


MULTILINE_QUOTED = (
    "docker exec pg sh -c 'psql -c \"\n"
    "SELECT count(*) FROM t\n"
    "WHERE occurred_at > now() - interval '\"'\"'8 days'\"'\"';\"' 2>&1 | tail\n"
)


def test_a_multi_line_quoted_body_contributes_no_paths() -> None:
    assert _written(MULTILINE_QUOTED) == [], (
        "the inner lines of a quoted argument were read as shell code — this is the "
        "AF-382 defect, whose live signature was `now(` from `now() - interval`"
    )


def test_the_extractor_still_finds_a_real_written_path() -> None:
    """Positive control: without it the test above passes on a dead extractor."""
    assert _written('sed -i "s/a/b/" CLAUDE.md') == ["CLAUDE.md"]


def test_a_heredoc_body_is_still_stripped_and_its_target_kept() -> None:
    assert _written("cat > /tmp/x.md <<'EOF'\n> quoted prose\nEOF\n") == ["/tmp/x.md"]


def test_shell_after_the_closing_quote_is_still_read() -> None:
    """The under-collection control: the fix must not swallow the rest of the line."""
    command = "docker exec c sh -c 'echo \"\nmulti\nline\"' && sed -i \"s/x/y/\" README.md\n"
    assert _written(command) == ["README.md"]


# --- The second half of AF-382, found by measuring the live stream ---------------
#
# The first fix tracked quote state across lines and DELIBERATELY did not model
# backslash escaping: its comment estimated the cost as "one extra line kept". The
# live stream refuted that within minutes — garbage kept arriving at the same rate,
# because the commands that produce it are written `sh -c "psql -c \"...\""`, where
# an escaped quote flipped the state and every inner line leaked again.
#
# Note what the discriminating input needs: the redirect token. A rewrite of the
# case that dropped the `>` answered `[]` on the broken version too, and the
# mutation went green on it — a vacuous input that looked like a reproduction.

ESCAPED_QUOTES = (
    'docker exec pg sh -c "psql -U \\"$U\\" -d telemetry -c \\"\n'
    "SELECT count(*) FROM client_hook_event\n"
    "WHERE occurred_at > now() - interval '3 minutes'\n"
    '\\"" 2>&1 | tail -3\n'
)


def test_an_escaped_quote_does_not_reopen_the_body() -> None:
    assert _written(ESCAPED_QUOTES) == [], (
        "an escaped quote inside a double-quoted argument flipped the scanner's "
        "state, so the SQL comparison `occurred_at > now()` was read as a redirect "
        "and `now(` was recorded as a written file"
    )


def test_a_real_path_after_an_escaped_body_still_lands() -> None:
    """Under-collection control for the escaping branch, on the same shape."""
    command = (
        'docker exec c sh -c "echo \\"\n'
        "a > now()\n"
        'b\\"" && sed -i "s/x/y/" README.md\n'
    )
    assert _written(command) == ["README.md"]


# --- The form the live stream actually carried --------------------------------
#
# Three hand-built reproductions in a row answered correctly while the stream kept
# producing garbage. The input was finally CAPTURED rather than reconstructed, and it
# was neither multi-line nor escaped: a plain one-line quoted argument. A shell
# metacharacter inside a quoted span is data, and reading it as syntax cost both
# directions at once -- `now(` recorded as a file, and the sed target lost.


def test_a_redirect_inside_a_one_line_quoted_argument_is_not_a_redirect() -> None:
    assert _written('psql -c "SELECT 1 WHERE a > now()"') == [], (
        "an SQL comparison inside a quoted argument was read as a redirection"
    )


def test_the_same_holds_for_single_quotes() -> None:
    assert _written("psql -c 'SELECT 1 WHERE a > now()'") == []


def test_a_sed_script_containing_a_pipe_still_yields_its_target() -> None:
    """Under-collection half: the pipe inside the script truncated the match."""
    assert _written('sed -i "s|aaa|bbb|" CLAUDE.md') == ["CLAUDE.md"]


def test_a_quoted_redirect_target_is_still_captured() -> None:
    """The control that forbids the cheap fix: dropping quoted spans loses this."""
    assert _written('echo hi > "/tmp/real.txt"') == ["/tmp/real.txt"]


def test_a_target_containing_a_space_is_a_declared_blind_spot() -> None:
    """Pinned, not fixed -- and it is NOT a regression of the masking change.

    The scan splits on whitespace, so a quoted target with a space in it is cut at
    the space. Measured byte-identical before and after the masking fix:
    `echo hi > "/tmp/real name.txt"` yielded `/tmp/real` in both. Pinned here so
    that closing it later is a deliberate act rather than a surprise, and so this
    test cannot be read as evidence the case works.
    """
    assert _written('echo hi > "/tmp/real name.txt"') == ["/tmp/real"]


def test_a_plain_redirect_is_still_captured() -> None:
    assert _written("echo hi > /tmp/real.txt") == ["/tmp/real.txt"]


def test_a_sed_call_does_not_reach_into_the_next_line() -> None:
    """The last live form: the sed match ran past its own invocation.

    `[^;|&]*` crossed the newline into the NEXT command and the separator class
    `[[:space:]]` matched that newline, so the target became a word from the
    following line -- live, that was the `2` of `2>&1`. Both halves are asserted at
    once: the garbage is gone AND the real target is recovered.
    """
    command = 'sed -i "s/a/b/" target.txt\nuv run pytest x 2>&1 | tail\n'
    assert _written(command) == ["target.txt"]
