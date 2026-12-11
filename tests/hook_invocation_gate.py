"""A test runs a hook the way Claude Code runs it: with a session, and nothing shared with live ones.

What this does NOT see — read before trusting a green run:

- a hook started by a shell script the test runs (a harness ``.sh``, an e2e leg): only the outer
  process passes through here;
- a payload written straight into ``proc.stdin`` instead of passed to ``communicate()``: that launch
  is judged by its environment alone;
- the hook program started through another command (``env council-hooks …``, ``sh -c "council-hooks
  …"``): only a launch whose first argument IS the program is recognised as one;
- a hook launched by a class-, module- or session-scoped fixture: it runs before the per-test watch
  starts. It inherits the session's private places from ``hook_state_root_session`` unless it builds
  the child's environment from scratch;
- a place a hook keeps things WITHOUT an ``AI_COUNCIL_*`` override: this module cannot move what has
  no knob. ``tests/unit/test_hooks/test_every_hook_keeps_its_state_under_one_root.py`` fails the
  build on such a path instead.

Why it exists (ADR-123). Claude Code sends ``session_id`` with every hook call: it is part of the
hook contract, and measured over the hook log on 2026-09-22 — 2 961 payloads from 11 Claude Code
sessions in 14.7 hours, six hook events, every one with a ``session_id``. Tests did not: 25 launches
carried none and met in the shared ``nosession`` bucket, where one test's delivery held a rule back
from the next for 20 minutes. 229 more ran under the REAL state root beside live sessions — a test
planting the channel probe's sentinel there armed the probe for every hook on the machine — and all
of them logged into the hook log live sessions are diagnosed from: 1 068 test lines against 145 real
ones in the 22 minutes of two runs.

The hooks are subcommands of one program (``council-hooks/``, HK-2). A launch of an executable named
``council-hooks`` is recognised by that name; a ``--agent <id>`` before the subcommand is the
registration's, as the installer writes it. Its hook subcommands are what THAT binary answers to
``describe``, its places what it answers to ``places``. The rule, for every launch while a test runs:

1. every place the program keeps things behind an ``AI_COUNCIL_*`` override — the state root, the hook
   log, the MCP session markers, the hooks' install root — is private in what the CHILD resolves,
   asked of the program itself in the child's environment (``places``, ``resolved``): a default can
   follow HOME (the install root) or another place (the log lies in the install root, HK-D17), and
   only the program knows which. The fixtures point every override but the install root at a
   private place; the install root is moved by HOME alone, since the installer and the agents'
   settings name it too. The overrides are ASKED of this tree's program (``isolation_population``),
   so a new one is isolated without anyone remembering this file;
2. a JSON-object payload handed to a run of a HOOK subcommand carries a non-empty ``session_id``,
   unless the test is marked ``hook_payload_without_session`` — a deliberate test of the nameless
   branch.

A launch of any other subcommand (``places``, ``place``, ``describe``, …) runs no hook: it is held to
rule 1 alone, since ``place`` creates the directory it names. A test that asks for a shared place's
DEFAULT on purpose, and writes nothing there, says so with ``hook_reads_a_shared_default``; that exempts
those questions only, never a hook it runs. Input that is not JSON is not a payload: tests feed
malformed input on purpose.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[1]
#: The hook package: what the installer puts beside the program, its `config.json` and helpers.
HOOK_DIR = _REPO / "scripts" / "hooks" / "ai-council-conventions"
STATE_ROOT_ENV = "AI_COUNCIL_STATE_ROOT"
#: The one place the fixtures leave to HOME: the installer and the agents' settings name it as well.
HOOKS_ROOT_ENV = "AI_COUNCIL_HOOKS_ROOT"
NAMELESS_MARK = "hook_payload_without_session"
SHARED_DEFAULT_MARK = "hook_reads_a_shared_default"

#: `${AI_COUNCIL_X:-default}` in a bash hook's source. The default may hold a `$(…)` but no braces.
_OVERRIDE = re.compile(r"\$\{(AI_COUNCIL_[A-Z0-9_]+):-([^{}]*)\}")
#: A default that names a place on the machine rather than a value (`5`, `$(hook_config_value …)`).
_MACHINE_WIDE_DEFAULT = re.compile(r"^(?:/tmp/|\$HOME/|\$\{HOME\}/|~/)")
#: An override whose shared default is harmless while another variable switches the thing off.
_SWITCHED_OFF_BY = {"AI_COUNCIL_HOOK_LOG_FILE": ("AI_COUNCIL_HOOK_LOG", "0")}
#: Stands in for $HOME while a default is evaluated, to tell a default that follows HOME from one that
#: does not — a test that points HOME at a directory of its own has already moved the first kind.
HOME_MARK = "/__hook_gate_home__"
#: The hook program's executable, by name, on every platform it is built for.
PROGRAM_NAMES = frozenset({"council-hooks", "council-hooks.exe"})
#: Non-empty while the gate itself asks a program where it keeps things: those launches are the
#: gate's own and are not judged — judging them would ask the program again, without end.
_SELF_QUERIES: list[str] = []


def _tree_program() -> str:
    from tests.council_hooks_program import program  # the program is built here only when asked

    return str(program())


@functools.cache
def _population() -> dict[str, tuple[frozenset[str], frozenset[str]]]:
    """Every place this tree's hook program keeps things -> (its default on this machine, the same
    default with HOME left as `HOME_MARK`), asked of the program under both HOMEs."""
    binary = _tree_program()

    def defaults(home: str) -> dict[str, str]:
        _SELF_QUERIES.append(binary)
        try:
            answer = subprocess.run(  # noqa: S603 — the tree's own program, asked about itself
                [binary, "places"], capture_output=True, text=True, check=True,
                env={"PATH": os.environ.get("PATH", ""), "HOME": home},
            )
        finally:
            _SELF_QUERIES.pop()
        return json.loads(answer.stdout)["defaults"]

    real, marked = defaults(os.environ.get("HOME", "")), defaults(HOME_MARK)
    return {
        name: (frozenset({os.path.normpath(real[name])}), frozenset({os.path.normpath(marked[name])}))
        for name in real
    }


def _evaluate(defaults: list[str], home: str) -> list[str]:
    script = "printf '%s\\n' " + " ".join(f'"{default}"' for default in defaults)
    return subprocess.run(  # noqa: S603 — bash evaluating the hooks' own default expressions
        ["bash", "-c", script], capture_output=True, text=True, check=True,  # noqa: S607
        env={**os.environ, "HOME": home},
    ).stdout.splitlines()


@functools.cache
def _bash_place_defaults(hooks_root: Path) -> dict[str, tuple[frozenset[str], frozenset[str]]]:
    """`_population` for a tree of bash hooks under ``hooks_root`` — a commit's, which `tests/hook_parity`
    replays as the reference: the overrides read from its scripts and evaluated by bash itself."""
    found: dict[str, set[str]] = {}
    for script in sorted(hooks_root.rglob("*.sh")):
        for line in script.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            for name, default in _OVERRIDE.findall(line):
                if _MACHINE_WIDE_DEFAULT.match(default):
                    found.setdefault(name, set()).add(default)
    result = {}
    for name, defaults in found.items():
        ordered = sorted(defaults)
        real = _evaluate(ordered, os.environ.get("HOME", ""))
        marked = _evaluate(ordered, HOME_MARK)
        result[name] = (
            frozenset(os.path.normpath(value) for value in real),
            frozenset(os.path.normpath(value) for value in marked),
        )
    return result


def isolation_population() -> dict[str, frozenset[str]]:
    """Every ``AI_COUNCIL_*`` override behind which the hook program keeps a place -> its shared place."""
    return {name: real for name, (real, _marked) in _population().items()}


def fixture_isolated() -> tuple[str, ...]:
    """The overrides the fixtures point at private places: every one but the hooks' install root.

    The install root is moved by HOME, and the tests that exercise it already point HOME at a
    directory of their own; setting the override as well would make the hook disagree with every tool
    that honours HOME alone (the installer does). A place that merely lies under it — the log
    (HK-D17) — is the program's alone, so a private value of its own disagrees with nobody.
    """
    return tuple(name for name in _population() if name != HOOKS_ROOT_ENV)


def privately_placed(hooks_root: Path) -> tuple[str, ...]:
    """What an environment built from scratch for the hooks under ``hooks_root`` points at private places
    (`tests/hook_parity` builds one per run): the places the bash hooks of that tree declare — a
    commit's, replayed as the reference — and every place this tree's program keeps, since the program
    is what runs beside them."""
    bash = _privately_placed(_bash_place_defaults(hooks_root))
    return (*bash, *(name for name in fixture_isolated() if name not in bash))


def _privately_placed(places: dict[str, tuple[frozenset[str], frozenset[str]]]) -> tuple[str, ...]:
    return tuple(name for name, (_real, marked) in places.items() if not any(HOME_MARK in v for v in marked))


@functools.cache
def _ask_program(binary: str, subcommand: str) -> Any:
    _SELF_QUERIES.append(binary)
    try:
        answer = subprocess.run(  # noqa: S603 — the program a test launched, asked about itself
            [binary, subcommand], capture_output=True, text=True, check=True,
        )
    finally:
        _SELF_QUERIES.pop()
    return json.loads(answer.stdout)


def _program_places(binary: str) -> frozenset[str]:
    """The places the launched binary declares — each one this tree's program declares too."""
    names = frozenset(_ask_program(binary, "places")["defaults"])
    unknown = sorted(names - _population().keys())
    if unknown:
        raise AssertionError(
            f"{binary} keeps things in {unknown}, which this tree's council-hooks does not declare: the "
            f"fixtures here isolate only the places the tree's own program names. Run a program built "
            f"from this tree (tests/council_hooks_program.py)."
        )
    return names


