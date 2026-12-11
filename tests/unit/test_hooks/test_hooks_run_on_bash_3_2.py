"""Every shell script the hooks archive carries runs on bash 3.2 — the shell macOS runs it under.

The installer (`scripts/install-hooks.sh`) is such a script, and so is anything else the archive
ships with a `.sh` name; on macOS `/bin/bash` is 3.2.57. The suite runs on Linux, where `/bin/bash`
is 5.x, so a construct 3.2 lacks is invisible to every other test here. A script that does not
parse exits 2 (`knowledge/note/fe67957bcf694c50a5b34dcff358d427`).

Three checks, each for what the others cannot see:

* a STATIC list of bash 4+ constructs, over every shipped script — finds a construct on a path no
  test drives; it cannot see what a construct does at run time;
* every shipped script PARSES under bash 3.2 — the real parser, for what no list names;
* every here-document survives an apostrophe under bash 3.2 — bash 3.2 reads the body of `$(…)`
  as text and counts its quotes, so a heredoc inside one parses only while its quotes happen to
  balance; this finds it before somebody's comment unbalances them.

What it does not see: what a construct does when its line runs (an empty array under `set -u`) on
a path the release gate's bash 3.2 leg does not drive (`run-tests.sh hooks-bash32`), and Apple's
own patches to 3.2.57 (`bash_3_2.py`). Without docker the bash 3.2 checks SKIP and say so.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest

from tests.unit.test_distribution.test_hooks_tarball_covers_registrations import BUILD_SCRIPT, _covered
from tests.unit.test_hooks.bash_3_2 import install_bash_3_2

ROOT = Path(__file__).resolve().parents[3]
INSTALLER = ROOT / "scripts" / "install-hooks.sh"

_COMMENT = re.compile(r"^\s*#")


@cache
def _shipped() -> tuple[Path, ...]:
    """Every shell script in the hooks archive, read off the `tar` that builds it."""
    found: set[Path] = set()
    for directory, member in _covered(BUILD_SCRIPT):
        path = ROOT / directory / member
        if path.is_dir():
            found.update(path.rglob("*.sh"))
        elif path.suffix == ".sh":
            found.add(path)
    scripts = tuple(sorted(found))
    # A known answer, not a count: the installer ships in the archive and is bash.
    assert INSTALLER in scripts, scripts
    return scripts


def _id(path: Path) -> str:
    return str(path.relative_to(ROOT / "scripts"))


# ---------------------------------------------------------------------------
# Reading a script: which lines are bash, and where the here-documents are.
# ---------------------------------------------------------------------------

_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def _heredocs(lines: list[str]) -> list[tuple[int, int, int]]:
    """(operator line, first body line, terminator line) for each here-document, 0-based.

    An operator with no terminator line after it is not a here-document — a `<<` inside a string.
    """
    found: list[tuple[int, int, int]] = []
    index = 0
    while index < len(lines):
        start = index + 1
        if not _COMMENT.match(lines[index]):
            for dash, _quote, word in _HEREDOC.findall(lines[index]):
                end = next((j for j in range(start, len(lines))
                            if (lines[j].lstrip("\t") if dash else lines[j]) == word), None)
                if end is None:
                    break
                found.append((index, start, end))
                start = end + 1
        index = start
    return found


def _bash_lines(path: Path) -> list[tuple[int, str]]:
    """(line number, text) of the lines bash itself reads: no comments, no here-document bodies."""
    lines = path.read_text(encoding="utf-8").splitlines()
    inside = {n for _op, start, end in _heredocs(lines) for n in range(start, end + 1)}
    return [(n + 1, line) for n, line in enumerate(lines) if n not in inside and not _COMMENT.match(line)]


def _without_strings(line: str) -> str:
    return re.sub(r"'[^']*'", "''", re.sub(r'"(?:[^"\\]|\\.)*"', '""', line))


# ---------------------------------------------------------------------------
# The static half: no construct bash 3.2 lacks.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Rule:
    pattern: str
    instead: str
    #: Matched with quoted strings removed — for syntax, which a string only mentions.
    outside_strings: bool = True


#: Constructs bash 3.2 does not have. Like `GNU_ONLY` in the BSD gate, this list describes two
#: versions of bash, not this repository, so it does not drift with the code; the scripts it runs
#: over are derived. Each rule carries a sample it must catch and one it must not (below).
BASH_4_ONLY: dict[str, _Rule] = {
    "mapfile": _Rule(r"\b(mapfile|readarray)\b",
                     "`while IFS= read -r line; do …; done <<< \"$text\"` (mapfile is bash 4.0)"),
    "declare-attribute": _Rule(r"\b(declare|local|typeset)\s+-[A-Za-z]*[Anlug]",
                               "an indexed array or a plain variable (-A, -n, -l, -u, -g are bash 4.x)"),
    "case-modification": _Rule(r"\$\{[!#]?[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?(\^|,)",
                               "`tr '[:upper:]' '[:lower:]'` (${x,,} and ${x^^} are bash 4.0)", False),
    "transformation": _Rule(r"\$\{[^}]*@[QEPAaKkUuL]\}", "printf %q (${x@Q} is bash 4.4)", False),
    "pipe-stderr": _Rule(r"\|&", "`2>&1 |` (|& is bash 4.0)"),
    "append-both": _Rule(r"&>>", "`>> file 2>&1` (&>> is bash 4.0)"),
    "coproc": _Rule(r"\bcoproc\b", "a background job and a fifo (coproc is bash 4.0)"),
    "case-fallthrough": _Rule(r";;&|(?<!;);&(?!&)", "separate case arms (;& and ;;& are bash 4.0)"),
    "fd-variable": _Rule(r"(?<!\$)\{[A-Za-z_][A-Za-z0-9_]*\}[<>]", "a fixed descriptor number (bash 4.1)"),
    "test-v": _Rule(r"\[\[?\s+-v\s|\btest\s+-v\s", "`[ -n \"${name+set}\" ]` (-v is bash 4.2)"),
    "negative-subscript": _Rule(r"[A-Za-z_][A-Za-z0-9_]*\[-[0-9]+\]",
                                "`a[$(( ${#a[@]} - 1 ))]` (negative subscripts are bash 4.3)", False),
    "wait-option": _Rule(r"\bwait\s+-[A-Za-z]*[nfp]", "`wait \"$pid\"` (wait -n is bash 4.3)"),
    "shopt-option": _Rule(
        r"\bshopt\s+-[su]\s+[^;&|#]*\b(globstar|lastpipe|inherit_errexit|direxpand|autocd|checkjobs"
        r"|globasciiranges|localvar_inherit|localvar_unset|assoc_expand_once|patsub_replacement)\b",
        "no such shell option before bash 4"),
    "printf-time": _Rule(r"%\([^)]*\)T", "`date` (%(…)T is bash 4.2)", False),
    "bash-5-variable": _Rule(
        r"\$(EPOCHSECONDS|EPOCHREALTIME|SRANDOM|BASHPID)\b|\$\{(EPOCHSECONDS|EPOCHREALTIME|SRANDOM|BASHPID)(?!:-)",
        "`${NAME:-}` and a fallback when it is empty: bash 3.2 has no such variable, and under "
        "`set -u` the bare name is fatal", False),
    "unicode-escape": _Rule(r"\$'[^']*\\[uU][0-9A-Fa-f]", "printf with the UTF-8 bytes (\\u is bash 4.2)", False),
    "brace-step": _Rule(r"\{-?[0-9]+\.\.-?[0-9]+\.\.-?[0-9]+\}|\{0[0-9]+\.\.[0-9]+\}",
                        "a counting loop (stepped and padded ranges are bash 4.0)"),
    "read-option": _Rule(r"\bread\b[^;&|]*\s-[A-Za-z]*[Ni]\b|\bread\b[^;&|]*\s-t\s*[0-9]*\.[0-9]",
                         "`read -r` with a whole-second -t (-N, -i and fractions are bash 4.x)"),
    # The first `:` must open a substring, not a `:-` / `:=` / `:?` / `:+` operator.
    "negative-length": _Rule(r"\$\{[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?:(?![-=?+])[^}:]*:\s*-[0-9]",
                             "an explicit length (a negative length is bash 4.2)", False),
    "local-options": _Rule(r"\blocal\s+-\s*($|;)", "save and restore with `set +o` (local - is bash 4.4)"),
    # Not a missing construct but a missing exemption: before 4.4, `set -u` calls an EMPTY array
    # unbound, and the hook stops at that line. Written always, not only where the array can be
    # empty, because emptiness is a run-time fact no list can see.
    "empty-array": _Rule(r"\$\{[A-Za-z_][A-Za-z0-9_]*\[[@*]\]\}",
                         '`${name[@]+"${name[@]}"}`, which bash 3.2 expands to nothing when empty', False),
}

_GUARDED = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\[([@*])\]\+"\$\{\1\[\2\]\}"\}')

#: For each rule: a line it must catch, and a line beside it that it must leave alone.
_SAMPLES: dict[str, tuple[str, str]] = {
    "mapfile": ('mapfile -t parts <<< "$x"', 'while IFS= read -r part; do :; done <<< "$x"'),
    "declare-attribute": ("local -A seen=()", "local -a parts=()"),
    "case-modification": ('lower="${name,,}"', 'v="${stamp/,/.}"'),
    "transformation": ('printf "%s" "${x@Q}"', 'printf "%s" "${x[@]+x}"'),
    "pipe-stderr": ("make |& tee log", "sep='[^;|&]'"),
    "append-both": ("make &>> log", "make >> log 2>&1"),
    "coproc": ("coproc reader { cat; }", "reader & pid=$!"),
    "case-fallthrough": ("  a) x ;;&", "  a) x >&2; y ;;"),
    "fd-variable": ('exec {fd}>"$f"', 'cat ${f}>out'),
    "test-v": ("if [[ -v name ]]; then", 'if [ -n "${name+set}" ]; then'),
    "negative-subscript": ("unset 'kept[-1]'", 'unset "kept[$(( ${#kept[@]} - 1 ))]"'),
    "wait-option": ("wait -n", 'wait "$pid"'),
    "shopt-option": ("shopt -s globstar", "shopt -s nullglob"),
    "printf-time": ("printf '%(%s)T' -1", "printf '%s' x"),
    "bash-5-variable": ('now="$EPOCHSECONDS"', 'now="${EPOCHSECONDS:-}"'),
    "unicode-escape": (f"dash=$'{chr(92)}u2014'", f"tab=$'{chr(92)}t'"),
    "brace-step": ("for i in {1..10..2}; do", "for i in 1 2 3; do"),
    "read-option": ("read -N 1 key", "read -r -a parts <<< x"),
    "negative-length": ('"${x:0:-1}"', '"${x: -1}" "${t:-${cfg:-5}}"'),
    "local-options": ("  local -", "  local -a seen=()"),
    "empty-array": ('for f in "${files[@]}"; do', 'for f in ${files[@]+"${files[@]}"}; do'),
}


def _offences(line: str) -> list[str]:
    code = _GUARDED.sub("", line)
    bare = _without_strings(code)
    return [name for name, rule in BASH_4_ONLY.items()
            if re.search(rule.pattern, bare if rule.outside_strings else code)]


def test_every_rule_has_a_sample() -> None:
    assert set(_SAMPLES) == set(BASH_4_ONLY)


@pytest.mark.parametrize("name", sorted(BASH_4_ONLY))
def test_each_rule_catches_its_construct_and_only_it(name: str) -> None:
    """The control for the list: a rule nothing triggers, or that fires on the safe form, is noise."""
    caught, allowed = _SAMPLES[name]
    assert name in _offences(caught), f"{name} misses {caught!r}"
    assert _offences(allowed) == [], f"{allowed!r} is the safe form, flagged by {_offences(allowed)}"


@pytest.mark.parametrize("script", _shipped(), ids=_id)
def test_no_shipped_script_uses_a_construct_bash_3_2_lacks(script: Path) -> None:
    offences = [
        f"{_id(script)}:{number}: {line.strip()}\n    use instead: {BASH_4_ONLY[name].instead}"
        for number, line in _bash_lines(script) for name in _offences(line)
    ]
    assert not offences, "macOS runs every hook under bash 3.2:\n" + "\n".join(offences)


# ---------------------------------------------------------------------------
# bash 3.2 itself.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def bash_3_2(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory whose `bash` is 3.2.57, for the front of PATH."""
    found = install_bash_3_2(tmp_path_factory.mktemp("bash-3.2"))
    if isinstance(found, str):
        pytest.skip(f"bash 3.2 is not available here, so this check did not run: {found}")
    return found


