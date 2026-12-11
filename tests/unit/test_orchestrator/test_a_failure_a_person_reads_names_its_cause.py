"""A workflow may not stringify an activity's exception into a record a person reads.

`ActivityError` stringifies to Temporal's own "Activity task failed", which names
nothing. The message the activity actually raised lives on the cause, and
`orchestrator_service.failure_messages` exists to get it: `activity_reason` for a log,
`human_reason` for a surface a person reads. The MUST convention
`carry-the-cause-into-the-user-visible-failure-record` states this as rule 4.

WHY A GATE AND NOT CARE. Measured 2026-08-26 across the eleven workflow modules:
`analyze_project` introduced the helper and uses it eight times — and still had one
site (`error_msg = f"Vectorization failed: {exc}"`) that did not. The author of the
rule, in the module that carries the rule, missed one. Ten other modules never adopted
it at all, so seventeen sites wrote "Activity task failed" into a record somebody reads:
a poll status on the Tickets page, a judging journal row, a seed-run report, six turn
errors in the task chat.

WHAT IS CHECKED, AND WHY IT IS *STRINGIFICATION* RATHER THAN *DESTINATION*. Deciding
"does this value reach a person" needs a list of person-facing sinks, and a list is the
thing that gets forgotten (`Correctness must not depend on a hand-maintained registry`).
Stringification is the moment the cause is destroyed, and it is decidable from the
syntax alone with no registry: once `str(exc)` has run, no downstream hop can recover
what it dropped. So passing the exception OBJECT onward is fine — `task_lifecycle`'s
`_terminalize_turn(request_id, exc)` unwraps it downstream, and the gate leaves it alone.

Logger calls are exempt, deliberately: `errors.py` documents that log lines keep the raw
form, where the transport repr and status code are worth having.

WHICH WAY THIS INSTRUMENT ERRS, because a check that does not say is read as neutral.
It OVER-reports. The predicate is "the guarded body awaits anything", not "the guarded
body dispatches an activity", so a `try` awaiting an ordinary local coroutine is caught
too and its handler is asked to unwrap an exception no `ActivityError` ever wraps. That
costs nothing — `human_reason` returns `str(exc)` for an exception with no cause, so the
message is unchanged — but it is worth naming, because an over-reporting check reads as
diligence and nobody re-checks it, whereas the under-reporting draft it replaced read as
a clean bill of health while missing the site that prompted the gate. In one evening this
instrument occupied both roles; the direction it errs in now is the deliberate one.
"""
from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

from tests.unit.test_orchestrator.build_population import label, source_path, workflow_modules


def _workflow_files() -> list[tuple[str, Path]]:
    """``(label, file)`` of every workflow module the build's worker runs."""
    return [(label(m), source_path(m)) for m in workflow_modules()]


#: Calls that put work on a queue. Kept for the population report only — the check
#: itself keys off ``await``, for the reason in :func:`_dispatches`.
_DISPATCH = frozenset({
    "execute_activity",
    "execute_local_activity",
    "execute_out_of_band_activity",
    "execute_child_workflow",
    "start_child_workflow",
})

#: The sanctioned unwrappers. Anything reaching a string through one of these is fine.
_UNWRAPPERS = frozenset({"activity_reason", "human_reason", "turn_failure_terminal"})

_LOG_METHODS = frozenset({
    "debug", "info", "warning", "error", "exception", "critical",
})


def _called_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _is_logger_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr in _LOG_METHODS
        and "logger" in ast.unparse(func.value)
    )


def _dispatches(try_node: ast.Try) -> bool:
    """True when the guarded body AWAITS anything.

    Not "contains a call named `execute_activity`". The first draft did exactly that
    and could not see the site that prompted this gate: `ticket_source_poll`'s sweep
    wraps `await self._sweep_one(source, output)`, and the dispatch is a level down
    inside that method. A syntactic walker does not follow calls, so the one handler
    that stamps a FAILED status onto a page an operator reads was invisible to the
    check written to protect it.

    `await` is the right predicate rather than a widening of convenience: inside a
    workflow almost every await IS a Temporal command, so an exception caught around
    one may be an `ActivityError`. And the widening is free — `human_reason` falls
    back to `str(exc)` for an exception with no cause, so applying it to a locally
    raised error costs nothing and changes no message.
    """
    return any(
        isinstance(node, ast.Await)
        for stmt in try_node.body
        for node in ast.walk(stmt)
    )