def _subcommand(rest: list[Any]) -> str:
    """The subcommand of a launch, past the registration's `--agent <id>`."""
    if len(rest) >= 2 and rest[0] == "--agent":
        rest = rest[2:]
    return rest[0] if rest and isinstance(rest[0], str) else ""


def _launched(argv: Any) -> tuple[str, bool]:
    """(the program a launch runs, or "" when it runs none; whether it only ASKS rather than runs a hook)."""
    parts = list(argv) if isinstance(argv, (list, tuple)) else [argv]
    first = parts[0] if parts else ""
    if not isinstance(first, (str, os.PathLike)) or os.path.basename(os.fspath(first)) not in PROGRAM_NAMES:
        return "", False
    binary = os.fspath(first)
    hooks = {hook["name"] for hook in _ask_program(binary, "describe")["hooks"]}
    return binary, _subcommand(parts[1:]) not in hooks


def shared_places(binary: str, env: Any) -> list[tuple[str, str, bool]]:
    """The places a launch of ``binary`` would share with live sessions: (override, place, named).

    Judged by what the CHILD resolves: its own value of the override, or the default with the child's
    HOME in it. ``named`` says whether the environment named the override at all.
    """
    environ = env if env is not None else os.environ
    resolved = _resolved_in(environ)
    breaches = []
    for name in sorted(_program_places(binary)):
        real, _marked = _population()[name]
        switch = _SWITCHED_OFF_BY.get(name)
        if switch and environ.get(switch[0]) == switch[1]:
            continue
        effective = os.path.normpath(resolved[name])
        if effective in real:
            breaches.append((name, effective, bool(environ.get(name, ""))))
    return breaches