def _parse(shell: Path, script: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [str(shell), "-n", str(script)], capture_output=True, text=True, check=False, timeout=60,
    )


@pytest.mark.beyond_bash_3_2("the control compares the instrument with a host bash newer than 3.2")
def test_the_instrument_is_bash_3_2_and_not_the_host_s(bash_3_2: Path) -> None:
    """The positive control: on the host's bash `mapfile` exists, on the instrument it must not."""
    probe = ('printf "%s|" "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"; '
             'mapfile -t x <<< "a" 2>/dev/null && echo has-mapfile')
    host = subprocess.run(["bash", "-c", probe], capture_output=True, text=True, check=False)  # noqa: S607
    ours = subprocess.run([str(bash_3_2 / "bash"), "-c", probe], capture_output=True, text=True, check=False)  # noqa: S603
    assert ours.stdout == "3.2|", ours.stdout + ours.stderr
    assert host.stdout != ours.stdout, "the host's bash is 3.2 too: these checks compare nothing here"


def test_the_leg_runs_under_the_bash_it_names() -> None:
    """The release gate runs the hook tests a second time with bash 3.2 first on PATH
    (`run-tests.sh hooks-bash32`, which sets HOOK_TESTS_BASH). If that PATH did not reach the
    tests, the leg would run them under the host's bash and stay green about nothing."""
    if os.environ.get("HOOK_TESTS_BASH") != "3.2":
        pytest.skip("checks the bash 3.2 leg of the release gate, and this is not that run")
    version = subprocess.run(
        ["bash", "-c", 'printf %s "$BASH_VERSION"'],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=30,
    ).stdout
    assert version.startswith("3.2."), f"the leg says bash 3.2, and `bash` on PATH is {version!r}"


