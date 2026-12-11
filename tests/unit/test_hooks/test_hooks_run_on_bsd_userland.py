"""What the hooks archive ships runs on a BSD userland (macOS), not only on GNU coreutils.

Two halves, each for what the other cannot see:

* the shell scripts the archive carries — the installer first among them — reach for no construct
  only the GNU userland has (``date +%N``, ``stat -c``, ``readlink -f``, the ``*sum`` tools,
  ``setsid``…). The suite runs on Linux, where the broken form and the portable one behave
  byte-identically, so only a static reading can see it. The population is read off the ``tar``
  that builds the archive; the list of constructs describes the two userlands, not this repository,
  so it does not drift with the code;
* the hook program on that userland: the KB-first gate runs beside stub ``date`` and ``stat`` that
  answer the way BSD's do, and must still let through a command that reads nothing in the project.

What it does not see: a GNU-only construct the list does not name, and a script outside the archive.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.council_hooks_program import kb_gate
from tests.unit.test_hooks.test_hooks_run_on_bash_3_2 import _shipped

ROOT = Path(__file__).resolve().parents[3]
HOOKS_DIR = ROOT / "scripts" / "hooks"

#: Constructs that exist in the GNU userland (coreutils, util-linux) and not in the BSD userland
#: macOS ships, keyed by the regex that finds a call, valued by what to do instead.
#:
#: This IS a hand-written list, and that is the right shape here — it describes the difference
#: between two operating systems, which does not change when this repository does. The population it
#: runs over (every shipped shell script) is derived.
GNU_ONLY = {
    r"\bdate\b[^\n|;&]*%[0-9]*N": "seconds only, or ask python3 (BSD date has no %N)",
    r"\bdate\s+(-d|--date)\b": "BSD date uses -j -f, not -d; or ask python3",
    r"\bstat\s+(-c|--format|--printf)\b": "BSD stat has -f with other formats; or ask python3",
    r"\bstat\s+-f\b": "GNU stat reads -f as --file-system; ask python3",
    r"\breadlink\s+-f\b": "cd+pwd (BSD readlink has no -f)",
    r"\bgrep\s+-[A-Za-z]*P\b": "a POSIX ERE with grep -E",
    r"\bbase64\s+(-w|--wrap)": "tr -d '\\n' (BSD base64 has no -w)",
    r"\bfind\b[^\n|;&]*-printf\b": "find -exec stat (BSD find has no -printf)",
    r"\b(md5sum|sha1sum|sha224sum|sha256sum|sha384sum|sha512sum)\b": (
        "`shasum -a 256` where the *sum tool is missing, or python3's hashlib (macOS has shasum, "
        "not the *sum tools)"
    ),
    r"\bsetsid\b": "the hook program's own detach (macOS has no setsid)",
}

_COMMENT = re.compile(r"^\s*#")

def _population() -> list[object]:
    return [pytest.param(script, id=str(script.relative_to(ROOT))) for script in _shipped()]


def _code_lines(path: Path) -> Iterator[tuple[int, str]]:
    """Lines that bash will execute — comments carry examples and prose."""
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not _COMMENT.match(line):
            yield number, line


def _offences(script: Path) -> list[str]:
    where = script.relative_to(ROOT) if script.is_relative_to(ROOT) else script.name
    return [
        f"{where}:{number}: {line.strip()}\n    use instead: {advice}"
        for pattern, advice in GNU_ONLY.items()
        for number, line in _code_lines(script)
        if re.search(pattern, line)
    ]


# ---------------------------------------------------------------------------
# The static half: no shipped script reaches for a GNU-only construct.
# ---------------------------------------------------------------------------


def test_the_reading_sees_each_construct(tmp_path: Path) -> None:
    """The known-answer control: a line per construct is caught, and its comment is not."""
    probe = tmp_path / "probe.sh"
    lines = [
        'now=$(date +%s%3N)', 'when=$(date -d "$x" +%s)', 'm=$(stat -c %Y "$f")', 'm=$(stat -f %m "$f")',
        'p=$(readlink -f "$0")', "grep -oP 'x' f", "base64 -w0 f", "find . -printf '%p'",
        'sha256sum "$f"', "setsid nohup x &",
    ]
    probe.write_text("\n".join([*lines, *(f"# {line}" for line in lines)]) + "\n")
    assert len(_offences(probe)) == len(GNU_ONLY), _offences(probe)


@pytest.mark.parametrize("script", _population())
def test_no_shipped_script_uses_a_gnu_only_construct(script: Path) -> None:
    offences = _offences(script)
    assert not offences, "GNU-only constructs break every macOS install:\n" + "\n".join(offences)


# ---------------------------------------------------------------------------
# The hook program on the userland: the gate itself.
# ---------------------------------------------------------------------------


def _real(tool: str) -> str:
    for candidate in (f"/bin/{tool}", f"/usr/bin/{tool}"):
        if Path(candidate).exists():
            return candidate
    found = shutil.which(tool)
    assert found, f"no real {tool} on this machine"
    return found


@pytest.fixture
def bsd_userland(tmp_path: Path) -> Path:
    """A bin directory whose ``date`` and ``stat`` behave the way BSD's do.

    ``date``: ``%N`` is not a conversion it knows, so the leftovers reach the output literally and the
    exit status stays 0. The clock also advances one second per call, which is how a run that
    crosses a second boundary looks.

    ``stat``: ``-c`` is not an option it has (it fails), ``-f`` is the format flag.
    """
    stub = tmp_path / "bsdbin"
    stub.mkdir()

    (stub / "date").write_text(
        "#!/bin/sh\n"
        f'counter="{stub}/.date-calls"\n'
        'n=$(cat "$counter" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$counter"\n'
        "case \"$*\" in\n"
        f'  *%N*|*%[0-9]N*) echo "$({_real("date")} +%s)$((n))N" ;;\n'
        f'  *) exec {_real("date")} "$@" ;;\n'
        "esac\n",
    )
    # BSD stat has no -c; -f is its format flag and means something else entirely to GNU stat
    # (--file-system), so the stub must ANSWER the BSD form rather than delegate it.
    (stub / "stat").write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        '  -c|--format|--printf) echo "stat: illegal option -- c" >&2; exit 1 ;;\n'
        "  -f)\n"
        '    fmt="$2"; shift 2; [ "$1" = "--" ] && shift\n'
        '    case "$fmt" in\n'
        f'      %m) exec {_real("stat")} -c %Y -- "$@" ;;\n'
        f'      %z) exec {_real("stat")} -c %s -- "$@" ;;\n'
        '      *) echo "stat: unsupported format $fmt" >&2; exit 1 ;;\n'
        "    esac ;;\n"
        f'  *) exec {_real("stat")} "$@" ;;\n'
        "esac\n",
    )
    for tool in ("date", "stat"):
        (stub / tool).chmod(0o755)
    return stub


@pytest.fixture
def council_home(tmp_path: Path) -> Path:
    """A HOME whose ``.claude.json`` registers ai-council — the gate's last check."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"ai-council": {"type": "http", "url": "http://localhost:1/mcp"}}}),
    )
    return home