def _resolved_in(environ: Any) -> dict[str, str]:
    """Every place as the tree's program resolves it in ``environ`` — the child's own answer, so a
    default that follows another place (the log under the hooks root) is judged as the child will."""
    binary = _tree_program()
    _SELF_QUERIES.append(binary)
    try:
        answer = subprocess.run(  # noqa: S603 — the tree's own program, asked about itself
            [binary, "places"], capture_output=True, text=True, check=True,
            env={str(key): str(value) for key, value in environ.items()},
        )
    finally:
        _SELF_QUERIES.pop()
    return json.loads(answer.stdout)["resolved"]


def real_state_root() -> str:
    """The root live sessions write under — what the program resolves with no override."""
    return min(isolation_population()[STATE_ROOT_ENV])


def current_state_root() -> Path:
    """The private root the running test's hooks write under, read when CALLED.

    A module-level constant would be evaluated at import, before the ``hook_state_root`` fixture
    has set anything — and would name the real root. Tests that look into hook state, clean it up,
    or plant a sentinel in it ask here instead.
    """
    return Path(os.environ[STATE_ROOT_ENV])


def hook_isolation_env() -> dict[str, str]:
    """What a child environment built FROM SCRATCH must carry: this test's private places.

    Read when CALLED, like ``current_state_root``. One helper rather than a key per place, so a place
    added to the program later reaches every such environment through here. A place that follows HOME
    is not in it: point HOME at a directory of the test's own.
    """
    return {name: os.environ[name] for name in fixture_isolated()}