@pytest.mark.parametrize("script", _shipped(), ids=_id)
def test_every_shipped_script_parses_on_bash_3_2(bash_3_2: Path, script: Path) -> None:
    """A hook that does not parse exits 2, and PreToolUse reads 2 as BLOCK: every call stops."""
    parsed = _parse(bash_3_2 / "bash", script)
    assert parsed.returncode == 0, f"{_id(script)} does not parse on bash 3.2:\n{parsed.stderr}"


def _heredoc_in_a_substitution(shell: Path, script: Path, where: Path) -> list[int]:
    """Line numbers of here-documents that stop parsing once their body holds an apostrophe.

    Judged only on a script that parses as it is: on one that does not, every probe fails, and the
    answer would name every here-document in the file.
    """
    assert _parse(shell, script).returncode == 0, (
        f"{script.name} does not parse on bash 3.2 as it is, so the probe cannot judge it — "
        "the parse test names why"
    )
    lines = script.read_text(encoding="utf-8").splitlines()
    fragile = []
    for operator, start, _end in _heredocs(lines):
        probe = where / f"{script.name}.{operator}"
        probe.write_text("\n".join([*lines[:start], "a probe's apostrophe", *lines[start:]]) + "\n")
        if _parse(shell, probe).returncode != 0:
            fragile.append(operator + 1)
    return fragile