def test_gate_allows_an_ops_command_on_bsd(
    bsd_userland: Path, council_home: Path, tmp_path: Path,
) -> None:
    """``command -v pandoc`` reads nothing in the project, so it must not be denied.

    The gate is the hook program (`council-hooks kb-gate`), run here beside a copy of the hook
    package. It is left to resolve the project over the network exactly as it does in production;
    whichever way that goes, ALLOW is the only correct answer for this command, so the assertion
    holds without stubbing the gateway.
    """
    project = tmp_path / "project"
    project.mkdir()
    payload = {
        "session_id": "bsd-probe",
        "transcript_path": str(tmp_path / "absent.jsonl"),
        "tool_name": "Bash",
        "hook_event_name": "PreToolUse",
        "tool_input": {"command": "command -v pandoc"},
    }
    package = tmp_path / "ai-council-conventions"
    shutil.copytree(HOOKS_DIR / "ai-council-conventions", package)
    result = subprocess.run(  # noqa: S603
        kb_gate(package),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{bsd_userland}:{os.environ['PATH']}",
            "HOME": str(council_home),
            "CLAUDE_PROJECT_DIR": str(project),
            "AI_COUNCIL_HOOK_LOG": "0",
            # The program reads its key beside the hooks root: a private one (ADR-123).
            "AI_COUNCIL_HOOKS_ROOT": str(tmp_path / "hooks-root"),
        },
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, f"the gate must always exit 0: {result.stderr}"
    assert "permissionDecision" not in result.stdout, (
        "a command that reads nothing in the project was DENIED on a BSD userland:\n"
        f"{result.stdout}"
    )