def hook_place(what: str, *args: str, env: dict[str, str] | None = None) -> Path:
    """Where the hook program keeps ``what`` (`council-hooks place <what> [args…]`: `session S`, `agent S A`,
    `project-resolution DIR NAME`, `project-changed ID`, …) — under this test's state root, or under the
    one ``env`` names for a test that hands its hooks a root of its own.

    One definition of every path, the program's, instead of a copy in each test that drifts from it
    the day the layout moves. It did on 2026-09-22: per-project state went from /tmp into the state
    root, and eight tests had the old paths written into them. Like the hooks, naming a session's,
    agent's or window's directory creates it.
    """
    environ = {**os.environ, **(env or {})}
    # A place lives under the state root alone (the side log under the log's directory), so that is
    # what this question is held to — not the hooks root a test that keeps the real HOME would share.
    root = os.path.normpath(environ.get(STATE_ROOT_ENV, "") or real_state_root())
    if root == os.path.normpath(real_state_root()):
        raise AssertionError(f"hook_place({what!r}) would name a place under the SHARED state root {root}")
    binary = _tree_program()
    _SELF_QUERIES.append(binary)
    try:
        out = subprocess.run(  # noqa: S603 — the program built from this tree
            [binary, "place", what, *args], capture_output=True, text=True, check=False, env=environ,
        )
    finally:
        _SELF_QUERIES.pop()
    if out.returncode or not out.stdout.strip():
        raise AssertionError(f"the hook program named no place for `{what} {' '.join(args)}`: {out.stderr.strip()}")
    return Path(out.stdout.strip())


#: The bash library's helper names that `hook_path` callers still pass -> the program's place.
_HELPER_PLACES = {
    "hook_session_dir": "session",
    "hook_agent_dir": "agent",
    "hook_project_resolution_file": "project-resolution",
    "hook_project_changed_file": "project-changed",
}
#: Helpers `council-hooks place` has no word for: a name under a place it does have, as the program
#: spells it (`placement.rs` `cache-…`, `reanalyze.rs` `reanalyze-seen`, `state::RENDER_OUTBOX`).
_HELPER_BENEATH = {
    "hook_project_cache_file": ("project-state", lambda *args: f"cache-{args[0] if args else ''}"),
    "hook_reanalyze_seen_dir": ("project-state", lambda *_: "reanalyze-seen"),
    "_hook_orphaned_render_outbox": ("state-root", lambda *_: "orphaned-render-outbox"),
}


def hook_path(
    helper: str, *args: str, hooks: Path = HOOK_DIR, env: dict[str, str] | None = None,  # noqa: ARG001
) -> Path:
    """`hook_place` under the name of the bash library's helper a caller was written against.

    For callers not yet moved to `hook_place`: the bash library is gone, and the program answers for the
    places it had. ``hooks`` named the library a caller sourced and no longer changes the answer. A
    helper with no counterpart fails by name.
    """
    if helper in _HELPER_PLACES:
        return hook_place(_HELPER_PLACES[helper], *args, env=env)
    if helper in _HELPER_BENEATH:
        place, name = _HELPER_BENEATH[helper]
        return hook_place(place, env=env) / name(*args)
    raise AssertionError(
        f"`{helper}` was a helper of the bash hook library, which is gone, and the hook program has no "
        f"place for it; ask the program (`hook_place`) for one it keeps: {sorted(_HELPER_PLACES.values())}"
    )


def _isolation_violations(binary: str, env: Any) -> list[str]:
    breaches = []
    for name, place, named in shared_places(binary, env):
        how = f"names it {place}" if named else f"names no {name}, so it resolves to {place}"
        breaches.append(
            f"{os.path.basename(binary)} ran with the SHARED {name} — its environment {how}. Live sessions "
            f"keep their state there. Merge `hook_isolation_env()` into the env you build (and point HOME "
            f"at a directory of your own where the place follows HOME), or pass env=None to inherit this "
            f"test's private places."
        )
    return breaches