def test_the_probe_tells_a_heredoc_in_a_substitution_from_one_in_a_function(
    bash_3_2: Path, tmp_path: Path,
) -> None:
    """The control for the probe: the same heredoc, once where 3.2 parses it and once where it scans."""
    script = tmp_path / "both.sh"
    script.write_text(
        "f() {\n  cat <<'EOF'\nbody\nEOF\n}\n"
        "x=$(cat <<'EOF'\nbody\nEOF\n)\n"
        'y="$(f)"\n',
    )
    assert _parse(bash_3_2 / "bash", script).returncode == 0
    assert _heredoc_in_a_substitution(bash_3_2 / "bash", script, tmp_path) == [6]


@pytest.mark.parametrize("script", _shipped(), ids=_id)
def test_no_here_document_lives_inside_a_command_substitution(
    bash_3_2: Path, script: Path, tmp_path: Path,
) -> None:
    fragile = _heredoc_in_a_substitution(bash_3_2 / "bash", script, tmp_path)
    assert not fragile, (
        f"{_id(script)}: the here-document at line(s) {fragile} sits inside $(…). bash 3.2 reads that "
        "body as text and counts its quotes, so one apostrophe in it stops the whole script parsing. "
        "Put the heredoc in a function and substitute the function: `_f() { python3 - <<'PY' … PY }; "
        'x=$(_f)`.'
    )
