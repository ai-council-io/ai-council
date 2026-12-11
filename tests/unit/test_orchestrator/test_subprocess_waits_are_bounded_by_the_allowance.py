"""Every wait on a subprocess inside an orchestrator activity ends inside the activity's allowance.

The deadline convention's case 5. For a gRPC call the transport deadline is set LONGER than the
server's budget, so the server's own error arrives. For a subprocess inside a Temporal activity it
is the other way round: the activity's ``start_to_close`` is the outer cap, and when it fires first
Temporal cancels the activity, the child is signalled mid-write, and the record says "cancelled"
instead of naming the command that ran out of time. 2026-09-20: a ``git fetch`` allowed 1 800 s ran
inside a 600 s activity; every heavy pass was cancelled mid-download and left a ``tmp_pack_*``;
171 of them filled the production disk.

The mechanism is ``ai_council_shared.work_allowance``: the worker interceptor opens an allowance
per activity, and every wait asks ``bounded_timeout`` for its timeout. This gate checks the two
halves a person can forget — a wait that does not ask, and a worker that does not open one.

## How the population is DERIVED (no list to keep up to date)

* Modules: every activity module the build's worker runs (the open package and the extension's,
  ``build_population``), plus every ``ai_council_shared`` module they import, transitively —
  the helpers an activity waits through are part of it. Relative imports and
  ``from pkg import module`` are followed too.
* Processes: a name bound by ``await`` of ``asyncio.create_subprocess_exec/_shell``, or of a
  SPAWNER — a function that returns such an await. Spawners are found the same way, so
  ``git_branches.runner.spawn_git`` is one without anybody naming it.
* Waits: ``<process>.communicate()`` / ``<process>.wait()``. Each must be the awaited argument of
  ``asyncio.wait_for`` whose timeout is ``bounded_timeout(...)`` — directly, or through a local
  name every assignment of which is one.

## What this gate cannot see

A process handed to ANOTHER function and waited on there (``reap``'s termination waits are this
shape, deliberately: stopping a child must finish even when the allowance is spent). A process
kept in an attribute or a container rather than a local name. A wait made through a library that
spawns internally. Each would pass here unexamined.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import orchestrator_service
import pytest
from ai_council_shared.git_branches.runner import spawn_git

from tests.unit.test_orchestrator.build_population import activity_modules

_SPAWN_CALLS = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
_WAITS = frozenset({"communicate", "wait"})
_BOUNDED = "bounded_timeout"
_INTERCEPTOR = "WorkAllowanceInterceptor"


def _called_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _awaited_call(node: ast.AST | None) -> ast.Call | None:
    if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
        return node.value
    return None


# --------------------------------------------------------------------------------------
# The population
# --------------------------------------------------------------------------------------


def _is_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:  # ``pkg.module.function``: the parent is not a package
        return False


def _shared_imports(module: ModuleType, source: str) -> Iterator[str]:
    """The ``ai_council_shared`` modules ``source`` imports.

    A relative import is resolved against the module's package, and ``from pkg import mod``
    yields ``pkg.mod`` too: the code a package's ``__init__`` re-exports nothing of is in
    its modules, and an activity reaches them by either spelling.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = importlib.util.resolve_name("." * node.level + (node.module or ""), module.__package__)
            targets = [base, *(f"{base}.{alias.name}" for alias in node.names)]
        else:
            continue
        yield from (t for t in targets if t.startswith("ai_council_shared.") and _is_module(t))


def _module_closure() -> dict[str, str]:
    """``{module name: source}`` — the activities and the shared modules they reach."""
    pending = [module.__name__ for module in activity_modules()]
    sources: dict[str, str] = {}
    while pending:
        name = pending.pop()
        if name in sources:
            continue
        module = importlib.import_module(name)
        sources[name] = inspect.getsource(module)
        pending.extend(t for t in _shared_imports(module, sources[name]) if t not in sources)
    return sources


def _functions(tree: ast.AST) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node


def _spawners(trees: dict[str, ast.Module]) -> set[str]:
    """Names of functions that return an awaited spawn, found to a fixed point."""
    spawn = set(_SPAWN_CALLS)
    while True:
        found = set(spawn)
        for tree in trees.values():
            for fn in _functions(tree):
                for node in ast.walk(fn):
                    call = _awaited_call(node.value) if isinstance(node, ast.Return) else None
                    if call is not None and _called_name(call) in spawn:
                        found.add(fn.name)
        if found == spawn:
            return spawn - _SPAWN_CALLS
        spawn = found


@dataclass(frozen=True)
class _Wait:
    module: str
    function: str
    line: int
    text: str
    verdict: str  # "" = bounded by the allowance; otherwise why not


