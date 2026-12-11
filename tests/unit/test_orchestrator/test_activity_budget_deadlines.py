"""Every stub an activity opens must outlive the budget Temporal gives that activity.

Every layer in an RPC path is a cap — Temporal's `start_to_close`, the server's own
allowance, the gRPC transport deadline — and the SHORTEST one wins, silently, with an
error that names the transport rather than the cause. Incident b2d6b03a is that failure: a
120 s transport default killed calls the server was allowed 3600 s for. On 2026-09-17 prod
showed it again: the branch sweep ran under a 30-minute `start_to_close` and wrote its graph
through a stub left on the 120 s default, so the one RPC that carries 2 590 branches died
as "Deadline exceeded" inside a budget it had plenty of.

## The population is READ OFF THE WORKFLOWS

The previous version of this gate took its subjects from activity modules that declared a
`*_BUDGET_S` constant. The branch sweep declared a `timedelta` named `SWEEP_TIMEOUT`, so the
gate never looked at it — a suffix is a naming convention, and a gate that selects by name
cannot see the subject named differently.

A budget does not live in a name. It is the `start_to_close_timeout` a workflow passes to
`workflow.execute_activity`, so that is where the population comes from: an AST walk over
every dispatch in every workflow module the build's worker runs (the open
`orchestrator_service.workflows` and the extension's, `build_population`), the timeout EVALUATED in the workflow
module's own namespace (int or `timedelta`, literal or named). When several workflows run
one activity, the largest budget is the one its stubs must outlive.

Each subject is then EXECUTED — under `ActivityEnvironment`, with subprocesses, network and
filesystem roots fenced off — and every `create_stub` call it makes is recorded
separately. The old gate merged all calls into one dict, so one stub with a timeout hid
every stub without one.

What cannot be executed here is COUNTED and PRINTED rather than dropped: dispatches to other
task queues (their activities live in other services), string-named dispatches this
package does not register, and timeouts that are not module-level values.

## Two assertions per subject whose stubs need more than the generic default

* every deadline a call through its stubs runs under — the stub's, or a per-call
  `timeout=` — is at least `deadline_for_budget(budget)`. `None`, a stream's "no deadline",
  satisfies it. So does a deadline somebody WROTE DOWN that is longer than the generic
  default: that is a budget of the call's own (one item of a loop, a request carrying
  `timeout_seconds`), and stretching every item of a loop to the whole activity's budget
  would let one hung item eat the time of all the others. The silent generic default never
  satisfies it — that is the defect this gate exists for;
* the workflow's timeout is DERIVED from a constant the activity's module also holds, not
  restated as a literal — two literals are two caps, and they drift. Checked for every
  dispatch whose own budget needs more than the default; a 30-second dispatch of the same
  activity cannot outlast any stub.

## What this gate cannot see

A stub behind a branch the placeholder arguments do not reach (a repository that must
exist, a reply that must parse). Those are printed as "reached N stubs"; the branch sweep's
forge and state stubs, for one, are pinned by `test_sync_branches.py` against a real
repository instead.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import importlib
import inspect
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared import grpc_client
from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S, deadline_for_budget
from orchestrator_service.config import settings
from temporalio.testing import ActivityEnvironment

from tests.unit.test_orchestrator.build_population import (
    OPEN_PACKAGE,
    activity_modules,
    workflow_modules,
)

#: The dispatch helpers a workflow may call. The out-of-band one always targets another
#: queue, so its subjects are counted, not executed.
_DISPATCHERS = frozenset({"execute_activity", "start_activity", "execute_out_of_band_activity"})
_OUT_OF_BAND = "execute_out_of_band_activity"

#: How long one subject may run in the sandbox. Every I/O it attempts is refused at once, so
#: anything longer is a poll loop waiting for an answer that cannot come here.
_SUBJECT_WALL_CLOCK_S = 10.0

#: Activities whose stubs are deliberately NOT bound to the workflow's `start_to_close`,
#: with the reason. An entry here is a decision with a place it is written down, never a way
#: to make the gate pass — the reason names that place.
_EXEMPT: Mapping[str, str] = {
    # Convention case 3: driven by two workflows and sending its budget to the server as
    # `timeout_seconds`, so the SERVER is the bound that fires; its Temporal cap is
    # deliberately longer than the budget. Written into the deadline convention itself.
    "version_project_edges": "case 3 — the budget travels to the server as timeout_seconds",
    # The deadline is per INVOCATION, not per activity: none at all for an armed turn,
    # derived from the caller's budget otherwise, and passed per call. Covered at the wire
    # (`Channel.request`) by test_dispatch_agent_activity.py, which is the only level where
    # a per-call deadline is evidence (create_stub's own docstring explains why).
    "dispatch_to_agent": "per-call deadline, gated at the wire by test_dispatch_agent_activity.py",
    # A heartbeat-bounded WAIT: the 6.5-hour budget is how long it waits for a queued
    # analysis, its RPCs are 10-second polls of the job row, and a hung poll is caught by the
    # 2-minute heartbeat timeout. A transport deadline stretched to the wait would make a hung
    # poll sit out the heartbeat instead of failing and being asked again. Said at the
    # activity (`analysis_queue.enqueue_and_await_analysis`).
    "enqueue_and_await_analysis": "polls under a heartbeat — the budget bounds the wait, not a call",
}


# --------------------------------------------------------------------------------------
# The population
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Site:
    """One `execute_activity` in one workflow module."""

    workflow: str
    line: int
    target: str
    budget_s: float | None
    budget_source: str
    #: `(module, name)` pairs the timeout expression reaches through module-level bindings
    #: and imports. Empty = every number in it was written in the workflow itself.
    imported_from: frozenset[tuple[str, str]]
    other_queue: bool
    unresolved: str = ""
    #: The workflow module's full name; ``workflow`` is how a failure names it.
    qualified: str = ""


@dataclass
class _Subject:
    """One orchestrator activity and every dispatch that runs it."""

    name: str
    fn: Callable[..., Any]
    sites: list[_Site] = field(default_factory=list)

    @property
    def budget_s(self) -> float:
        return max(site.budget_s or 0.0 for site in self.sites)


def _workflow_modules() -> Iterator[tuple[str, Any, ast.Module]]:
    """Every workflow module the build's worker runs — the open package and the extension's."""
    for module in workflow_modules():
        source = inspect.getsource(module)
        yield module.__name__, module, ast.parse(source)


def _module_bindings(tree: ast.Module) -> tuple[dict[str, ast.expr], dict[str, tuple[str, str]]]:
    """Module-level ``NAME = expr`` assignments, and names bound by ``from M import N``.

    Imports inside ``with workflow.unsafe.imports_passed_through():`` count: that is where a
    workflow module imports everything it shares with an activity module.
    """
    assigned: dict[str, ast.expr] = {}
    imported: dict[str, tuple[str, str]] = {}

    def _visit(body: Sequence[ast.stmt]) -> None:
        for stmt in body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        assigned[target.id] = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                if isinstance(stmt.target, ast.Name):
                    assigned[stmt.target.id] = stmt.value
            elif isinstance(stmt, ast.ImportFrom) and stmt.module:
                for alias in stmt.names:
                    imported[alias.asname or alias.name] = (stmt.module, alias.name)
            elif isinstance(stmt, ast.With):
                _visit(stmt.body)

    _visit(tree.body)
    return assigned, imported


def _imports_reached(
    expr: ast.expr,
    assigned: Mapping[str, ast.expr],
    imported: Mapping[str, tuple[str, str]],
) -> frozenset[tuple[str, str]]:
    """Every imported constant the expression reaches, following module-level bindings."""
    reached: set[tuple[str, str]] = set()
    seen: set[str] = set()
    pending = [expr]
    while pending:
        node = pending.pop()
        for name in (n.id for n in ast.walk(node) if isinstance(n, ast.Name)):
            if name in seen:
                continue
            seen.add(name)
            if name in imported:
                reached.add(imported[name])
            elif name in assigned:
                pending.append(assigned[name])
    return frozenset(reached)


def _is_budget_value(pair: tuple[str, str]) -> bool:
    """Whether an imported ``(module, name)`` is a NUMBER a budget can be built from.

    Not a type or a function: every module imports ``timedelta``, and counting that as a
    shared constant would call any literal ``timedelta(minutes=10)`` derived.
    """
    module_name, name = pair
    try:
        value = getattr(importlib.import_module(module_name), name)
    except (ImportError, AttributeError):
        return False
    return isinstance(value, timedelta) or (
        isinstance(value, int | float) and not isinstance(value, bool)
    )


def _names_reached(expr: ast.expr, assigned: Mapping[str, ast.expr]) -> set[str]:
    """Every module-level name an expression reaches, following the module's own bindings."""
    reached: set[str] = set()
    pending = [expr]
    while pending:
        for name in (n.id for n in ast.walk(pending.pop()) if isinstance(n, ast.Name)):
            if name not in reached:
                reached.add(name)
                if name in assigned:
                    pending.append(assigned[name])
    return reached