def _mentions(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(child, ast.Name) and child.id == name
        for child in ast.walk(node)
    )


def _guarded(node: ast.AST, name: str) -> bool:
    """True when every mention of *name* under *node* passes through an unwrapper."""
    return any(
        isinstance(child, ast.Call)
        and _called_name(child) in _UNWRAPPERS
        and _mentions(child, name)
        for child in ast.walk(node)
    )


def _turns_into_text(node: ast.AST, name: str) -> bool:
    """Does *node* convert *name* into a string?

    Three spellings, because the defect does not care which one is used and a grep for
    `str(exc)` finds only the first: `seed_project_knowledge` wrote
    `result.errors.append(f"{label}: {exc}")`, which is the same loss in an f-string,
    and my own grep missed it until the AST walk was written.
    """
    if isinstance(node, ast.FormattedValue):
        return _mentions(node, name)
    if isinstance(node, ast.Call):
        return _called_name(node) in {"str", "repr", "format"} and _mentions(node, name)
    if isinstance(node, ast.BinOp):
        return (
            isinstance(node.op, ast.Mod)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, str)
            and _mentions(node.right, name)
        )
    return False


def _stringifications(handler: ast.ExceptHandler, name: str) -> list[ast.expr]:
    """Every place under *handler* where the caught exception becomes text.

    `ast.expr`, not `ast.AST`: all three shapes collected here are expressions, and only
    expressions carry `lineno` — which `_offences` reads to report the site. The wider
    annotation type-checked fine until something read a position off the result, so the
    error surfaced one edit AFTER the one that introduced it.
    """
    return [
        n for n in ast.walk(handler)
        if isinstance(n, ast.expr) and _turns_into_text(n, name)
    ]


def _enclosing_calls(root: ast.AST, target: ast.AST) -> list[ast.Call]:
    return [
        node for node in ast.walk(root)
        if isinstance(node, ast.Call) and target in set(ast.walk(node))
    ]


def _offences(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: list[tuple[int, str]] = []
    for try_node in (n for n in ast.walk(tree) if isinstance(n, ast.Try)):
        if not _dispatches(try_node):
            continue
        for handler in try_node.handlers:
            if not handler.name:
                continue
            for node in _stringifications(handler, handler.name):
                if _guarded(node, handler.name):
                    continue
                if any(_is_logger_call(c) for c in _enclosing_calls(handler, node)):
                    continue
                out.append((node.lineno, ast.unparse(node)[:78]))
    return out


def _modules_by_ast() -> set[str]:
    """Modules the walker actually inspects."""
    found = set()
    for name, path in _workflow_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Try) and _dispatches(node)):
                continue
            if any(h.name for h in node.handlers):
                found.add(name)
    return found


def _code_only_lines(source: str) -> list[tuple[int, str]]:
    """(indent, code text) per physical line, with comments and string BODIES removed.

    `tokenize` is a LEXER, not a parser: it classifies tokens without building a tree and
    knows nothing about what a `try` body is. So this stays a second IMPLEMENTATION of the
    question rather than a second view of the AST — while no longer seeing words where
    there is no code. `ai-council-47` measured the gap: 44 occurrences of `await` inside
    comments and strings under `services/`, of which `nightly_analysis.py:209` is the
    sharpest — a comment reading "no await between read and write", an assertion of
    ABSENCE that a substring scan reads as presence. None sits inside a guarded body
    today; `task_lifecycle.py` is the most-edited module here, and one refactor wrapping
    such a line in a `try` would switch on a false red. A gate that cries wolf gets tidied
    away rather than debugged, so zero occurrences is a reason to fix, not to wait.

    DECLARED LIMIT, below Python 3.12. `FSTRING_MIDDLE` is guarded with `getattr` because the
    constant does not exist before 3.12 and naming it directly would raise at IMPORT — the gate
    would not run rather than answer wrongly, and CLAUDE.md declares 3.11 supported. The second
    half of that version gap is NOT fixed: before PEP 701 an f-string is a single `STRING`
    token, so discarding strings also discards the interpolated expressions inside them, and
    `f"{await foo()}"` would be invisible to this reader while the AST sees it — the set
    comparison would then fail loudly for a reason that is not a defect. Measured by
    `ai-council-47`: zero occurrences of `await` inside an f-string under `services/`, so the
    case is latent, and the runtime here is 3.12.8 where interpolations tokenise as real `NAME`
    tokens. Written down rather than left implicit: an undeclared exemption is indistinguishable
    from an oversight, and the next reader either "fixes" it or copies it.
    """
    keep: dict[int, list[str]] = {}
    skip = {
        tokenize.COMMENT, tokenize.STRING, tokenize.NL, tokenize.NEWLINE,
        tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER,
    }
    fstring_middle = getattr(tokenize, "FSTRING_MIDDLE", None)
    if fstring_middle is not None:
        skip.add(fstring_middle)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type in skip:
                continue
            keep.setdefault(tok.start[0], []).append(tok.string)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return []
    raw = source.split("\n")
    out: list[tuple[int, str]] = []
    for lineno, parts in sorted(keep.items()):
        original = raw[lineno - 1] if lineno - 1 < len(raw) else ""
        out.append((len(original) - len(original.lstrip()), " ".join(parts)))
    return out


