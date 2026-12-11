"""Every read that counts over `mcp_tool_call` says whether it shows what was LOST.

## What this gate is for (AF-191)

`ingest_gap` records events the dispatcher could not deliver. `count_dropped_events`
turns that ledger into one number, and exactly ONE reader asks for it —
`get_tool_usage`, which puts it on `ToolUsagePanel` as `dropped_events`.

Every other read over the same raw table is computed from rows that are missing the
same events, and says nothing about it. That is the shape the project keeps paying
for: a number whose sample shrank and whose reader cannot tell.

So this gate does not demand the number. It demands a **verdict**, at the handler,
in one of three values — and refuses a handler that carries none:

    shown   the surface renders the coverage figure
    n/a     a lost event cannot distort this answer, and the docstring says why
    owed    it CAN distort it and the figure is not there yet — an open defect,
            named where it lives instead of in a tracker nobody greps

`owed` is deliberately a legal answer. A gate that only accepted `shown` would be
answered by deleting the surface or by writing a false `n/a`, and the second is the
laundering this project already has a name for. A declared debt is countable:

    grep -c "COVERAGE: owed" services/telemetry-service/src/**/read_path.py

## Why the population is DERIVED and not listed

A list of surfaces is the hand-maintained registry the project's MUST forbids: the
sixth reader over `mcp_tool_call` would be added by someone who never opens this
file. So the population comes off the seam — repository methods that issue a SELECT
over the `McpToolCall` model — and then the read-path handlers that call them.

## What it cannot do

It judges the DECLARATION, never the claim. A handler that writes `n/a` with a
plausible-sounding reason passes, and no static check can tell a sound exemption
from a comfortable one. That limit is the same one the model-output boundary gate
states about itself, and it is why the verdict vocabulary has three values rather
than two: `owed` costs nothing to write honestly, so there is no pressure to reach
for a false `n/a`.
"""
from __future__ import annotations

import ast
import inspect
import pathlib
import re

import ai_council_telemetry
import pytest
from ai_council_telemetry.storage.repository import TelemetryRepository

from tests.assembled_classes import assembly_modules

#: The IMPORTED package, so a mutation run on a copy put first on ``PYTHONPATH`` is seen.
SERVICE = pathlib.Path(ai_council_telemetry.__file__).resolve().parent
HANDLERS_DIR = SERVICE / "grpc_handlers"

#: `COVERAGE: <verdict> — <reason>`. The reason is required and must carry words: a
#: bare verdict is a token, and a token is what a reader skips.
_VERDICT = re.compile(
    r"COVERAGE:\s*(?P<verdict>shown|n/a|owed)\s*[—-]\s*(?P<reason>\S.{15,})",
)

#: The row whose answer is known BEFORE the run. `get_tool_usage` is the one handler
#: that calls `count_dropped_events`, so a walk that cannot find it declaring `shown`
#: has not found the population — it has found nothing, about anything.
_KNOWN_ANSWER = ("get_tool_usage", "shown")

_SELECT = re.compile(r"\bselect\s*\(")

#: A write, in the shapes this repository uses.
_WRITE = re.compile(r"\b(?:pg_insert|insert)\s*\(|\.merge\(|session\.add\(")


#: Models a reconciler READS FROM rather than writes to. `McpToolCall` is the raw
#: source; anything else a reconciler touches is the aggregate it maintains, and
#: that is what the transitive hop below is looking for.
_RAW = "McpToolCall"

#: Anything that is not a model. `_declared_models()` reads the real list off
#: `storage/models.py`, so a table added tomorrow is included without an edit here.
_MODELS_FILE = SERVICE / "storage" / "models.py"


def _declared_models() -> set[str]:
    """Every SQLAlchemy model class declared by the service.

    Read off the module rather than listed, so the transitive hop below cannot
    quietly stop seeing an aggregate somebody adds next month.
    """
    tree = ast.parse(_MODELS_FILE.read_text(encoding="utf-8"))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        and any(
            isinstance(sub, ast.Assign)
            and any(
                isinstance(tgt, ast.Name) and tgt.id == "__tablename__"
                for tgt in sub.targets
            )
            for sub in node.body
        )
    }