def _budget_seconds(value: object) -> float | None:
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    return None


def _sites() -> list[_Site]:
    sites: list[_Site] = []
    for name, module, tree in _workflow_modules():
        assigned, imported = _module_bindings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called not in _DISPATCHERS:
                continue
            keywords = {k.arg: k.value for k in node.keywords if k.arg}
            timeout = keywords.get("start_to_close_timeout")
            first = node.args[0]
            target = (
                str(first.value) if isinstance(first, ast.Constant)
                else ast.unparse(first)
            )
            budget: float | None = None
            unresolved = ""
            if timeout is None:
                unresolved = "no start_to_close_timeout"
            else:
                try:
                    value = eval(  # noqa: S307 — the workflow's own module-level expression
                        compile(ast.Expression(timeout), f"<{name}>", "eval"), vars(module),
                    )
                except Exception as exc:  # noqa: BLE001 — a local, not a module value
                    unresolved = f"{ast.unparse(timeout)} is not a module-level value ({exc})"
                else:
                    budget = _budget_seconds(value)
            sites.append(_Site(
                workflow=name.removeprefix(f"{OPEN_PACKAGE}.workflows."),
                qualified=name,
                line=node.lineno,
                target=target,
                budget_s=budget,
                budget_source=ast.unparse(timeout) if timeout is not None else "",
                imported_from=(
                    _imports_reached(timeout, assigned, imported)
                    if timeout is not None else frozenset()
                ),
                other_queue=called == _OUT_OF_BAND or "task_queue" in keywords,
                unresolved=unresolved,
            ))
    return sites