def _judge_waits(module: str, tree: ast.Module, spawners: set[str]) -> list[_Wait]:
    spawn = spawners | _SPAWN_CALLS
    waits: list[_Wait] = []
    for fn in _functions(tree):
        parents = {
            child: parent for parent in ast.walk(fn) for child in ast.iter_child_nodes(parent)
        }
        procs: set[str] = set()
        bounded_names: dict[str, bool] = {}
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign):
                call = _awaited_call(node.value)
                for target in node.targets:
                    if not isinstance(target, ast.Name):
                        continue
                    if call is not None and _called_name(call) in spawn:
                        procs.add(target.id)
                    is_bounded = (
                        isinstance(node.value, ast.Call)
                        and _called_name(node.value) == _BOUNDED
                    )
                    bounded_names[target.id] = bounded_names.get(target.id, True) and is_bounded
        for node in ast.walk(fn):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _WAITS
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in procs
            ):
                continue
            parent = parents.get(node)
            verdict = ""
            if isinstance(parent, ast.Await):
                verdict = "awaited with no timeout at all"
            elif isinstance(parent, ast.Call) and _called_name(parent) == "wait_for":
                timeout = next((k.value for k in parent.keywords if k.arg == "timeout"), None)
                if timeout is None and len(parent.args) > 1:
                    timeout = parent.args[1]
                asks_the_allowance = (
                    isinstance(timeout, ast.Call) and _called_name(timeout) == _BOUNDED
                ) or (isinstance(timeout, ast.Name) and bounded_names.get(timeout.id, False))
                if not asks_the_allowance:
                    verdict = (
                        f"timeout={ast.unparse(timeout) if timeout else '?'} is its own number, "
                        "not what is left of the activity's allowance"
                    )
            else:
                verdict = "waited on in a shape this gate cannot read"
            waits.append(_Wait(module, fn.name, node.lineno, ast.unparse(node), verdict))
    return waits


def _population() -> tuple[list[_Wait], set[str], dict[str, str]]:
    sources = _module_closure()
    trees = {name: ast.parse(source) for name, source in sources.items()}
    spawners = _spawners(trees)
    waits = [w for name, tree in trees.items() for w in _judge_waits(name, tree, spawners)]
    return waits, spawners, sources


# --------------------------------------------------------------------------------------
# The instrument, checked before it is trusted
# --------------------------------------------------------------------------------------


_PLANTED = '''
import asyncio
from ai_council_shared.work_allowance import bounded_timeout

async def _spawn(*args):
    return await asyncio.create_subprocess_exec("git", *args)

async def unbounded():
    proc = await _spawn("fetch")
    await proc.wait()

async def own_number():
    proc = await asyncio.create_subprocess_exec("git")
    await asyncio.wait_for(proc.communicate(), timeout=1800)

async def bounded_directly():
    proc = await _spawn("fetch")
    await asyncio.wait_for(proc.communicate(), timeout=bounded_timeout(1800))

async def bounded_through_a_name():
    budget = bounded_timeout(30)
    proc = await asyncio.create_subprocess_exec("git")
    await asyncio.wait_for(proc.wait(), timeout=budget)
'''


def test_the_instrument_catches_what_it_is_for() -> None:
    """A positive control in the same configuration the real run uses: two planted violations
    must be named, two compliant waits must pass. A gate that finds nothing on this input is
    blind, and its silence over the real modules would mean nothing."""
    tree = ast.parse(_PLANTED)
    spawners = _spawners({"planted": tree})
    verdicts = {w.function: w.verdict for w in _judge_waits("planted", tree, spawners)}

    assert spawners == {"_spawn"}
    assert verdicts["unbounded"] == "awaited with no timeout at all"
    assert "its own number" in verdicts["own_number"]
    assert verdicts["bounded_directly"] == ""
    assert verdicts["bounded_through_a_name"] == ""


def test_the_population_is_derived_and_not_vacuous(capsys: pytest.CaptureFixture[str]) -> None:
    """Printed, and with rows whose presence is known in advance: the closure must reach the
    shared git helpers the activities wait through, and must find their spawner by derivation."""
    waits, spawners, sources = _population()
    with capsys.disabled():
        print(
            f"\nsubprocess-wait gate: {len(sources)} modules, spawners {sorted(spawners)}, "
            f"{len(waits)} waits",
        )
        for w in waits:
            print(f"  {w.module}:{w.line} {w.function} — {w.verdict or 'bounded'}")
    # Named by the object, not by a module path: the runner moves, the control follows it.
    assert spawn_git.__module__ in sources
    assert spawn_git.__name__ in spawners
    assert len(waits) >= 8, f"only {len(waits)} subprocess waits found — is the walk broken?"  # noqa: PLR2004


def test_every_subprocess_wait_asks_what_is_left_of_the_allowance() -> None:
    waits, _, _ = _population()
    offenders = [w for w in waits if w.verdict]
    assert not offenders, "\n".join(
        f"{w.module}:{w.line} in {w.function}: `{w.text}` — {w.verdict}. Wrap it: "
        "asyncio.wait_for(proc.communicate(), timeout=bounded_timeout(<its own limit>)) — "
        "the shorter of the two then wins, and it is ours."
        for w in offenders
    )


def test_every_orchestrator_worker_opens_the_allowance() -> None:
    """Without the interceptor nothing opens an allowance, every ``bounded_timeout`` passes its
    number through, and the gate above is satisfied by code that caps nothing."""
    root = Path(orchestrator_service.__file__).parent
    workers: list[str] = []
    missing: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _called_name(node) == "Worker"):
                continue
            where = f"{path.relative_to(root)}:{node.lineno}"
            workers.append(where)
            interceptors = next((k.value for k in node.keywords if k.arg == "interceptors"), None)
            named = {
                _called_name(n) for n in ast.walk(interceptors) if isinstance(n, ast.Call)
            } if interceptors is not None else set()
            if _INTERCEPTOR not in named:
                missing.append(where)
    assert workers, "no Worker(...) found in orchestrator_service — is the walk broken?"
    assert not missing, (
        f"Worker(...) without {_INTERCEPTOR}() at {missing}: its activities run with no allowance, "
        "so no subprocess wait inside them is capped by it."
    )
