"""A heredoc body must not be read as shell code once the hook has parsed the payload.

`telemetry_written_paths` strips heredoc bodies and quoted blocks LINE BY LINE. Every test
it has passes the command as a real multi-line string, so the stripper works in all of them.

The hook does not deliver it that way. Fields are joined by US and split with a single
`read`, which reads ONE line — so the jq `clean` flattens `\t\n\r` to spaces before the
command is handed over. Measured 2026-08-27, same input both ways:

    multi-line  (what the unit tests pass)   ->  /tmp/x.md
    flattened   (what the hook passed)       ->  /tmp/x.md, now(, 2>, **word

Every state machine in the stripper is line-oriented, so on one line there is nothing to
strip and the heredoc body is scanned as shell. Each garbage value is derivable:

    > now() - interval    word `now()`  -> `)` stripped  ->  now(
    > 2>&1                word `2>&1`   -> `&` stripped  ->  2>
    >= 2                  word `>=`     -> `>` stripped  ->  =
    > **word …            word `**word,`                 ->  **word,

which is exactly the shape observed live: on 2026-08-26 the stream carried 549 such values
against 353 real paths, and on 08-27 50 against 21 — still climbing after the line-oriented
stripper had been written, because it never received lines.

So these tests drive the WHOLE hook with a real JSON payload. A test that calls
`telemetry_written_paths` directly cannot fail here, whatever the defect: it hands over the
shape the hook destroys.

Since HK-3.1 the hook is the program's `agent-telemetry`, which reads the payload as JSON and hands
the command on whole; the bash fields, `read` and the `jq`/python parsers are gone, and with them
the test of the fallback parser. These tests still drive the whole hook, so a program that flattens
the command on its way to `crate::written` is red here.
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_hooks.test_agent_telemetry_hook import _run

# A markdown document written through a heredoc — what this repository writes every day.
# The quoted lines are prose; not one of them is a redirection.
_HEREDOC_COMMAND = """cat > docs/note.md <<'EOF'
# Note

> now() - interval '1 day'
> 2>&1
> **bold, opening a quoted line
>= 2

Done.
EOF
"""


def _paths(bodies: list[dict]) -> list[str]:
    return [b["payload"]["file_path"] for b in bodies]


def _project(tmp_path: Path) -> dict[str, str]:
    """The project these commands write into: a write is reported only for a file that is there."""
    project = tmp_path / "proj"
    (project / "docs").mkdir(parents=True)
    for name in ("docs/note.md", "inside.txt", "real.txt"):
        (project / name).write_text("x\n")
    return {"CLAUDE_PROJECT_DIR": str(project)}


class TestAHeredocBodyIsNotScannedAsShell:
    """The subject. Every value below is prose the hook reported as a written file."""

    def test_prose_quoted_inside_a_heredoc_is_not_reported_as_a_path(
        self, tmp_path: Path,
    ) -> None:
        bodies = _run(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": _HEREDOC_COMMAND},
                "session_id": "s-heredoc",
            },
            tmp_path,
            expect=1,
            env_extra=_project(tmp_path),
        )
        assert _paths(bodies) == ["docs/note.md"], (
            f"the heredoc body was scanned as shell code: {_paths(bodies)}"
        )

    def test_a_body_line_naming_a_real_file_is_still_prose(self, tmp_path: Path) -> None:
        """The case that can still fail. A write is reported only for a file that is there
        (`written_files`), so prose like `now(` is dropped whether or not the body was stripped —
        the test above cannot go red on a flattened command any more. A body line that reads as a
        redirect INTO A FILE THE PROJECT HOLDS can: flattened, it is shell, and the file is named."""
        command = "cat > docs/note.md <<'EOF'\nThe log goes:\n> inside.txt\nEOF\n"
        bodies = _run(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": command},
                "session_id": "s-heredoc-real-name",
            },
            tmp_path,
            expect=0,
            env_extra=_project(tmp_path),
        )
        assert _paths(bodies) == ["docs/note.md"], (
            f"the heredoc body was scanned as shell code: {_paths(bodies)}"
        )

    def test_the_real_write_still_arrives(self, tmp_path: Path) -> None:
        """CONTROL, and it is the half a careless fix would destroy.

        The module exists because a heredoc write produced no event at all (AF-331).
        Silencing the prose by narrowing what counts as a write would pass the test above
        and remove the reason the module was written. The two must move apart: the path
        stays, the prose goes.
        """
        bodies = _run(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": _HEREDOC_COMMAND},
                "session_id": "s-heredoc-control",
            },
            tmp_path,
            expect=1,
            env_extra=_project(tmp_path),
        )
        assert "docs/note.md" in _paths(bodies), (
            "the heredoc's own redirection was lost — the module's whole purpose"
        )

    def test_a_quote_spanning_lines_still_hides_its_contents(self, tmp_path: Path) -> None:
        """CONTROL on the other stripper: an open quote must survive the line break.

        This is the half that WAS fixed before (a multi-line `sh -c` block), and it is
        checked here because the same flattening disables it too — the quote tracker is
        fed line by line by the same loop.
        """
        # The redirection inside the quotes targets a REAL file, not /dev/null: /dev/* is
        # discarded by a later rule and a missing file by the existence check, so either would
        # make this pass whether or not the quote was stripped — a control that cannot fail.
        command = (
            'sh -c "\n  echo one > inside.txt\n"\n'
            'echo done > real.txt\n'
        )
        bodies = _run(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": command},
                "session_id": "s-quote",
            },
            tmp_path,
            expect=1,
            env_extra=_project(tmp_path),
        )
        assert _paths(bodies) == ["real.txt"], f"quoted block leaked: {_paths(bodies)}"