def _registry() -> dict[str, tuple[str, Callable[..., Any]]]:
    """Registered activity name -> (module name, function), for every activity module of the build."""
    found: dict[str, tuple[str, Callable[..., Any]]] = {}
    for module in activity_modules():
        for value in vars(module).values():
            definition = getattr(value, "__temporal_activity_definition", None)
            if definition is not None and inspect.iscoroutinefunction(value):
                found.setdefault(definition.name, (module.__name__, value))
    return found


def _resolve_target(site: _Site, registry: Mapping[str, tuple[str, Callable[..., Any]]]) -> str:
    """The registered name a site dispatches, whether written as a name or as a string."""
    module = importlib.import_module(site.qualified)
    value = getattr(module, site.target, site.target)
    definition = getattr(value, "__temporal_activity_definition", None)
    if definition is not None:
        return str(definition.name)
    if isinstance(value, str) and value in registry:
        return value
    return ""


@dataclass
class _Population:
    subjects: dict[str, _Subject]
    counted: list[tuple[_Site, str]]


_POPULATION: _Population | None = None


def _population() -> _Population:
    global _POPULATION  # noqa: PLW0603 — derived once per session; it reads every workflow
    if _POPULATION is not None:
        return _POPULATION
    registry = _registry()
    subjects: dict[str, _Subject] = {}
    counted: list[tuple[_Site, str]] = []
    for site in _sites():
        if site.other_queue:
            counted.append((site, "dispatched to another task queue"))
            continue
        if site.unresolved:
            counted.append((site, site.unresolved))
            continue
        name = _resolve_target(site, registry)
        if not name:
            counted.append((site, "no activity of this package is registered under that name"))
            continue
        _, fn = registry[name]
        subjects.setdefault(name, _Subject(name=name, fn=fn)).sites.append(site)
    _POPULATION = _Population(subjects=subjects, counted=counted)
    return _POPULATION


def _needs_a_derived_deadline(subject: _Subject) -> bool:
    """Whether the generic default is too short for this activity's budget."""
    derived = deadline_for_budget(subject.budget_s)
    return (
        DEFAULT_GRPC_TIMEOUT_S is not None
        and derived is not None
        and derived > DEFAULT_GRPC_TIMEOUT_S
    )


def _ids(subjects: Sequence[_Subject]) -> list[str]:
    return [f"{s.name}[{s.budget_s:.0f}s]" for s in subjects]


def _gated() -> list[_Subject]:
    return sorted(
        (s for s in _population().subjects.values() if _needs_a_derived_deadline(s)),
        key=lambda s: s.name,
    )


# --------------------------------------------------------------------------------------
# Running a subject
# --------------------------------------------------------------------------------------


_PLACEHOLDER_STR = "gate-placeholder"
_SCALARS: dict[Any, Any] = {int: 0, str: _PLACEHOLDER_STR, bool: False, float: 0.0}


