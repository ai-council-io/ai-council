"""A file written through Bash is a write — for the audit's guard of ADR-178 item 1.

Stage 5's first item-1 runs (2026-09-28) wrote every file with `cat >> billing/payouts.py <<'EOF'`,
not with Edit. Two things were blind to that at once:

* the audit's "rules before the first write" counted Edit/Write/MultiEdit/NotebookEdit only, so a
  run that wrote through Bash had no first write at all — the guard of item 1 could not go red on
  the very runs it was meant to judge;
* arm B handed the waiting parts that carry rules over in the refusal before a Write or an Edit,
  and let a Bash write through, so their rules came beside the write's result — after it.

`delivery_audit.bash_writes` answered both while arm B ran: the audit counts what it names, and
`deliver-to-agent.sh` asked it (`--bash-write`) before a Bash call. Arm B was decided A and removed
on 2026-10-12, and the question with it; the audit's count stays. What it cannot see is said once,
in its docstring: a file written by a program the command runs (`python3 - <<'EOF' … open(p, "w")`,
a build) is not named, and it never guesses.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest

from tests.unit.test_hooks.audit_transcripts import (
    _load,
    _parked,
    _part,
    _queue_body,
    _queued,
    _rec,
    _run,
    _Transcript,
)


@pytest.fixture
def audit() -> ModuleType:
    return _load("delivery_audit_bash_writes", "delivery_audit.py")


HEREDOC_APPEND = "cat >> billing/payouts.py <<'EOF'\ndef pay(a, b):\n    return a > b and b >> 1\nEOF"


@pytest.mark.parametrize(("command", "expected"), [
    # The shape every agent of stage 5 wrote with. The body is Python fed to `cat`: its `>` and
    # `>>` are the program's text, not the shell's, and name no file.
    (HEREDOC_APPEND, ["billing/payouts.py"]),
    ("cat > ./billing/x.py << EOF\nx = 1\nEOF\npython3 -m pytest -q", ["billing/x.py"]),
    ("cd billing && cat >> payouts.py <<'EOF'\nx = 1\nEOF", ["payouts.py"]),
    ('python3 -c "print(1)" > out.txt', ["out.txt"]),
    ("sed -i 's/a/b/' billing/money.py", ["billing/money.py"]),
    ("sed -i.bak -e 's/a/b/' -e 's/c/d/' a.py b.py", ["a.py", "b.py"]),
    ("sed -Ei 's/x;y/z/' c.py", ["c.py"]),
    ("grep -n x a.py | tee -a notes.txt", ["notes.txt"]),
    ("cp a.py b.py && mv c.py d.py", ["b.py", "c.py", "d.py"]),
    ("rm -f build/out.o", ["build/out.o"]),
    ("truncate -s 0 log.txt", ["log.txt"]),
    ("git checkout -- a.py", ["a.py"]),
    ("git restore a.py", ["a.py"]),
    ("x 2>err.log", ["err.log"]),
    # A descriptor's number is the redirect's, not a file argument of the command before it.
    ("sed -i 's/a/b/' f.py 2>/dev/null", ["f.py"]),
    # Writes whose file the command line does not name: counted, never guessed.
    ("git apply fix.patch", []),
    ("find . -name '*.py' | xargs sed -i 's/a/b/'", []),
    # Not writes.
    ("python3 -m pytest -q 2>&1 | tail -5", None),
    ("ls -la > /dev/null 2>&1", None),
    ("echo hi >&2", None),
    ('echo "a > b"', None),
    ("sed -n '1,5p' a.py", None),
    ("git restore --staged a.py", None),
    ("git apply --check fix.patch", None),
    ("tee < in.txt", None),
    ("ls a#b # > c", None),
    ("find . -type f -not -path './.git/*' | head -50 && cat billing/payouts.py", None),
    # The declared blind spot: a program the command runs writes the file.
    ("python3 - <<'EOF'\nopen('a.py', 'w').write('x')\nEOF", None),
])
def test_the_command_line_names_what_it_writes(audit: ModuleType, command: str, expected: list[str] | None) -> None:
    assert audit.bash_writes(command) == expected


def test_a_command_the_shell_could_not_parse_is_judged_by_its_signature(audit: ModuleType) -> None:
    """An unclosed quote: no tokens, so no file can be named — but a redirect is still a write."""
    assert audit.bash_writes('echo "unclosed > f') == []
    assert audit.bash_writes('echo "unclosed') is None


# ---------------------------------------------------------------------------
# The guard: "rules before the first write" sees a write through Bash
# ---------------------------------------------------------------------------


def _failed(t: _Transcript, use: str, text: str) -> None:
    """A result the runtime marks as an error that no hook wrote: the command ran and failed."""
    t.records.append(_rec("user", t._next(), t.session, message={  # noqa: SLF001
        "role": "user", "content": [{"type": "tool_result", "tool_use_id": use, "is_error": True, "content": text}]}))


def _write_through_bash(root: Path) -> None:
    # A: the render queued whole, handed over by refusing the Bash write, which is then re-issued —
    # the rules were in the window before the write that went through.
    a = _Transcript("s-bash-a")
    a.call("toolu_ra", "Read", {"file_path": "/r/services/h.py"})
    a.ok("toolu_ra")
    a.context("toolu_ra", _queued("services/h.py"))
    append = {"command": "cat >> services/h.py <<'EOF'\nx = 1\nEOF"}
    a.call("toolu_wa", "Bash", append)
    a.deny("toolu_wa", "Bash", "1 deferred item(s)", _queue_body("rule-h"))
    a.call("toolu_wa2", "Bash", append)
    a.ok("toolu_wa2")
    a.write(root / "-tmp-bash" / "s-bash-a.jsonl")
    # B before the fix: one part beside a read, then the Bash write went through, and the part with
    # the rule came beside the write's own result — after it.
    b = _Transcript("s-bash-b", start=100)
    b.call("toolu_rb", "Read", {"file_path": "/r/services/g.py"})
    b.ok("toolu_rb")
    b.context("toolu_rb", _parked("services/g.py", 2))
    b.call("toolu_lb", "Bash", {"command": "ls"})
    b.ok("toolu_lb")
    b.context("toolu_lb", _part("services/g.py", 1, 2))
    b.call("toolu_wb", "Bash", {"command": "cat >> services/g.py <<'EOF'\nx = 1\nEOF"})
    b.ok("toolu_wb")
    b.context("toolu_wb", _part("services/g.py", 2, 2, "rule-g"))
    b.write(root / "-tmp-bash" / "s-bash-b.jsonl")
    # A Bash write that exited non-zero RAN: `sed -i` changed the file before the tests failed. Only a
    # refusal means it did not run.
    c = _Transcript("s-bash-c", start=200)
    c.call("toolu_wc", "Bash", {"command": "sed -i 's/a/b/' services/k.py && python3 -m pytest -q"})
    _failed(c, "toolu_wc", "Exit code 1\n1 failed, 3 passed")
    c.write(root / "-tmp-bash" / "s-bash-c.jsonl")


def test_a_write_through_bash_is_a_first_write_and_the_guard_can_tell_before_from_after(
    audit: ModuleType, tmp_path: Path,
) -> None:
    _write_through_bash(tmp_path / "root")
    main = _run(audit, tmp_path / "root")["populations"]["main/interactive"]
    assert main["before_work.first_writes"] == 3, main
    assert main["before_work.rules_before"] == 1, "A: the queue's refusal put the rules before the write"
    assert main["before_work.rules_only_after"] == 1, "B before the fix: the rule came after the Bash write"
    assert main["before_work.no_rules_seen"] == 1, "a write that exited non-zero still changed the file"
    assert main["writes.bash"] == 4, "four Bash writes, the refused one among them"


def test_two_files_that_share_a_tail_are_not_one_file(audit: ModuleType, tmp_path: Path) -> None:
    """`/r/ba.py` ends with `a.py`: the rules of one are not the rules of the other. A Bash target is
    often relative — `cd` first, then `cat > a.py` — so the tail it shares with a longer path must
    stop at a directory boundary."""
    t = _Transcript("s-tail")
    t.call("toolu_r", "Read", {"file_path": "/r/ba.py"})
    t.ok("toolu_r")
    t.context("toolu_r", _queued("ba.py"))
    t.call("toolu_n", "Grep")
    t.deny("toolu_n", "Grep", "1 deferred item(s)", _queue_body("rule-a"))
    t.call("toolu_w", "Bash", {"command": "cat > a.py <<'EOF'\nx = 1\nEOF"})
    t.ok("toolu_w")
    t.write(tmp_path / "root" / "-tmp-tail" / "s-tail.jsonl")
    main = _run(audit, tmp_path / "root")["populations"]["main/interactive"]
    assert main["before_work.first_writes"] == 1 and main["before_work.no_rules_seen"] == 1, main


def test_a_refusal_written_by_an_older_client_is_read_like_a_prefixed_one(audit: ModuleType, tmp_path: Path) -> None:
    """Clients before 2.1.278 wrote a hook's refusal as its reason alone, with no `PreToolUse:<Tool>
    hook error:` in front — 3 988 queue and rulebook refusals and 622 gate refusals in this machine's
    transcripts of 2.1.247-2.1.277. Read only in the prefixed form, a host still on such a client
    would show no refusal at all, and a write the refusal stopped would count as the first write."""
    t = _Transcript("s-bare")
    t.call("toolu_r", "Read", {"file_path": "/r/services/o.py"})
    t.ok("toolu_r")
    t.context("toolu_r", _queued("services/o.py"))
    t.call("toolu_w", "Bash", {"command": "cat >> services/o.py <<'EOF'\nx = 1\nEOF"})
    t.records.append(_rec("user", t._next(), t.session, message={  # noqa: SLF001
        "role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_w", "is_error": True, "content": (
            "Bash was not run yet — this session is receiving 1 deferred item(s) first.\n\n"
            + _queue_body("rule-o"))}]}))
    t.call("toolu_w2", "Bash", {"command": "cat >> services/o.py <<'EOF'\nx = 1\nEOF"}, tokens=400)
    t.ok("toolu_w2")
    t.write(tmp_path / "root" / "-tmp-bare" / "s-bare.jsonl")
    main = _run(audit, tmp_path / "root")["populations"]["main/interactive"]
    assert main["reissue.queue.requests"] == 1 and main["reissue.queue.input_tokens"] == 400, main
    assert main["before_work.first_writes"] == 1 and main["before_work.rules_before"] == 1, main


def test_a_write_that_went_through_without_the_rulebook_is_counted(audit: ModuleType, tmp_path: Path) -> None:
    """Item 3's guard (preregistration `knowledge/decision/af4709b3…`): in arm B a subagent is sent the
    rulebook only before its first Write or Edit, so a Bash write before that goes through with no
    rulebook in the window. A write the rulebook's refusal stopped changed nothing; its re-issue went
    through WITH the rulebook."""
    t = _Transcript("s-norulebook")
    t.call("toolu_b1", "Bash", {"command": "cat > services/n.py <<'EOF'\nx = 1\nEOF"})
    t.ok("toolu_b1")
    edit = {"file_path": "/r/services/n.py", "old_string": "x", "new_string": "y"}
    t.call("toolu_e1", "Edit", edit)
    t.deny("toolu_e1", "Edit", "the project rulebook in full",
           "Project rules:\n  [MUST] Book rule body. (convention/book-rule)")
    t.call("toolu_e2", "Edit", edit)
    t.ok("toolu_e2")
    t.write(tmp_path / "root" / "-tmp-norulebook" / "s-norulebook.jsonl")
    main = _run(audit, tmp_path / "root")["populations"]["main/interactive"]
    assert (main["writes.went_through"], main["writes.without_rulebook"]) == (2, 1), main