def _reading_methods() -> set[str]:
    """Repository methods that read tool-call data — DIRECTLY or through an aggregate.

    ## The direct hop

    A method whose body carries `McpToolCall` and a `select(...)`. A write is
    excluded by asking what the method DOES rather than by name: an insert builds
    no `select(...)`, so one predicate finds the readers and excludes the writer
    with no second rule to keep in step.

    ## The transitive hop, and why it exists

    The direct hop alone was **wrong, and its own docstring said how**: it declared
    that a handler reaching the data by a second route falls out of the walk. Session
    `ai-council-c0` measured that from the READER side — starting at
    `ui/src/features/telemetry/components/`, never touching the symbol `McpToolCall`
    — and the blind spot fired on the first try:

        MostReadKnowledgePanel -> /telemetry/knowledge-access -> grpc_pool.RAG (not telemetry)
                               -> rag-service -> knowledge_access_daily.tool_count

    A number computed over tool calls, one service and one aggregate away. Confirmed
    here: `list_knowledge_access` selects `KnowledgeAccessDay` and never names
    `McpToolCall`.

    So the aggregates are found the only way that does not become a list: a
    reconciler that READS `McpToolCall` names the model it maintains, and readers of
    THAT model are surfaces too. One hop, derived from the reconcilers themselves.

    **Still one hop, deliberately.** A reader of a table derived from an aggregate
    would need a second round, and no such table exists today — stated so the bound
    reads as a decision rather than as coverage it does not have.
    """
    models = _declared_models()

    direct: set[str] = set()
    written_here: set[str] = set()
    written_elsewhere: set[str] = set()
    bodies: dict[str, str] = {}

    for node, segment in _repository_functions():
        bodies[node.name] = segment
        if _RAW in segment and _SELECT.search(segment):
            direct.add(node.name)
            # WRITES, not merely mentions. Every reader of the raw table names other
            # models in passing — `list_active_sessions` joins `AgentSession` — and
            # counting a JOIN as "an aggregate derived from tool calls" pulled seven
            # unrelated handlers in on the first attempt. A model whose rows this
            # method MAINTAINS is the aggregate; one it reads beside the raw table is
            # just the other side of a join.
            if _WRITE.search(segment):
                written_here |= {m for m in models if m != _RAW and m in segment}
        elif _WRITE.search(segment):
            written_elsewhere |= {m for m in models if m in segment}

    # An aggregate DERIVED from tool calls is written ONLY by code that reads them.
    # `AgentSession`, `ClientHookEvent`, `SessionOutcome`, `SessionLink` and the
    # deletion audit all have independent producers — ingest, the outcomes handler,
    # the GDPR cascade — so a method touching one of those is not reading a number
    # computed over tool calls. Subtracting the independently-written models is what
    # separates "the reconciler's ledger" from "a table this method happened to
    # write on the same trip", and it needs no list: both halves come off the AST.
    aggregates = written_here - written_elsewhere

    transitive = {
        name
        for name, segment in bodies.items()
        if name not in direct
        and _SELECT.search(segment)
        and any(agg in segment for agg in aggregates)
    }
    return direct | transitive


def _repository_functions() -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]]:
    """Every function of every module ``TelemetryRepository`` is assembled from, with its source.

    The whole assembly, not ``repository.py``: the writers this walk subtracts as
    ``written_elsewhere`` live in the mixins too, and a walk over one file loses them
    the day they move — the population then GROWS by every reader of a table whose
    independent writer it no longer sees.
    """
    out: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]] = []
    for module in assembly_modules(TelemetryRepository):
        src = inspect.getsource(module)
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                out.append((node, ast.get_source_segment(src, node) or ""))
    return out


def _call_sites_of(name: str) -> set[str]:
    """Files that CALL `name`, counted from the AST rather than by substring.

    Written this way because the substring version fired on its own explanation:
    the docstrings this gate demands must be free to NAME `count_dropped_events`
    while saying why a surface does not use it, and a `.count("…(")` reads a
    mention as a call. That is the use-vs-mention failure recorded in
    `knowledge/note/913b932e…`, met here on the first run.
    """
    found: set[str] = set()
    for path in SERVICE.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == name) or (
                isinstance(func, ast.Name) and func.id == name
            ):
                found.add(path.name)
    return found