def _placeholder(annotation: Any) -> Any:  # noqa: ANN401
    """A value of the annotated shape that lets the activity RUN, not merely be called.

    Collections get ONE element: an activity quite properly returns early on an empty work
    list, and then never opens the stub this gate reads. Dataclasses are built with a
    placeholder for every field that has no default, so a required field does not stop the
    call before it starts. Strings are non-empty for the same reason — an activity that
    validates its arguments refuses an empty id before it opens anything.
    """
    origin = get_origin(annotation)
    if origin is Union or str(origin) == "types.UnionType":
        options = [a for a in get_args(annotation) if a is not type(None)]
        return _placeholder(options[0]) if options else None
    if origin is Literal:
        # One of the values the activity accepts: a placeholder outside a closed set is
        # refused before the stub opens, which is what an empty string used to do.
        values = get_args(annotation)
        return values[0] if values else None
    if origin in (list, Sequence, set, frozenset, tuple):
        args = get_args(annotation)
        element = _placeholder(args[0]) if args else None
        return [element] if origin is not tuple else (element,)
    if origin is dict or annotation is dict:
        return {}
    if inspect.isclass(annotation) and is_dataclass(annotation):
        hints = get_type_hints(annotation)
        required = {
            f.name: _placeholder(hints.get(f.name, str))
            for f in fields(annotation)
            if f.default is MISSING and f.default_factory is MISSING
        }
        return annotation(**required)
    return _SCALARS.get(annotation)


def _filled_reply(message_type: type, depth: int = 2) -> Any:  # noqa: ANN401
    """The reply `_placeholder` would build for an argument: strings non-empty, one element in
    every list, nested messages filled in turn down to ``depth``. Every other field keeps the
    message's own default."""
    hints = get_type_hints(message_type)
    values: dict[str, Any] = {}
    for f in fields(message_type):
        value = _filled_value(hints.get(f.name), depth)
        if value is not None:
            values[f.name] = value
    return message_type(**values)


def _filled_value(annotation: Any, depth: int) -> Any:  # noqa: ANN401
    origin = get_origin(annotation)
    if origin is Union or str(origin) == "types.UnionType":
        options = [a for a in get_args(annotation) if a is not type(None)]
        return _filled_value(options[0], depth) if options else None
    if origin in (list, Sequence):
        args = get_args(annotation)
        element = _filled_value(args[0], depth) if args else None
        return [element] if element is not None else None
    if annotation is str:
        return _PLACEHOLDER_STR
    if inspect.isclass(annotation) and is_dataclass(annotation) and depth > 0:
        return _filled_reply(annotation, depth - 1)
    return None


#: How a stub double answers a unary RPC. Two arms, because neither reply reaches every stub:
#: an EMPTY reply means "nothing to do", and an activity that hears it quite properly stops
#: before its next stub (provision_task_deployment never dispatches to the agent); a FILLED
#: reply lets it go on, but can send it down a path that reads a field as an error. The gate
#: judges every stub EITHER arm reached.
_REPLY_ARMS: Mapping[str, Callable[[type], Any]] = {
    "empty replies": lambda reply: reply(),
    "filled replies": _filled_reply,
}


def _placeholder_args(fn: Callable[..., Any]) -> list[Any]:
    # `eval_str=True`: every activity module has `from __future__ import annotations`, so the
    # annotations are STRINGS and a type-keyed placeholder map would match none of them — the
    # previous gate fed `None` to every parameter for its whole life that way.
    signature = inspect.signature(fn, eval_str=True)
    return [
        _placeholder(param.annotation)
        for param in signature.parameters.values()
        if param.default is inspect.Parameter.empty
        and param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
    ]


@dataclass
class _Opened:
    stub: str
    address: str
    #: The deadline the stub applies to a call that names none. The factory's default when
    #: none was passed; `None` = no deadline at all (a stream).
    timeout: float | None
    passed: bool
    fake: MagicMock

    def deadlines(self) -> list[tuple[str, float | None, bool]]:
        """``(what, deadline, chosen)`` for every deadline a call through this stub runs under.

        A per-call ``timeout=`` wins over the stub's for that call, so it is its own entry.
        A per-call ``None`` is NOT "no deadline": betterproto resolves it to the stub's value
        (see `create_stub`). The stub's own value is read only if some call relied on it, or
        if no call was made at all.

        ``chosen`` says whether somebody WROTE the deadline down — a ``timeout=`` at the stub
        or at the call — as opposed to inheriting the factory's generic default.
        """
        found: list[tuple[str, float | None, bool]] = []
        inherited = not self.fake.mock_calls
        for call in self.fake.mock_calls:
            name, _args, kwargs = call
            per_call = kwargs.get("timeout")
            if per_call is None:
                inherited = True
                continue
            found.append((f"{self.stub}.{name}(timeout=)", float(per_call), True))
        if inherited:
            found.insert(0, (
                f"{self.stub}({'timeout=' if self.passed else 'no timeout'})",
                self.timeout,
                self.passed,
            ))
        return found


async def _no_replies(*_args: Any, **_kwargs: Any) -> AsyncIterator[Any]:  # noqa: ANN401
    """A server stream that ends before its first message."""
    return
    yield


