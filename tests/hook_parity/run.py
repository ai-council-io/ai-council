"""One run of one hook, the way Claude Code runs it, in a sandbox nothing else shares — and what it did.

What it does not see:

- a write outside the sandbox — into the payload's ``cwd``, or under a literal ``/tmp`` path.
  ``tests/unit/test_hooks/test_every_hook_keeps_its_state_under_one_root.py`` refuses the literals;
- the hook log and the side logs beside it (observers, every line carries a time and a pid), and
  ``TMPDIR`` (a temporary file has a random name);
- what the hook reads from the machine outside the sandbox — the payload's ``cwd``, git, the PATH's
  programs. Two runs can see it move;
- a detached child that clears its environment. Children are waited for by a mark in their
  environment (``/proc/<pid>/environ``: Linux only); one still running when the wait ends is killed
  and the observation says it was not settled;
- a time or a run id the hook made up: each is a token (``tests.hook_parity.normalize``) in what is
  observed — the output, the requests and the files, whose sha256 is taken of the tokened text;
- the hook's own path where its output names it — a refusal says which file sent it, and the reference
  and the candidate are two files by construction: it reads ``<hook>`` (``SELF``) in both.

The environment is built from scratch, never inherited: the operator's own ``AI_COUNCIL_*`` would
otherwise point a replayed hook at the live Council with a real token. Only PATH and the locale pass
through; HOME, TMPDIR, the state root, the log and every place the hook trees declare (the gate's
``privately_placed``) are the sandbox's, and the Council is the double, with a token nobody issued.
The sandbox has one path for every run, so a path printed by one implementation is the same path
printed by the other.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from tests.hook_parity.double import CouncilDouble, Request
from tests.hook_parity.normalize import Normalizer, shape
from tests.hook_table import PROGRAM, TABLE_AGENT
from tests.waiting import wait_until_blocking

RUN_MARK = "AI_COUNCIL_HOOK_PARITY_RUN"
#: Where planted text names the Council double; replaced by its address in every run.
COUNCIL = "{council}"
TOKEN = "aic_hook_parity"
#: What the hook's own path reads as in its output.
SELF = "<hook>"
_PASSED_THROUGH = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")


@dataclass(frozen=True)
class Implementation:
    """One way to run one hook: the command, and the hook tree (``<root>/ai-council-*``) it belongs to."""

    name: str
    hooks_root: Path
    argv: tuple[str, ...]


def bash_hook(name: str, hooks_root: Path, script: str) -> Implementation:
    found = sorted(hooks_root.glob(f"*/{script}"))
    if len(found) != 1:
        raise LookupError(f"{hooks_root} holds {len(found)} hooks named {script}, not one")
    return Implementation(name, hooks_root, (str(found[0]),))


def program_hook(name: str, hooks_root: Path, subcommand: str, agent: str = TABLE_AGENT) -> Implementation:
    """The program as an install places it, ``<hooks root>/ai-council-bin/council-hooks``, run as
    the argv that ``sh -c`` makes of its registration, ``"<path> --agent <agent> <subcommand>"``
    (HK-2 step 4; the agent named since HK-7.7 — Claude Code's, whose bash hooks are the reference).
    It does not see what that shell would change: a path with a space in it."""
    binary = hooks_root / "ai-council-bin" / PROGRAM
    if not binary.is_file():
        raise LookupError(f"no {binary}: place the program first (trees.with_program)")
    return Implementation(name, hooks_root, (str(binary), "--agent", agent, subcommand))


@dataclass(frozen=True)
class Expectation:
    """A known answer: what the REFERENCE must do on a case before the sample counts as judged.
    ``None`` leaves a part unchecked; files are sandbox-relative (``state/<session>/…``)."""

    exit_code: int | None = 0
    stdout: Any = None
    requests: tuple[tuple[str, str], ...] | None = None
    files_absent: tuple[str, ...] = ()
    files_present: tuple[str, ...] = ()


@dataclass(frozen=True)
class Case:
    """A payload, the files planted before the run (sandbox-relative path -> text), and maybe its answer."""

    payload: dict[str, Any]
    setup: Mapping[str, str] = field(default_factory=dict)
    expect: Expectation | None = None
    label: str = ""


@dataclass(frozen=True)
class Observation:
    exit_code: int | None
    stdout: Any
    stderr: str | None
    requests: tuple[Request, ...]
    files: tuple[tuple[str, str], ...]
    settled: bool


@dataclass(frozen=True)
class _Ran:
    code: int | None
    out: str
    err: str


class Sandbox:
    """The one place every run of a comparison happens: ``<work>/sandbox``, emptied before each run."""

    def __init__(self, work: Path, double: CouncilDouble, places: Iterable[str], settle_s: float) -> None:
        self.root = work / "sandbox"
        self.home, self.state, self.logs, self.tmp = (self.root / part for part in ("home", "state", "log", "tmp"))
        self.log_file = self.logs / "hooks.log"
        self._double = double
        self._places = tuple(sorted(set(places)))
        self._settle_s = settle_s

    def run(self, implementation: Implementation, case: Case, timeout_s: float) -> Observation:
        self._reset(case.setup)
        mark = uuid.uuid4().hex
        cwd = _cwd_of(case.payload, self.home)
        ran = _launch(implementation.argv, json.dumps(case.payload), cwd, self._environment(mark, cwd), timeout_s)
        settled = _settle(mark, self._settle_s)
        # The sandbox's own path is handed to the hook too (HOME, the state root): an id in it — a
        # session's scratch directory is named by one — stays literal, as anything the case gave does.
        given = json.dumps(case.payload) + "\n" + "\n".join(case.setup.values()) + "\n" + str(self.root)
        # One numbering per dimension: a value changed in one does not renumber, and so redden, another.
        own = implementation.argv[0]
        stdout = Normalizer(given).value(_stdout(ran.out.replace(own, SELF)))
        stderr = (Normalizer(given).text(ran.err.replace(own, SELF).strip()) or None) if ran.code != 0 else None
        return Observation(
            exit_code=ran.code, stdout=stdout, stderr=stderr,
            requests=_requests(self._double.take(), Normalizer(given)),
            files=_files(self.root, skip=(self.logs, self.tmp), norm=Normalizer(given)), settled=settled,
        )

    def _reset(self, setup: Mapping[str, str]) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        for part in (self.home, self.state, self.logs, self.tmp):
            part.mkdir(parents=True)
        for relative, text in setup.items():
            planted = self.root / relative
            planted.parent.mkdir(parents=True, exist_ok=True)
            # `{council}` is the double's address, whose port is this run's: a state that names
            # Council (the self-update's `download_base`) cannot be written before the run.
            planted.write_text(text.replace(COUNCIL, self._double.url), encoding="utf-8")
        self._double.take()

    def _environment(self, mark: str, cwd: Path) -> dict[str, str]:
        env = {name: os.environ[name] for name in _PASSED_THROUGH if name in os.environ}
        env |= {name: str(self.root / "places" / name.removeprefix("AI_COUNCIL_").lower()) for name in self._places}
        return env | {
            "HOME": str(self.home), "TMPDIR": str(self.tmp),
            "AI_COUNCIL_STATE_ROOT": str(self.state), "AI_COUNCIL_HOOK_LOG_FILE": str(self.log_file),
            "AI_COUNCIL_URL": self._double.url, "AI_COUNCIL_MCP_URL": f"{self._double.url}/mcp",
            "AI_COUNCIL_TOKEN": TOKEN, "CLAUDE_PROJECT_DIR": str(cwd), "PYTHONDONTWRITEBYTECODE": "1",
            RUN_MARK: mark,
        }


def _cwd_of(payload: Mapping[str, Any], fallback: Path) -> Path:
    cwd = payload.get("cwd")
    return Path(cwd) if isinstance(cwd, str) and cwd and Path(cwd).is_dir() else fallback


def _launch(argv: tuple[str, ...], stdin: str, cwd: Path, env: dict[str, str], timeout_s: float) -> _Ran:
    """The hook leads a session of its own, as Claude Code starts it. Not finished at the timeout —
    or finished while a child of it still holds its stdout, which keeps the reader waiting just the
    same — it is killed with every process carrying the run's mark, and its exit code is None."""
    process = subprocess.Popen(  # noqa: S603 — the hook under comparison
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=cwd, env=env, start_new_session=True,
    )
    try:
        out, err = process.communicate(stdin.encode(), timeout=timeout_s)
        return _Ran(process.returncode, _text(out), _text(err))
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        _kill_marked(env[RUN_MARK])
        out, err = process.communicate()
        return _Ran(None, _text(out), _text(err))


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _marked(mark: str) -> list[int]:
    """The live processes carrying this run's mark in their environment."""
    needle = f"{RUN_MARK}={mark}".encode()
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        if needle in environ.split(b"\0"):
            found.append(int(entry.name))
    return found


def _settle(mark: str, budget_s: float) -> bool:
    """Wait for every detached child of the run to finish; kill whatever is left at the budget."""
    try:
        wait_until_blocking(lambda: not _marked(mark), "the run's detached children to finish", budget_s=budget_s)
    except AssertionError:
        _kill_marked(mark)
        return False
    return True


def _kill_marked(mark: str) -> None:
    for pid in _marked(mark):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def _stdout(text: str) -> Any:
    """JSON as JSON — bash wrote it through `json.dumps`, the program compactly, and Claude Code
    reads the value; any other text byte for byte, trailing newlines included."""
    stripped = text.strip()
    if stripped:
        try:
            return json.loads(stripped)
        except ValueError:
            pass
    return text


def _requests(taken: tuple[Request, ...], norm: Normalizer) -> tuple[Request, ...]:
    """The requests with their moving values as tokens, numbered in an order the values cannot change."""
    in_order = sorted(taken, key=lambda r: (r.method, r.path, shape(repr(r.query)), shape(r.body)))
    tokened = [replace(r, query=tuple((norm.text(k), norm.text(v)) for k, v in r.query),
                       headers=tuple((k, norm.text(v)) for k, v in r.headers), body=norm.text(r.body))
               for r in in_order]
    return tuple(sorted(tokened))


def _content(path: Path, norm: Normalizer) -> bytes:
    raw = path.read_bytes()
    try:
        return norm.text(raw.decode("utf-8")).encode("utf-8")
    except UnicodeDecodeError:
        return raw


def _files(root: Path, skip: tuple[Path, ...], norm: Normalizer) -> tuple[tuple[str, str], ...]:
    """(sandbox-relative path, what it is) for everything under ``root`` but ``skip``: a directory,
    a link and its target, or a file and the sha256 of its content with its moving values as tokens."""
    found = []
    for path in sorted(root.rglob("*")):
        if any(path == part or part in path.parents for part in skip):
            continue
        relative = str(path.relative_to(root))
        if path.is_symlink():
            found.append((relative, f"link:{os.readlink(path)}"))
        elif path.is_dir():
            found.append((relative + "/", "dir"))
        else:
            found.append((relative, hashlib.sha256(_content(path, norm)).hexdigest()))
    return tuple(found)