_TRY = re.compile(r"^try\s*:$")
_NAMED_EXCEPT = re.compile(r"^except\b.*\bas\s+\w+\s*:$")


def _guards_an_awaited_body(source: str) -> bool:
    """A `try:` holding an `await`, closed by a NAMED `except` at the same column."""
    stack: list[tuple[int, bool]] = []  # (indent of `try:`, saw an await since)
    for indent, code in _code_only_lines(source):
        if not code:
            continue
        while stack and indent < stack[-1][0]:
            stack.pop()
        if _TRY.match(code):
            stack.append((indent, False))
            continue
        if stack and re.search(r"\bawait\b", code):
            stack[-1] = (stack[-1][0], True)
        if stack and indent == stack[-1][0] and _NAMED_EXCEPT.match(code):
            if stack[-1][1]:
                return True
            stack.pop()
    return False


def _modules_by_text() -> set[str]:
    """The SAME question as :func:`_modules_by_ast`, answered by a different mechanism.

    The first draft asked a DIFFERENT question — "a named `except` anywhere in the file
    AND an `await` anywhere in the file" — and `ai-council-47` named what that costs. That
    predicate is a superset of the AST one BY CONSTRUCTION: a module with `except X as e:`
    in one function and an `await` in another satisfies it while the AST walker correctly
    ignores it. The comparison below would then fail where nothing is wrong, and the only
    ways out are an allowlist — reinstating the hand-maintained registry this repo forbids
    — or narrowing the text reader until it shares the walker's blind spots, which is the
    thing a second reader exists to avoid.

    So both readers are made to answer the same question instead, by different mechanisms:
    an AST walk on one side, a lexer and an indentation stack on the other.
    """
    return {
        name
        for name, path in _workflow_files()
        if _guards_an_awaited_body(path.read_text(encoding="utf-8"))
    }