def _reply_type(rpc: Callable[..., Any]) -> type | None:
    """The reply message a unary RPC declares. The generated stubs quote it, sometimes
    through a module alias (``"__common_v1__.Empty"``), so it is looked up, not evaluated:
    evaluating the whole signature would trip over names imported only for type checking."""
    reply: Any = inspect.signature(rpc).return_annotation
    if isinstance(reply, str):
        head, *rest = reply.strip("'\"").split(".")
        reply = vars(sys.modules[rpc.__module__]).get(head)
        for part in rest:
            reply = getattr(reply, part, None)
    return reply if isinstance(reply, type) else None


def _double_of(stub_class: type, answer: Callable[[type], Any]) -> MagicMock:
    """A stand-in with the stub's own RPC shapes, every call recorded on ``mock_calls``.

    A unary RPC answers a fresh instance of its declared reply message, built by ``answer``
    (one of `_REPLY_ARMS`); a server stream ends before its first message. The bare
    ``AsyncMock`` this replaced answered EVERY attribute as a coroutine function: a stream read
    with ``async for`` got a coroutine it could not iterate, and a unary reply was itself an
    ``AsyncMock``, so a method called on it (``bundle.manifest.strip()``) built a coroutine
    nobody awaited. Three were dropped in every run, and activities were sent down failure
    paths the real stub cannot produce.
    """
    double = MagicMock()
    for name, rpc in inspect.getmembers(stub_class, inspect.isfunction):
        if name.startswith("_"):
            continue
        if inspect.isasyncgenfunction(rpc):
            setattr(double, name, MagicMock(side_effect=_no_replies))
        elif inspect.iscoroutinefunction(rpc):
            reply = _reply_type(rpc)
            if reply is None:
                raise TypeError(
                    f"{stub_class.__name__}.{name}: its reply message cannot be read off the "
                    "generated stub. Teach _reply_type the annotation's new form rather than "
                    "answering with a mock — a mock reply is what dropped coroutines before.",
                )
            setattr(double, name, AsyncMock(
                side_effect=lambda *_a, _r=reply, **_k: answer(_r),
            ))
    return double


class _Recorder:
    def __init__(self, answer: Callable[[type], Any]) -> None:
        self.opened: list[_Opened] = []
        self._answer = answer

    def create_stub(
        self, stub_class: type, address: str, **kwargs: Any,  # noqa: ANN401
    ) -> tuple[Any, Any]:
        fake = _double_of(stub_class, self._answer)
        self.opened.append(_Opened(
            stub=getattr(stub_class, "__name__", str(stub_class)),
            address=address,
            timeout=kwargs.get("timeout", DEFAULT_GRPC_TIMEOUT_S),
            passed="timeout" in kwargs,
            fake=fake,
        ))
        return fake, MagicMock()


class _RefusedError(OSError):
    """What every subprocess, socket and client connection gets inside the sandbox."""