def _payload_violation(hook: str, data: Any) -> str:
    text = data.decode(errors="replace") if isinstance(data, bytes) else data
    if not isinstance(text, str):
        return ""
    try:
        payload = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(payload, dict) or payload.get("session_id"):
        return ""
    return (
        f"{hook} got a payload with no session_id. Claude Code sends one with every hook call, so "
        f"this runs a path no session takes — and every nameless call shares one `nosession` "
        f"memory. Give the payload a session of its own (f\"s-{{uuid.uuid4()}}\"), or mark the test "
        f"{NAMELESS_MARK} when the nameless branch is the subject."
    )


@contextlib.contextmanager
def watching(*, allow_nameless: bool, allow_shared_default: bool = False) -> Iterator[list[str]]:
    """Record every rule a launch of the hook program breaks while the block runs."""
    violations: list[str] = []
    original_init = subprocess.Popen.__init__
    original_communicate = subprocess.Popen.communicate

    def init(self: subprocess.Popen[Any], args: Any, *rest: Any, **kwargs: Any) -> None:
        if _SELF_QUERIES:
            self._hook_gate_name = ""  # type: ignore[attr-defined]
            original_init(self, args, *rest, **kwargs)
            return
        binary, asks = _launched(args)
        if binary and not (asks and allow_shared_default):
            violations.extend(_isolation_violations(binary, kwargs.get("env")))
        original_init(self, args, *rest, **kwargs)
        # A payload is what a hook reads from stdin as an EVENT; a question to the program is not
        # handed one, so only a run of a hook subcommand is held to the session rule.
        self._hook_gate_name = "" if asks else os.path.basename(binary)  # type: ignore[attr-defined]

    def communicate(self: subprocess.Popen[Any], input: Any = None, *rest: Any, **kwargs: Any) -> Any:  # noqa: A002 — Popen's own name
        hook = getattr(self, "_hook_gate_name", "")
        if hook and input is not None and not allow_nameless:
            breach = _payload_violation(hook, input)
            if breach:
                violations.append(breach)
        return original_communicate(self, input, *rest, **kwargs)

    subprocess.Popen.__init__ = init  # type: ignore[method-assign]
    subprocess.Popen.communicate = communicate  # type: ignore[method-assign]
    try:
        yield violations
    finally:
        subprocess.Popen.__init__ = original_init  # type: ignore[method-assign]
        subprocess.Popen.communicate = original_communicate  # type: ignore[method-assign]


def _slug(nodeid: str) -> str:
    digest = hashlib.sha256(nodeid.encode()).hexdigest()[:12]
    tail = re.sub(r"[^A-Za-z0-9_.-]+", "_", nodeid)[-60:]
    return f"{digest}-{tail}"


def _private_places(base: Path) -> dict[str, str]:
    """One private path per fixture-isolated override, under ``base``; nothing is created up front.

    The hooks make what they use: every directory is created where it is first written, and the
    logger creates the directory of its own file.
    """
    return {name: str(base / name.removeprefix("AI_COUNCIL_").lower()) for name in fixture_isolated()}


@pytest.fixture(scope="session", autouse=True)
def hook_state_root_session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Private places for the whole run, so higher-scoped fixtures never reach the shared ones."""
    places = _private_places(tmp_path_factory.getbasetemp() / "hook-state" / "_session")
    patch = pytest.MonkeyPatch()
    for name, path in places.items():
        patch.setenv(name, path)
    try:
        yield Path(places[STATE_ROOT_ENV])
    finally:
        patch.undo()


@pytest.fixture(autouse=True)
def hook_state_root(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    hook_state_root_session: Path,
) -> Path:
    """This test's own private places; returns its state root."""
    places = _private_places(hook_state_root_session.parent.parent / _slug(request.node.nodeid))
    for name, path in places.items():
        monkeypatch.setenv(name, path)
    return Path(places[STATE_ROOT_ENV])


@pytest.fixture(autouse=True)
def hook_invocation_gate(request: pytest.FixtureRequest) -> Iterator[None]:
    """Fail a test that ran a hook against a shared place or without a session."""
    allow_nameless = request.node.get_closest_marker(NAMELESS_MARK) is not None
    allow_shared_default = request.node.get_closest_marker(SHARED_DEFAULT_MARK) is not None
    with watching(allow_nameless=allow_nameless, allow_shared_default=allow_shared_default) as violations:
        yield
    if violations:
        pytest.fail(
            "this test ran a hook the way no Claude Code session does (ADR-123):\n  "
            + "\n  ".join(dict.fromkeys(violations))
        )