class TestTheCauseSurvivesToTheReader:
    def test_no_workflow_stringifies_an_activity_failure_by_hand(self) -> None:
        """The subject. Dies on: any site writing `str(exc)` / f"{exc}" into a record.

        The failing message names each site, because the fix is per-site (choose
        `human_reason` for a person, `activity_reason` for a log line kept as data).
        """
        offences = {
            name: found
            for name, path in _workflow_files()
            if (found := _offences(path))
        }
        assert not offences, (
            "a workflow turns an activity's exception into text without unwrapping it, "
            "so the record a person reads will say Temporal's 'Activity task failed' "
            "instead of what actually broke. Use `human_reason(exc)` for a surface a "
            "person reads, `activity_reason(exc)` for a log line kept as data:\n"
            + "\n".join(
                f"  {name}:{line}  {src}"
                for name, found in sorted(offences.items())
                for line, src in found
            )
        )

    def test_every_module_a_reader_can_see_is_a_module_the_walker_saw(self) -> None:
        """Anti-vacuity — and NOT as a threshold, which is the trap it looks like.

        The first draft asserted `handlers >= 20`. `ai-council-47` pointed out that this
        repository has already been bitten by exactly that guard: `test_hook_discipline`
        read `HOOK_DEFS` with a regex that required a single string literal, `kb-marker.sh`
        was written as three concatenated literals, and the gate saw 14 hooks out of 15
        for MONTHS — with `len(hooks) >= 10` standing watch. A threshold cannot notice one
        lost item; 14 sailed through, and the hook it lost was the one opening the KB gate.

        So the population is derived TWICE, by two different readers, and they must agree.
        A module holding a named handler and an await must be one the AST walker inspected;
        if it is not, the walker has gone blind to a shape and says so by name rather than
        by a number that still looks healthy.
        """
        by_ast, by_text = _modules_by_ast(), _modules_by_text()
        missed = by_text - by_ast
        assert by_ast == by_text, (
            "the two readers disagree about which modules hold a named handler around an "
            f"awaited body: only-AST={sorted(by_ast - by_text)} "
            f"only-text={sorted(by_text - by_ast)}. They answer the same question by "
            "different mechanisms, so a divergence is a defect in one of them, not a "
            "module to be excused."
        )
        assert not missed, (
            "these workflow modules contain a named `except` and an `await`, and the AST "
            f"walker did not inspect them: {sorted(missed)}. The walker has stopped "
            "recognising a shape the source actually uses, so a clean result from the "
            "gate above means 'not looked at' rather than 'looked at and clean'."
        )
        assert len(by_ast) >= len(by_text) > 0, (by_ast, by_text)

    def test_the_word_await_in_a_comment_is_not_an_await(self) -> None:
        """The text reader must not see code in prose. Control supplied by `ai-council-47`.

        They measured 44 occurrences of `await` inside comments and strings under
        `services/`, none currently inside a guarded body — so this gate does not cry wolf
        today. The material is there though, and the sharpest specimen is used verbatim
        below: `nightly_analysis.py:209` asserts the ABSENCE of an await, which a substring
        scan reads as its presence. Zero occurrences is the reason to fix rather than to
        wait — the first one arrives with no observer, and a gate that false-reds is tidied
        away rather than debugged.

        The answer is known before the run: there is no real `await` in either arm.
        """
        prose = (
            "async def f():\n"
            "    try:\n"
            "        # single-threaded and cooperative - no await between read and write.\n"
            '        note = "we await nothing here"\n'
            "        value = compute()\n"
            "    except Exception as exc:\n"
            "        handle(exc)\n"
        )
        assert not _guards_an_awaited_body(prose)

        # …and the same shape WITH a real await must still be seen, or the fix above would
        # have been a way of never reporting anything.
        real = prose.replace("        value = compute()", "        value = await compute()")
        assert _guards_an_awaited_body(real)

    def test_the_detector_sees_all_three_spellings(self) -> None:
        """The positive control, on inputs whose right answer is known before the run.

        Without it the gate above passes identically when `_stringifications` is broken
        and returns nothing — the shape this project keeps paying for, a green that means
        'not examined' rather than 'examined and clean'.
        """
        source = (
            "try:\n"
            "    await workflow.execute_activity(thing)\n"
            "except Exception as exc:\n"
            "    a = str(exc)\n"
            '    b = f"failed: {exc}"\n'
            '    c = "failed: %s" % exc\n'
            "    workflow.logger.error('fine: %s', exc)\n"
            "    d = human_reason(exc)\n"
            "    e = passed_along(exc)\n"
        )
        handler = ast.parse(source).body[0].handlers[0]  # type: ignore[attr-defined]
        nodes = _stringifications(handler, "exc")
        caught = {ast.unparse(n) for n in nodes}
        # The SET, not a count: a count of three is also what a detector that finds the
        # wrong three returns. Written out, it says which spellings are covered — and the
        # first draft of this control asserted four, because its author counted the
        # logger line as a stringification. The exemptions below are the other half.
        assert caught == {"str(exc)", "{exc}", "'failed: %s' % exc"}, caught

        try_node = ast.parse(source).body[0]
        assert _dispatches(try_node)  # type: ignore[arg-type]

        # …and the two exemptions really exempt, so the gate cannot pass by refusing
        # everything: `human_reason(exc)` is guarded, the logger line is a log.
        guarded = [n for n in nodes if _guarded(n, "exc")]
        assert len(guarded) == 0, "no bare stringification should look guarded"
        assert _guarded(ast.parse("human_reason(exc)"), "exc")
        assert _is_logger_call(ast.parse("workflow.logger.error(exc)").body[0].value)  # type: ignore[attr-defined]
