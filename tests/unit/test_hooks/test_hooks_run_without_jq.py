"""What the hooks archive ships runs on a machine that has no ``jq``, because ``jq`` is not ours to require.

A customer's ``jq`` was removed by a deferred system upgrade, and every part of the hooks that
reached for it switched itself off in silence: the KB-first gate, the self-update, the whole of
``config.json`` (``knowledge/note/3fbf6f13f73c473ba41b361331d1b2bb``). ``python3`` >= 3.9 is the
genuine hard dependency — ``install-hooks.sh`` refuses to install without it — and ``jq`` is a
speed-up the installer only notes.

Two halves:

* the shell scripts the archive carries (the installer first among them) never turn themselves off
  when ``jq`` is absent, and never call ``jq`` with no interpreter beside it. Deliberately coarse: it
  cannot tell whether a python3 twin computes the same thing;
* the hook program on a PATH where ``jq`` cannot answer reasons exactly as it does with ``jq``. Parity
  is the assertion rather than a fixed expected value: it holds whether or not a Council is reachable
  from wherever the suite runs, and the control says the with-jq run reasoned at all.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.unit.test_hooks.test_hooks_run_on_bash_3_2 import _shipped

ROOT = Path(__file__).resolve().parents[3]

_COMMENT = re.compile(r"^\s*#")

#: A guard that turns "no jq" into "this hook does nothing", with no other signal.
#: The exact shape the customer hit; also ``&>/dev/null`` and ``exit 0`` variants.
_JQ_EXIT_GUARD = re.compile(r"command\s+-v\s+jq\b[^\n]*(\|\|[^\n]*\b(exit|return)\b|\|\|\s*\{[^\n]*\bexit\b)")

#: Any call of jq in command position.
_JQ_CALL = re.compile(r"(?:^|[|;&(]|\$\(|\bthen\b|\belse\b|\bdo\b)\s*jq\s")


def _code_lines(path: Path) -> Iterator[tuple[int, str]]:
    """Lines bash will execute — comments carry prose and examples."""
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not _COMMENT.match(line):
            yield number, line


# ---------------------------------------------------------------------------
# The userland the broken version cannot survive: a PATH with no jq.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def no_jq_path(tmp_path_factory: pytest.TempPathFactory) -> str:
    """The real PATH with one directory in front, holding a ``jq`` that always refuses.

    WHAT THIS DOES NOT EMULATE, and it is a deliberate trade: ``command -v jq`` still
    finds something here, so this fixture cannot exercise code that branches on jq's
    PRESENCE — the static half of this file forbids that shape. What it emulates exactly
    is **jq cannot answer**, whether it is absent, too old, or a wrapper of some other
    program wearing the name.

    The first cut of this fixture rebuilt PATH as a farm of symlinks to every executable
    except jq. It looked more faithful and was less so: ``python3`` on this machine is a
    pyenv SHIM that locates its own root relative to its own path, so reached through a
    symlink in a temporary directory it stalled — a hang that exists nowhere but in the
    emulator. An emulator of somebody else's machine needs a positive control, and this
    one failed it.
    """
    stub = tmp_path_factory.mktemp("nojq-bin")
    (stub / "jq").write_text(
        "#!/bin/sh\n"
        "# Stands in for a machine with no usable jq. Silent and non-zero: that is what\n"
        "# the shared reader must survive, and it must not be told apart from absence.\n"
        "exit 127\n",
    )
    (stub / "jq").chmod(0o755)
    return f"{stub}{os.pathsep}{os.environ.get('PATH', '')}"


def test_the_probe_itself_is_a_real_probe(no_jq_path: str) -> None:
    """Positive control, in both directions.

    A probe PATH on which jq still ANSWERS makes every test below vacuous. The BSD
    sibling of this file learned that the hard way: its first ``date`` stub matched a
    pattern the code never produced, delegated to GNU date, and two key tests passed
    while measuring nothing.
    """
    real = subprocess.run(  # noqa: S603
        ["jq", "-n", "1"],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert real.returncode == 0 and real.stdout.strip() == "1", (
        "this machine has no working jq, so 'jq cannot answer' cannot be told from "
        "'jq answered' — install jq to run this gate meaningfully"
    )

    stubbed = _run(["jq", "-n", "1"], path=no_jq_path)
    assert stubbed.returncode != 0, "jq still answers on the probe PATH — the stub is not in front"
    assert not stubbed.stdout.strip(), stubbed.stdout

    # Everything else must still resolve to the machine's own tool, or a failure below
    # would be about the fixture rather than about jq. `command -v` is a shell builtin,
    # so it is asked through a shell — and asked on the PROBE path, which is the thing
    # under suspicion.
    for needed in ("bash", "python3", "curl", "git", "date", "grep", "sed"):
        resolved = _bash(f"command -v {needed}", path=no_jq_path)
        assert resolved.returncode == 0, f"{needed} is unreachable on the probe PATH"
        assert resolved.stdout.strip() == (shutil.which(needed) or ""), (
            f"{needed} resolves to {resolved.stdout.strip()!r} on the probe PATH but to "
            f"{shutil.which(needed)!r} normally — the fixture is changing more than jq"
        )


#: Generous for a loaded machine and small enough that a starved run fails fast.
_HOOK_TIMEOUT_S = 30


def _run(
    argv: list[str],
    *,
    stdin: str = "",
    path: str | None = None,
    **env: str,
) -> subprocess.CompletedProcess[str]:
    """Run a command, and take its whole process group down with it on timeout.

    `subprocess.run(timeout=…)` kills only the DIRECT child, and a `bash -c` pipeline leaves its
    grandchildren running ("killing a process means cleaning up its subtree").
    `start_new_session=True` puts the child in its own process group so `killpg` reaches everything
    it spawned.

    No `cwd` parameter: callers forward `**env`, so any named parameter here can be
    captured by an environment variable that happens to share its name.
    """
    environment = {**os.environ, **env}
    if path is not None:
        environment["PATH"] = path
    with subprocess.Popen(  # noqa: S603
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
        start_new_session=True,
    ) as process:
        try:
            out, err = process.communicate(stdin, timeout=_HOOK_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            process.wait()
            raise
        return subprocess.CompletedProcess(argv, process.returncode, out, err)


def _bash(script: str, *, path: str | None = None, stdin: str = "", **env: str) -> subprocess.CompletedProcess[str]:
    return _run(["bash", "-c", script], stdin=stdin, path=path, **env)


# ---------------------------------------------------------------------------
# The static half: no shipped script switches itself off because a convenience tool is absent.
# ---------------------------------------------------------------------------


def test_the_reading_sees_both_shapes() -> None:
    """The known-answer control: each shape is caught, and the forms beside it are not."""
    assert _JQ_EXIT_GUARD.search("command -v jq >/dev/null 2>&1 || exit 0")
    assert _JQ_EXIT_GUARD.search("command -v jq &>/dev/null || { echo no; exit 0; }")
    assert not _JQ_EXIT_GUARD.search("if ! command -v jq >/dev/null 2>&1; then echo note; fi")
    assert _JQ_CALL.search('id=$(jq -r .session_id <<< "$x")')
    assert _JQ_CALL.search("cat f | jq .a")
    assert not _JQ_CALL.search("echo \"install jq (e.g. 'sudo apt-get install -y jq')\"")


@pytest.mark.parametrize("script", _shipped(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_shipped_script_turns_itself_off_when_jq_is_absent(script: Path) -> None:
    """``command -v jq || exit 0`` is how a whole mechanism disappears in silence."""
    offences = [
        f"{script.relative_to(ROOT)}:{number}: {line.strip()}"
        for number, line in _code_lines(script)
        if _JQ_EXIT_GUARD.search(line)
    ]
    assert not offences, (
        "a missing jq must degrade to python3, never disable the script:\n" + "\n".join(offences)
    )


@pytest.mark.parametrize("script", _shipped(), ids=lambda p: str(p.relative_to(ROOT)))
def test_every_shipped_script_that_calls_jq_carries_a_python3_twin(script: Path) -> None:
    """A jq call with no interpreter anywhere in the file has no fallback by construction.

    Coarse on purpose — it cannot check that the twin computes the same thing. What it does catch
    is the shape that shipped: a bare ``jq`` added to a file that has no other parser in it.
    """
    calls = [
        f"{script.relative_to(ROOT)}:{number}: {line.strip()}"
        for number, line in _code_lines(script)
        if _JQ_CALL.search(line)
    ]
    if not calls:
        return
    assert "python3" in script.read_text(), (
        "these jq calls have no interpreter fallback anywhere in the file, so the script is "
        "inert on a host without jq:\n" + "\n".join(calls)
    )


# ---------------------------------------------------------------------------
# The behavioural half: the hook program, on the PATH where jq cannot answer.
# ---------------------------------------------------------------------------


@pytest.fixture
def council_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"ai-council": {"type": "http", "url": "http://localhost:1/mcp"}}}),
    )
    return home


def _hook_log(tmp_path: Path, name: str) -> Path:
    return tmp_path / f"{name}.log"


def test_the_kb_gate_reaches_the_same_verdict_without_jq(
    no_jq_path: str, council_home: Path, tmp_path: Path,
) -> None:
    """The gate is the project's strongest control, and it must reason alike on a host without jq.

    The instrument is the gate's own log, not its verdict: whether a given payload
    ends in DENY depends on project resolution over the network, which is not the
    property under test and is not the same everywhere the suite runs. The BRANCH
    the gate takes is the property, it is logged, and it must be the same on both
    PATHs. The control is that the with-jq run reasoned at all — a run that logged
    no step cannot pass by matching another run that logged none.
    """
    project = tmp_path / "project"
    project.mkdir()
    (project / "module.py").write_text("x = 1\n")
    payload = {
        "session_id": "probe-gate",
        "transcript_path": str(tmp_path / "absent.jsonl"),
        "tool_name": "Read",
        "hook_event_name": "PreToolUse",
        "tool_input": {"file_path": str(project / "module.py")},
    }
    # The PATH without jq is what a host without it hands the program.
    gate = [str(program()), "--agent", "claude-code", "kb-gate"]
    steps: list[list[str]] = []
    for index, path in enumerate((None, no_jq_path)):
        # Each run starts on a pristine HOME: a resolution cached by the first run would send the
        # second down the cache branch, and that is not the property under test.
        home = tmp_path / f"council-home-{index}"
        shutil.copytree(council_home, home)
        log = _hook_log(tmp_path, f"gate-{index}")
        result = _run(
            gate,
            stdin=json.dumps(payload),
            path=path,
            HOME=str(home),
            AI_COUNCIL_STATE_ROOT=str(tmp_path / f"state-{index}"),
            CLAUDE_PROJECT_DIR=str(project),
            AI_COUNCIL_HOOK_LOG="1",
            AI_COUNCIL_HOOK_LOG_FILE=str(log),
        )
        assert result.returncode == 0, f"the gate must always exit 0: {result.stderr}"
        written = log.read_text() if log.exists() else ""
        steps.append([line.split("STEP: ", 1)[1] for line in written.splitlines() if "STEP: " in line])

    assert steps[0], "control failed — the gate logged no reasoning WITH jq, so parity proves nothing"
    assert steps[1] == steps[0], (
        "the KB-first gate takes a different path on a host without jq:"
        f"\n  with jq: {steps[0]}\n  without: {steps[1]}"
    )