def _refuse(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
    raise _RefusedError("the budget gate runs activities with no I/O")


async def _refuse_async(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
    raise _RefusedError("the budget gate runs activities with no I/O")


@contextlib.contextmanager
def _sandbox(tmp: Path, recorder: _Recorder) -> Iterator[None]:
    """No subprocess, no network, no real filesystem root — and every stub recorded.

    `create_stub` is replaced wherever it was imported BY NAME, in every loaded module of
    this service and of the shared package: an activity that opens its stub through a helper
    in another module is still the activity whose budget that stub runs under.
    """
    import httpx
    from temporalio.client import Client

    patch = pytest.MonkeyPatch()
    # Captured BEFORE the loop: `grpc_client` itself is one of the modules patched below, and
    # comparing against its attribute after that would match nothing further down the list.
    real_create_stub = grpc_client.create_stub
    real_close = grpc_client.close_channel_safely
    try:
        for module in list(sys.modules.values()):
            module_name = getattr(module, "__name__", "") or ""
            if not module_name.startswith(("orchestrator_service", "ai_council_shared")):
                continue
            if getattr(module, "create_stub", None) is real_create_stub:
                patch.setattr(module, "create_stub", recorder.create_stub)
            if getattr(module, "close_channel_safely", None) is real_close:
                patch.setattr(module, "close_channel_safely", AsyncMock())
        patch.setattr(asyncio, "create_subprocess_exec", _refuse_async)
        patch.setattr(asyncio, "create_subprocess_shell", _refuse_async)
        patch.setattr(subprocess, "run", _refuse)
        patch.setattr(subprocess, "Popen", _refuse)
        patch.setattr(httpx.AsyncClient, "send", _refuse_async)
        patch.setattr(Client, "connect", _refuse_async)
        # Anything else that dials out — a database driver, NATS — goes through the event
        # loop's resolver and connector; refusing there keeps a name lookup off the network.
        patch.setattr(asyncio.base_events.BaseEventLoop, "getaddrinfo", _refuse_async)
        patch.setattr(asyncio.base_events.BaseEventLoop, "create_connection", _refuse_async)
        patch.setattr(socket, "getaddrinfo", _refuse)
        patch.setattr(socket, "create_connection", _refuse)
        for name, value in settings.model_dump().items():
            if isinstance(value, Path) or name.endswith(("_dir", "_path", "_root")):
                patch.setattr(settings, name, type(value)(tmp / name) if value else value)
        yield
    finally:
        patch.undo()


@dataclass
class _Run:
    opened: list[_Opened]
    outcome: str


_RUNS: dict[str, _Run] = {}


async def _run(subject: _Subject, tmp: Path) -> _Run:
    if subject.name in _RUNS:
        return _RUNS[subject.name]
    opened: list[_Opened] = []
    outcomes: list[str] = []
    for arm, answer in _REPLY_ARMS.items():
        recorder = _Recorder(answer)
        root = tmp / arm.replace(" ", "-")
        root.mkdir()
        with _sandbox(root, recorder):
            try:
                await asyncio.wait_for(
                    ActivityEnvironment().run(subject.fn, *_placeholder_args(subject.fn)),
                    timeout=_SUBJECT_WALL_CLOCK_S,
                )
                outcome = "returned"
            except TimeoutError:
                outcome = f"still running after {_SUBJECT_WALL_CLOCK_S:.0f}s"
            except Exception as exc:  # noqa: BLE001 — what it does with fake replies is not ours
                outcome = f"raised {type(exc).__name__}"
        opened.extend(recorder.opened)
        outcomes.append(f"{arm}: {outcome}")
    run = _Run(opened=opened, outcome="; ".join(outcomes))
    _RUNS[subject.name] = run
    return run


# --------------------------------------------------------------------------------------
# The assertions
# --------------------------------------------------------------------------------------


def test_the_population_is_derived_and_not_vacuous(capsys: pytest.CaptureFixture[str]) -> None:
    """Print what was found, and refuse a population too small to mean anything.

    The floor is well under today's count and above what a broken walk returns: a walk that
    stopped recognising `execute_activity` would find nothing, and every parametrised case
    below would pass on an empty list.
    """
    population = _population()
    gated = _gated()
    with capsys.disabled():
        print(
            f"\nbudget gate: {sum(len(s.sites) for s in population.subjects.values())} "
            f"dispatches of {len(population.subjects)} orchestrator activities; "
            f"{len(gated)} need a deadline above the generic "
            f"{DEFAULT_GRPC_TIMEOUT_S}s; {len(population.counted)} dispatches counted, "
            "not executed:",
        )
        for subject in gated:
            sites = ", ".join(
                f"{s.workflow}:{s.line}={s.budget_source}" for s in subject.sites
            )
            print(f"  gated    {subject.name:<45} {subject.budget_s:>7.0f}s  {sites}")
        for site, why in sorted(population.counted, key=lambda c: (c[1], c[0].workflow)):
            print(f"  counted  {site.workflow}:{site.line} {site.target} — {why}")
    assert len(population.subjects) >= 60, (  # noqa: PLR2004 — see docstring
        f"the AST walk found only {len(population.subjects)} dispatched activities"
    )
    assert len(gated) >= 10, f"only {len(gated)} activities need a derived deadline"  # noqa: PLR2004


@pytest.mark.parametrize("subject", _gated(), ids=_ids(_gated()))
@pytest.mark.asyncio
@pytest.mark.expects_swallowed_step  # fake replies send activities down their failure paths
async def test_every_stub_outlives_the_activity_budget(
    subject: _Subject, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """The effect, not the source text: what `create_stub` actually received, per call."""
    if subject.name in _EXEMPT:
        pytest.skip(f"{subject.name}: {_EXEMPT[subject.name]}")
    run = await _run(subject, tmp_path)
    deadlines = [d for opened in run.opened for d in opened.deadlines()]
    with capsys.disabled():
        print(
            f"\n  {subject.name}: {run.outcome}, reached {len(run.opened)} stub(s): "
            + ", ".join(f"{what}={deadline}" for what, deadline, _ in deadlines),
        )
    required = deadline_for_budget(subject.budget_s)
    assert required is not None
    short = [
        (what, deadline) for what, deadline, chosen in deadlines
        if deadline is not None and deadline < required and not (
            # A deadline somebody DERIVED from a budget of the call's own — an item inside
            # a loop, a request that carries timeout_seconds — may be shorter than the whole
            # activity: stretching it to the activity's budget would let one hung item eat
            # every other item's time. What is never allowed is the silent generic default,
            # which is how the sweep's graph write died (2026-09-17).
            chosen and DEFAULT_GRPC_TIMEOUT_S is not None
            and deadline > DEFAULT_GRPC_TIMEOUT_S
        )
    ]
    assert not short, (
        f"{subject.name} runs under a {subject.budget_s:.0f}s start_to_close "
        f"({', '.join(f'{s.workflow}:{s.line}' for s in subject.sites)}) and reached "
        + ", ".join(f"{what} = {deadline}s" for what, deadline in short)
        + f" — a call through it dies at {short[0][1]}s while Temporal still allows the "
        f"activity {subject.budget_s:.0f}s, and the error then names the transport "
        "instead of the operation. Pass timeout=deadline_for_budget(<the constant the "
        "workflow's timeout is built from>)."
    )


@pytest.mark.parametrize("subject", _gated(), ids=_ids(_gated()))
@pytest.mark.asyncio
@pytest.mark.expects_swallowed_step  # fake replies send activities down their failure paths
async def test_the_workflow_derives_the_budget_from_the_activitys_constant(
    subject: _Subject, tmp_path: Path,
) -> None:
    """Read off the workflow's own expression: a restated literal is a second cap.

    Required only where a stub with a finite deadline was reached — an activity that opens
    no stub, or only streams, has no transport cap for the literal to drift from.
    """
    if subject.name in _EXEMPT:
        pytest.skip(f"{subject.name}: {_EXEMPT[subject.name]}")
    run = await _run(subject, tmp_path)
    if not any(d is not None for o in run.opened for _, d, _ in o.deadlines()):
        pytest.skip(f"{subject.name} reached no stub with a finite deadline")
    module_name, _ = _registry()[subject.name]
    activity_module = importlib.import_module(module_name)
    _, activity_imports = _module_bindings(ast.parse(inspect.getsource(activity_module)))
    held = {
        pair for pair in (
            {(module_name, name) for name in vars(activity_module)}
            | set(activity_imports.values())
        )
        if _is_budget_value(pair)
    }
    restated = [
        site for site in subject.sites
        # A site whose own budget fits the generic default cannot outlast any stub, so a
        # literal there is not a second cap on anything.
        if (deadline_for_budget(site.budget_s) or 0) > (DEFAULT_GRPC_TIMEOUT_S or 0)
        and not (site.imported_from & held)
    ]
    assert not restated, (
        f"{subject.name}'s timeout is restated rather than derived at "
        + ", ".join(f"{s.workflow}:{s.line} ({s.budget_source})" for s in restated)
        + f": nothing in it reaches a constant {module_name} also holds. Declare the "
        "budget once beside the activity, derive its stubs' deadline from it, and import "
        "it into the workflow."
    )


def test_every_declared_budget_constant_is_spent() -> None:
    """A `*_BUDGET_S` in an activity module is a promise that something spends it.

    Either a workflow's `start_to_close_timeout` is built from it, or it is sent to the
    server as `timeout_seconds` (convention case 3). Otherwise it is decorative — and a
    decorative budget is worse than none, because it reads as handled.
    """
    spent = {
        pair
        for subject in _population().subjects.values()
        for site in subject.sites
        for pair in site.imported_from
    }
    decorative: list[str] = []
    for module in activity_modules():
        # A workflow may spend a value the module DERIVES from the constant —
        # `SWEEP_TIMEOUT = timedelta(seconds=SWEEP_BUDGET_S)` — which spends it just the same.
        assigned, _ = _module_bindings(ast.parse(inspect.getsource(module)))
        for module_name, name in list(spent):
            if module_name == module.__name__ and name in assigned:
                spent |= {
                    (module.__name__, reached)
                    for reached in _names_reached(assigned[name], assigned)
                }
        for name, value in vars(module).items():
            if not name.endswith("_BUDGET_S") or not isinstance(value, int):
                continue
            if getattr(value, "__module__", None):
                continue
            declared_here = f"{name} =" in inspect.getsource(module)
            if not declared_here:
                continue
            if (module.__name__, name) in spent:
                continue
            if "timeout_seconds" in inspect.getsource(module):
                continue
            decorative.append(f"{module.__name__}.{name}")
    assert not decorative, (
        f"declared and spent by nothing: {decorative}. Build a workflow's "
        "start_to_close_timeout from it, or send it to the server as timeout_seconds."
    )


def test_every_inner_phase_is_spent_and_fits_inside_its_activity_s_budget() -> None:
    """An activity may divide its own allowance into phases. `*_PHASE_S` names one.

    The suffix is a contract, exactly as `*_BUDGET_S` is one (the budget gate above rejects a
    server-side allowance wearing that name, because the name asserts three things about
    Temporal that a server budget cannot satisfy). A PHASE asserts three different things,
    and each is a reason the suffix exists rather than a spelling:

    * **It is DERIVED from a budget in the same module**, so a phase and the allowance it
      divides cannot drift. That derivation is also what makes this gate possible without a
      hand-maintained map: a module holds several activities and therefore several budgets —
      `sync_branches` holds the sweep's and the refresh's — and only the expression says
      which one a phase belongs to. Naming a literal instead hides the pair from every reader
      including this one.
    * **Something spends it.** A phase constant nobody reads is decorative, and a decorative
      allowance is worse than none because it reads as handled.
    * **It is strictly SHORTER than that budget.** A phase is a share of the allowance, and
      what is left has to cover the rest of the pass. The branch sweep is the measured case:
      an inference allowed the whole 30 minutes leaves a repository with nothing written,
      which is the state the phase exists to end — Temporal kills the activity, and a killed
      activity reports nothing at all.

    Deliberately NOT asserted: any relation to a transport deadline. A phase is spent by the
    activity against its own clock, never as a gRPC deadline — that is what separates it from
    the budget family, and why it must not wear that family's name.
    """
    phases: list[str] = []
    offenders: list[str] = []
    for module in activity_modules():
        source = inspect.getsource(module)
        assigned, _ = _module_bindings(ast.parse(source))
        budgets = {
            name: value
            for name, value in vars(module).items()
            if name.endswith("_BUDGET_S") and isinstance(value, int) and name in assigned
        }
        for name, value in vars(module).items():
            if not name.endswith("_PHASE_S") or not isinstance(value, int):
                continue
            if name not in assigned:
                continue
            phases.append(f"{module.__name__}.{name}")
            # "Spent" is read off the module's own text: every other mention of the name.
            # One mention is the assignment itself, so a phase nothing reads has exactly one.
            if source.count(name) < 2:
                offenders.append(f"{module.__name__}.{name}: declared and read by nothing")
            parents = _names_reached(assigned[name], assigned) & set(budgets)
            if not parents:
                offenders.append(
                    f"{module.__name__}.{name} is not derived from any of this module's "
                    f"budgets ({', '.join(sorted(budgets)) or 'it declares none'}) — a phase "
                    "written as its own literal is a second cap that drifts from the first, "
                    "and nothing can say which activity's allowance it divides"
                )
            for budget_name in sorted(parents):
                if value >= budgets[budget_name]:
                    offenders.append(
                        f"{module.__name__}.{name}={value}s is not shorter than "
                        f"{budget_name}={budgets[budget_name]}s — a phase allowed the whole "
                        "activity budget leaves nothing for the rest of the pass, and "
                        "Temporal kills an activity that runs past it"
                    )
    assert phases, (
        "no `*_PHASE_S` constant found in any activity module — either the suffix was "
        "renamed away (then this gate is dead and should go with it) or the walk is broken"
    )
    assert not offenders, "\n".join(offenders)


def test_a_patch_id_chunk_ends_inside_the_sweeps_silences() -> None:
    """ONE chunk of patch-id diffs is the longest step the content-merge phase takes unannounced,
    and the chunk running when the phase's soft stop is noticed must end before the activity does.

    Both are relations between constants that live in two packages — the chunk's allowance in
    ``git_branches``, the windows in the sweep — so they are pinned here, where both are in view.
    The whole-range pipeline the chunks replaced was allowed 900 s inside a 600 s heartbeat window,
    and Temporal killed the pass that was waiting on it every hour (ADR-168).
    """
    from ai_council_shared.git_branches.content_merges import PATCH_ID_CHUNK_TIMEOUT_SECONDS
    from orchestrator_service.activities.sync_branches import (
        MERGE_PHASE_S,
        SWEEP_BUDGET_S,
        SWEEP_HEARTBEAT,
    )

    assert SWEEP_HEARTBEAT.total_seconds() > PATCH_ID_CHUNK_TIMEOUT_SECONDS, (
        f"one chunk may take {PATCH_ID_CHUNK_TIMEOUT_SECONDS:.0f}s and the sweep cannot beat "
        f"during it, while Temporal declares it dead after {SWEEP_HEARTBEAT.total_seconds():.0f}s"
    )
    assert SWEEP_BUDGET_S - MERGE_PHASE_S > PATCH_ID_CHUNK_TIMEOUT_SECONDS, (
        f"the content phase stops at {MERGE_PHASE_S}s of {SWEEP_BUDGET_S}s, which leaves less "
        f"than one chunk ({PATCH_ID_CHUNK_TIMEOUT_SECONDS:.0f}s) for the chunk already running "
        f"and the writes that land the pass"
    )