def _handlers_over(methods: set[str]) -> dict[str, ast.AsyncFunctionDef | ast.FunctionDef]:
    """Every gRPC handler that calls one of those methods.

    The walk covers the WHOLE `grpc_handlers` package, not `read_path.py` alone. A
    file-scoped walk would have silently excluded `delete_user_telemetry`, which
    lives in `gdpr.py` and reads the same table — and a surface excluded by which
    file it sits in is excluded for a reason that has nothing to do with the
    question being asked.

    Matched on `self._repository.<name>(`, which is how every handler here reaches
    storage. **Blind spot, stated rather than discovered:** a handler that grows a
    second route to the data — a helper, a second repository object — stops being
    seen by this walk, and its absence looks exactly like compliance.
    """
    out: dict[str, ast.AsyncFunctionDef | ast.FunctionDef] = {}
    for path in sorted(HANDLERS_DIR.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.name.startswith("_"):
                continue
            segment = ast.get_source_segment(src, node) or ""
            if any(f"self._repository.{m}(" in segment for m in methods):
                out[node.name] = node
    return out


class TestTheCoverageVerdictIsDeclaredAtEverySurface:
    def test_the_walk_found_the_seam_at_all(self) -> None:
        """A zero here means the parser drifted, not that nothing reads the table."""
        methods = _reading_methods()
        assert len(methods) >= 5, (
            f"only {len(methods)} repository methods SELECT over McpToolCall — "
            "the walk has stopped seeing the seam"
        )

    def test_the_known_answer_row_is_in_the_population(self) -> None:
        """The control, planted deliberately.

        `get_tool_usage` is the single caller of `count_dropped_events` — verified by
        grepping the service, not by memory. If the derivation cannot find the one
        handler whose verdict is already settled, its verdict about the others is
        worth nothing.
        """
        name, expected = _KNOWN_ANSWER
        handlers = _handlers_over(_reading_methods())
        assert name in handlers, (
            f"{name} counts over mcp_tool_call and shows dropped_events, and the "
            "derivation did not find it"
        )
        doc = ast.get_docstring(handlers[name]) or ""
        match = _VERDICT.search(doc)
        assert match is not None, f"{name} carries no COVERAGE line"
        assert match.group("verdict") == expected

        callers = _call_sites_of("count_dropped_events")
        assert len(callers) == 1, (
            f"count_dropped_events now has {len(callers)} call sites {sorted(callers)} — "
            "the control above assumes exactly one, so re-derive which handler is "
            "the known answer"
        )

    def test_every_surface_carries_one_of_the_three_verdicts(self) -> None:
        handlers = _handlers_over(_reading_methods())
        assert handlers, "no read-path handler reaches mcp_tool_call — the walk is broken"

        undeclared = []
        for name, node in sorted(handlers.items()):
            doc = ast.get_docstring(node) or ""
            if not _VERDICT.search(doc):
                undeclared.append(name)

        assert not undeclared, (
            "these handlers count over `mcp_tool_call` and do not say whether a lost "
            "event distorts them. Add one line to the docstring:\n"
            "    COVERAGE: shown|n/a|owed — <why>\n"
            "See this module's docstring for what each value means.\n"
            "  " + "\n  ".join(undeclared)
        )

    def test_a_verdict_without_a_reason_does_not_count(self) -> None:
        """The anti-vacuity check for the pattern itself.

        A regex that accepts a bare `COVERAGE: n/a` would let the whole population be
        silenced by four tokens. Driven from a synthetic string rather than the real
        file, because the real file is exactly where such a line must never appear.
        """
        assert _VERDICT.search("COVERAGE: n/a") is None
        assert _VERDICT.search("COVERAGE: n/a — short") is None
        assert _VERDICT.search("COVERAGE: shown — dropped_events rides on the response")
        assert _VERDICT.search("COVERAGE: sometimes — a long enough reason here") is None


class TestTheDebtIsCountable:
    def test_owed_surfaces_are_reported_rather_than_hidden(self) -> None:
        """Not a pass/fail on the number — a printed value beside the result.

        The count is asserted only against its own population, so this test cannot
        fail for having debt; it fails if the arithmetic stops adding up, which is
        the way a silently shrinking population announces itself.
        """
        handlers = _handlers_over(_reading_methods())
        verdicts: dict[str, str] = {}
        for name, node in handlers.items():
            match = _VERDICT.search(ast.get_docstring(node) or "")
            if match:
                verdicts[name] = match.group("verdict")

        assert len(verdicts) == len(handlers), (
            "some surface lost its verdict between the two walks"
        )
        owed = sorted(n for n, v in verdicts.items() if v == "owed")
        shown = sorted(n for n, v in verdicts.items() if v == "shown")
        print(  # noqa: T201 - the frame beside the result, read from the run log
            f"\nmcp_tool_call surfaces: {len(verdicts)}  "
            f"shown={len(shown)} {shown}  owed={len(owed)} {owed}",
        )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
