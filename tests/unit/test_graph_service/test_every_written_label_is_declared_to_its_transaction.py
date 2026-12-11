"""A ``write_transaction`` names every label its block writes (KR-28, amendment to ADR-195 2026-11-02).

``Neo4jRepository.write_transaction(*labels)`` ensures ``idx_fqn_<label>`` for the labels it is told
about, before the transaction opens: Neo4j refuses schema and data in one transaction, and the text of
a statement is known only inside the block. So the list cannot be derived by the primitive, it is part
of the write's contract, and it is exactly the kind of list that gets forgotten: on the stand
(2026-10-30) ``record_claim_review_outcomes`` had written 173 ``:ClaimReviewComparison`` nodes without
naming the label, the one type of the product with no fqn index. This is option 2 of the convention
"Correctness must not depend on a hand-maintained registry": the list stays, this gate reads the true
set off the code and fails on any difference.

WHAT IT READS: every ``async with <x>.write_transaction(...) as tx`` in ``graph_service.domain``, and
every block opened through a function that forwards its ``*labels`` (``branches._writing_branch_graph``).
Inside each, every ``tx.query(<statement>, ...)``, following ``tx`` into a module-level function it is
passed to (``claims._apply_one``), also one the function imports itself
(``anchors.reanchor_onto_merge_commit``). Statements and labels are read from the imported modules, so an
imported constant and an f-string assembled at import are read as what they are. A condition such as
``PROBE_LABEL if probes else REQUEST_LABEL`` is read per value of its test, the two sides of one test
together: a block that declares the probe's label and writes the request's is an offence in that world.

A statement written ``TEMPLATE.format(label=LABEL)`` is read as the text it makes, when the template and
every value are constants.

THE SECOND SUBJECT (KR-29, 2026-11-05): a write outside any block. On the fresh Neo4j of 2026-11-02 two
such statements left their label unindexed, and every ``MERGE`` by ``fqn`` scanned it. So every
module-level string of ``graph_service.domain`` that writes a label not a marker, or leaves its label to
``.format``, is run by a block this gate reads, or says at its own definition why not: a comment line
``#: bare-write: <why>`` in the comment block directly above it. Anything else is an offence by module,
constant and label; so is a declaration with no reason, one on a constant a block runs, one on a constant
that writes nothing, and a bare ``.query`` of a constant some block also runs: the block's index is
only there if the block ran first, and the two import writers share one template. A labelled write spelled
anywhere but in a module-level string is named too: it has no definition to carry a declaration. Which
strings write is derived twice — by ``read_cypher`` from the imported values, and from the token stream
of the source — because an unread string is exactly what a walk over values would not notice.

WHAT IT REFUSES TO SKIP: a site it cannot read is named, not passed over — labels that are not
constants, a statement that is neither a constant nor a literal (an f-string in the call, a local
variable), a label the statement chooses at run time (``:$(label)``, ``apoc.merge.node``) or leaves to
``.format``, ``tx`` handed to something it cannot follow.

WHAT IT CANNOT SEE:
- a helper handed ``tx`` by one caller and the repository by another: its ``.query`` reads as run in a block;
- whether a declared reason is true: it reads that there is one;
- a labelled write spelled in a function whose first node has no label (``MERGE (a)-[:R]->(b:T)``): the
  token pattern looks at the node right after the keyword. In a module-level string ``read_cypher`` reads
  every node;
- a label set by ``SET n:Label``: the markers of ``graph_labels.MARKER_LABELS`` are set that way, they are
  not the write path's business, and this reader looks at patterns only. The one other such label today,
  ``KnowledgeReviewAcquittal`` (``curation_retirement.KEEP_ACQUITTALS_CYPHER``), is declared by its block;
- ``repository.py``, the primitive's own module: its generic writers (``batch_upsert``,
  ``batch_update_existing``, ``batch_create_edges``, the absent-nodes writer) take the label as a parameter
  and hand that one parameter to both the list and ``.format(label=label)``, so they agree by construction;
- any other module outside ``graph_service.domain``: none opens a transaction or spells a labelled write
  today, and ``test_no_call_escapes_the_reading`` and ``test_no_write_is_spelled_outside_the_domain`` fail
  by name the day one does;
- whether a statement inside an ``if`` runs at all: every ``tx.query`` of a block counts as written.
"""

from __future__ import annotations

import ast
import functools
import importlib
import importlib.util
import inspect
import io
import itertools
import pkgutil
import re
import sys
import tokenize
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, TypeGuard

import graph_service.domain as domain
import pytest
from ai_council_shared.graph_labels import MARKER_LABELS

_FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef

#: Comments and string literals, matched together so an apostrophe in a comment opens no string.
_NOT_CYPHER = re.compile(r"""//[^\n]*|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\"""")
#: The start of a writing clause; ``ON CREATE SET`` and ``CREATE INDEX`` are not followed by a pattern.
_WRITING_CLAUSE = re.compile(r"\b(?:CREATE|MERGE)\s*(?:\w+\s*=\s*)?(?=\()", re.IGNORECASE)
_RUN_TIME_WRITE = re.compile(r"\bapoc\.(?:create|merge)\.\w+", re.IGNORECASE)
_LABEL = re.compile(r"[:&|]\s*`?([A-Za-z_]\w*)`?")
#: A node pattern cut off right after its colon: ``MERGE (c:{label} {{fqn: 1}})``, a ``str.format`` template.
_LABEL_LEFT_TO_FORMAT = re.compile(r":\s*$")
#: A string piece that opens a labelled node pattern. Deliberately not ``_WRITING_CLAUSE``: the second
#: derivation of what writes shares no pattern with the first.
_WRITE_IN_A_STRING = re.compile(r"\b(?:CREATE|MERGE)\s*\(\s*\w*\s*:")
#: How a constant says it writes outside ``write_transaction``, in the comment block directly above it.
_DECLARATION = re.compile(r"^\s*#:\s*bare-write:(.*)$")


def _pattern_heads(text: str, start: int) -> list[str]:
    """The node patterns of the clause whose first ``(`` is at ``start``: what stands before each
    property map. The clause ends at the first word outside any bracket."""
    heads: list[str] = []
    nesting = 0
    head_from: int | None = None
    for at in range(start, len(text)):
        char = text[at]
        if nesting == 0 and char.isalpha():
            break
        if head_from is not None and char in "{)":
            heads.append(text[head_from:at])
            head_from = None
        if char in "([{":
            if nesting == 0 and char == "(":
                head_from = at + 1
            nesting += 1
        elif char in ")]}":
            nesting -= 1
    return heads


def read_cypher(cypher: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """The labels a statement writes through ``CREATE``/``MERGE`` — every label of every node pattern,
    markers left out — and what it writes that cannot be read off its text."""
    text = _NOT_CYPHER.sub("''", cypher)
    labels: set[str] = set()
    unread = [f"{m.group(0)} chooses its labels at run time" for m in _RUN_TIME_WRITE.finditer(text)]
    for clause in _WRITING_CLAUSE.finditer(text):
        for head in _pattern_heads(text, clause.end()):
            if "$" in head:
                unread.append(f"({head.strip()}) chooses its label at run time")
            elif _LABEL_LEFT_TO_FORMAT.search(head):
                unread.append(f"({head.strip()}) leaves its label to str.format")
            labels.update(_LABEL.findall(head))
    return frozenset(labels) - frozenset(MARKER_LABELS), tuple(unread)


@dataclass(frozen=True)
class Statement:
    """A statement as a block runs it: the expression, and where its names resolve."""

    expression: ast.expr
    module: ModuleType
    local_names: frozenset[str]
    owner: _FunctionNode | None = None


@dataclass(frozen=True)
class Verdict:
    """One block in one world: what it names, what it writes (label → statement), what it could not read,
    the text of every constant its statements name, and which expressions of the cached tree those are."""

    site: str
    world: str
    declared: frozenset[str]
    written: Mapping[str, str]
    unread: tuple[str, ...]
    runs: frozenset[str] = frozenset()
    ran_nodes: frozenset[int] = frozenset()

    def offences(self) -> list[str]:
        return [
            f"{self.site}{self.world}: writes {label} ({statement}), declares {sorted(self.declared)}"
            for label, statement in sorted(self.written.items()) if label not in self.declared
        ]


@functools.cache
def _tree(module: ModuleType) -> ast.Module:
    """The module's own file — read through the imported module, so a copy on PYTHONPATH is what is read."""
    source = inspect.getsourcefile(module)
    assert source, f"{module.__name__} has no source file"
    return ast.parse(Path(source).read_text(encoding="utf-8"))


def _resolve(expression: ast.expr, module: ModuleType) -> Any:  # noqa: ANN401 — any module attribute
    if isinstance(expression, ast.Name):
        return getattr(module, expression.id, None)
    if isinstance(expression, ast.Attribute):
        owner = _resolve(expression.value, module)
        return None if owner is None else getattr(owner, expression.attr, None)
    return None


def _local_names(owner: _FunctionNode | None) -> frozenset[str]:
    """Names a function binds itself: a local that shadows a constant must not read as the constant."""
    if owner is None:
        return frozenset()
    arguments = owner.args
    named = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    bound = {a.arg for a in named}
    bound.update(n.id for n in ast.walk(owner) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    return frozenset(bound)


def _read_text(
    expression: ast.expr, module: ModuleType, world: Mapping[str, bool], local_names: frozenset[str],
    owner: _FunctionNode | None = None,
) -> tuple[str, str | None]:
    """``(how the code names it, its text)`` in this world; the text is None when it cannot be read."""
    if isinstance(expression, ast.IfExp):
        chosen = expression.body if world[ast.unparse(expression.test)] else expression.orelse
        return _read_text(chosen, module, world, local_names, owner)
    if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
        return repr(expression.value)[:40], expression.value
    name = ast.unparse(expression)
    if isinstance(expression, ast.Call):
        return name, _read_format(expression, module, world, local_names, owner)
    if isinstance(expression, ast.Name) and expression.id in local_names:
        return name, None
    value = _resolve(expression, module)
    if value is None and isinstance(expression, ast.Name):
        value = _imported_inside(owner, expression.id)
    return name, value if isinstance(value, str) else None


def _read_format(
    call: ast.Call, module: ModuleType, world: Mapping[str, bool], local_names: frozenset[str],
    owner: _FunctionNode | None,
) -> str | None:
    """The text ``TEMPLATE.format(label=LABEL)`` makes, when the template and every value are constants."""
    if call.args or not isinstance(call.func, ast.Attribute) or call.func.attr != "format":
        return None
    template = _read_text(call.func.value, module, world, local_names, owner)[1]
    values: dict[str, str] = {}
    for keyword in call.keywords:
        value = _read_text(keyword.value, module, world, local_names, owner)[1]
        if keyword.arg is None or value is None:
            return None
        values[keyword.arg] = value
    try:
        return None if template is None else template.format(**values)
    except (KeyError, IndexError, ValueError):
        return None


def _is_write_transaction(node: ast.AST) -> TypeGuard[ast.Call]:
    return (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "write_transaction"
    )


def _forwards_its_labels(function: _FunctionNode, call: ast.Call) -> bool:
    """``write_transaction(*labels)`` where ``labels`` is the function's own ``*labels``."""
    vararg = function.args.vararg
    return (
        vararg is not None and len(call.args) == 1 and isinstance(call.args[0], ast.Starred)
        and isinstance(call.args[0].value, ast.Name) and call.args[0].value.id == vararg.arg
    )


def _module_level_function(target: Any) -> tuple[ModuleType, _FunctionNode] | None:  # noqa: ANN401
    """Where a resolved callable is defined, when that is the top level of a module."""
    function = inspect.unwrap(target) if callable(target) else None
    if not inspect.isfunction(function) or "." in function.__qualname__:
        return None
    home = sys.modules[function.__module__]
    for node in _tree(home).body:
        if isinstance(node, _FunctionNode) and node.name == function.__name__:
            return home, node
    return None


def _labels_of_opener(call: ast.Call, module: ModuleType) -> list[ast.expr] | None:
    """The labels of a call to a function that forwards ``*labels`` to ``write_transaction``."""
    found = _module_level_function(_resolve(call.func, module))
    if found is None:
        return None
    _, function = found
    for node in ast.walk(function):
        if _is_write_transaction(node) and _forwards_its_labels(function, node):
            return call.args[len(function.args.posonlyargs) + len(function.args.args):]
    return None


def _imported_inside(owner: _FunctionNode | None, name: str) -> Any:  # noqa: ANN401 — any attribute
    """A name a function imports itself — how two modules that import each other reach one another
    (``branches.sync_branches`` → ``anchors.reanchor_onto_merge_commit``)."""
    if owner is None:
        return None
    for node in ast.walk(owner):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                if (alias.asname or alias.name) == name:
                    return getattr(importlib.import_module(node.module), alias.name, None)
    return None


def _follow(
    call: ast.Call, position: int | str, module: ModuleType, owner: _FunctionNode | None, seen: frozenset[str],
) -> tuple[list[Statement], list[str]]:
    """The statements of a function ``tx`` is passed to."""
    target = _resolve(call.func, module)
    if target is None and isinstance(call.func, ast.Name):
        target = _imported_inside(owner, call.func.id)
    found = _module_level_function(target)
    if found is None:
        return [], [f"line {call.lineno}: tx goes to {ast.unparse(call.func)}, which this gate cannot follow"]
    home, function = found
    key = f"{home.__name__}.{function.name}"
    if key in seen:
        return [], []
    named = [a.arg for a in (*function.args.posonlyargs, *function.args.args)]
    if isinstance(position, str):
        parameter = position
    elif position < len(named):
        parameter = named[position]
    else:
        return [], [f"line {call.lineno}: tx goes to *args of {key}, which this gate cannot follow"]
    return _statements(function.body, parameter, home, function, seen | {key})


def _statements(
    body: list[ast.stmt], tx: str, module: ModuleType, owner: _FunctionNode | None, seen: frozenset[str],
) -> tuple[list[Statement], list[str]]:
    """Every statement run through ``tx`` in ``body``, and every use of ``tx`` that could not be read."""
    statements: list[Statement] = []
    unread: list[str] = []
    accounted: set[int] = set()
    local_names = _local_names(owner)

    def is_tx(node: ast.AST) -> bool:
        return isinstance(node, ast.Name) and node.id == tx

    for node in (n for stmt in body for n in ast.walk(stmt)):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and is_tx(node.func.value):
            accounted.add(id(node.func.value))
            if node.func.attr == "query" and node.args:
                statements.append(Statement(node.args[0], module, local_names, owner))
            else:
                unread.append(f"line {node.lineno}: tx.{node.func.attr}(...) is not a query this gate reads")
            continue
        passed: list[tuple[ast.expr, int | str]] = [(a, i) for i, a in enumerate(node.args)]
        passed += [(k.value, k.arg) for k in node.keywords if k.arg]
        for value, position in passed:
            if is_tx(value):
                accounted.add(id(value))
                inner, inner_unread = _follow(node, position, module, owner, seen)
                statements += inner
                unread += inner_unread
    for node in (n for stmt in body for n in ast.walk(stmt)):
        if is_tx(node) and id(node) not in accounted:
            unread.append(f"line {getattr(node, 'lineno', 0)}: tx is used in a way this gate cannot follow")
    return statements, unread


def _texts_named(statement: Statement) -> Iterator[str]:
    """The text of every constant a statement's expression names: both sides of a condition, the template
    of a ``.format``. By text, not by name: a constant imported under another name is still that statement."""
    for node in ast.walk(statement.expression):
        if isinstance(node, ast.Name) and node.id in statement.local_names:
            continue
        if isinstance(node, ast.Name | ast.Attribute):
            value = _resolve(node, statement.module)
            if value is None and isinstance(node, ast.Name):
                value = _imported_inside(statement.owner, node.id)
            if isinstance(value, str):
                yield value


def _tests_of(expressions: list[ast.expr]) -> list[str]:
    return sorted({ast.unparse(n.test) for e in expressions for n in ast.walk(e) if isinstance(n, ast.IfExp)})


def _judge_block(
    site: str, labels: list[ast.expr], tx: str | None, block: ast.AsyncWith, module: ModuleType,
    owner: _FunctionNode | None,
) -> Iterator[Verdict]:
    """The block in every world its conditions make."""
    statements, unread = _statements(block.body, tx, module, owner, frozenset()) if tx else ([], [])
    tests = _tests_of([*labels, *(s.expression for s in statements)])
    local_names = _local_names(owner)
    runs = frozenset(text for statement in statements for text in _texts_named(statement))
    ran_nodes = frozenset(id(statement.expression) for statement in statements)
    for values in itertools.product((True, False), repeat=len(tests)):
        world = dict(zip(tests, values, strict=True))
        declared: set[str] = set()
        problems = list(unread)
        for label in labels:
            name, text = _read_text(label, module, world, local_names)
            if text is None:
                problems.append(f"the label {name} is not a constant")
            else:
                declared.add(text)
        written: dict[str, str] = {}
        for statement in statements:
            name, text = _read_text(
                statement.expression, statement.module, world, statement.local_names, statement.owner,
            )
            if text is None:
                problems.append(f"the statement {name} is neither a constant nor a literal")
                continue
            found, run_time = read_cypher(text)
            written.update(dict.fromkeys(found, name))
            problems += [f"{name}: {reason}" for reason in run_time]
        shown = "".join(f" [{test}={value}]" for test, value in world.items())
        yield Verdict(site, shown, frozenset(declared), written, tuple(problems), runs, ran_nodes)


def _with_owner(node: ast.AST, owner: _FunctionNode | None = None) -> Iterator[tuple[_FunctionNode | None, ast.AST]]:
    for child in ast.iter_child_nodes(node):
        yield owner, child
        yield from _with_owner(child, child if isinstance(child, _FunctionNode) else owner)


def verdicts_of(module: ModuleType) -> list[Verdict]:
    """Every block of ``module`` that opens a write transaction, and every site that opens one otherwise."""
    return _read_module(module)[0]


def _read_module(module: ModuleType) -> tuple[list[Verdict], set[int]]:
    """The module's verdicts, and the line of every ``write_transaction`` call the reading accounted for."""
    verdicts: list[Verdict] = []
    accounted: set[int] = set()
    opened: set[int] = set()
    short = module.__name__.rsplit(".", 1)[-1]

    def site_of(owner: _FunctionNode | None, node: ast.AST) -> str:
        return f"{short}.{owner.name if owner else '<module>'}:{getattr(node, 'lineno', 0)}"

    for owner, node in _with_owner(_tree(module)):
        if not isinstance(node, ast.AsyncWith):
            continue
        for item in node.items:
            call = item.context_expr
            if not isinstance(call, ast.Call):
                continue
            if _is_write_transaction(call):
                opened.add(id(call))
                accounted.add(call.lineno)
                if owner is not None and _forwards_its_labels(owner, call):
                    continue
                labels: list[ast.expr] | None = call.args
            else:
                labels = _labels_of_opener(call, module)
            if labels is None:
                continue
            tx = item.optional_vars.id if isinstance(item.optional_vars, ast.Name) else None
            verdicts += _judge_block(site_of(owner, node), labels, tx, node, module, owner)
    for owner, node in _with_owner(_tree(module)):
        if _is_write_transaction(node) and id(node) not in opened:
            accounted.add(node.lineno)
            verdicts.append(Verdict(
                site_of(owner, node), "", frozenset(), {}, ("write_transaction is not opened by `async with`",),
            ))
    return verdicts, accounted


def _calls_by_tokens(source: str) -> set[int]:
    """The lines holding ``.write_transaction(`` — from the token stream, sharing nothing with the AST
    walk above: no node, no pattern, and comments and strings left out by the tokenizer itself."""
    tokens = [t for t in tokenize.generate_tokens(io.StringIO(source).readline) if t.type != tokenize.NL]
    return {
        name.start[0]
        for dot, name, opening in zip(tokens, tokens[1:], tokens[2:], strict=False)
        if dot.string == "." and name.string == "write_transaction" and opening.string == "("
    }


@dataclass(frozen=True)
class Constant:
    """A string a module defines at its top level, as the import left it, and where it is spelled."""

    module: ModuleType
    name: str
    text: str
    first_line: int
    last_line: int

    @property
    def named(self) -> str:
        return f"{self.module.__name__.rsplit('.', 1)[-1]}.{self.name}"


def _constants_of(module: ModuleType) -> list[Constant]:
    constants: list[Constant] = []
    for node in _tree(module).body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            value = getattr(module, target.id, None) if isinstance(target, ast.Name) else None
            if isinstance(target, ast.Name) and isinstance(value, str):
                constants.append(Constant(module, target.id, value, node.lineno, node.end_lineno or node.lineno))
    return constants


def _source_of(module: ModuleType) -> str:
    source = inspect.getsourcefile(module)
    assert source, f"{module.__name__} has no source file"
    return Path(source).read_text(encoding="utf-8")


def _declared_reason(constant: Constant) -> str | None:
    """What the comment block directly above a constant declares: None when it declares nothing."""
    lines = _source_of(constant.module).splitlines()
    at = constant.first_line - 2
    while at >= 0 and lines[at].lstrip().startswith("#"):
        found = _DECLARATION.match(lines[at])
        if found:
            return found.group(1).strip()
        at -= 1
    return None


def run_by_blocks(modules: list[ModuleType]) -> frozenset[str]:
    return frozenset(text for module in modules for verdict in verdicts_of(module) for text in verdict.runs)


def bare_writes_of(module: ModuleType, run: frozenset[str]) -> list[str]:
    """Every offence of the second subject in ``module``, by module, constant and label."""
    offences: list[str] = []
    for constant in _constants_of(module):
        labels, unread = read_cypher(constant.text)
        reason = _declared_reason(constant)
        if not labels and not unread:
            if reason is not None:
                offences.append(f"{constant.named}: declares a bare write and writes no labelled node")
        elif constant.text in run:
            if reason is not None:
                offences.append(f"{constant.named}: declares a bare write, and a write_transaction runs it")
        elif reason is None:
            what = ", ".join(sorted(labels)) or "; ".join(unread)
            offences.append(
                f"{constant.named}: writes {what} outside any write_transaction and declares no reason at its "
                "definition, so the label's fqn index is nobody's job",
            )
        elif not reason:
            offences.append(f"{constant.named}: declares a bare write and gives no reason")
    return offences


def run_bare_too(module: ModuleType, run: frozenset[str], ran_nodes: frozenset[int]) -> list[str]:
    """A ``.query`` outside any block of a statement some block runs: whichever writer comes first decides
    whether the label has its index. A constant no block runs is ``bare_writes_of``'s to judge."""
    offences: list[str] = []
    for owner, node in _with_owner(_tree(module)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "query"):
            continue
        if not node.args or id(node.args[0]) in ran_nodes:
            continue
        statement = Statement(node.args[0], module, _local_names(owner), owner)
        if any(text in run and any(read_cypher(text)) for text in _texts_named(statement)):
            where = f"{module.__name__.rsplit('.', 1)[-1]}.{owner.name if owner else '<module>'}:{node.lineno}"
            statement_name = ast.unparse(node.args[0])
            offences.append(f"{where}: runs {statement_name} outside the write_transaction that runs it elsewhere")
    return offences


def _writing_lines(source: str) -> set[int]:
    """The lines where a string piece opens a labelled node pattern — from the token stream, so comments
    are not read, and an f-string is read in its pieces. A string standing alone as a statement is a
    docstring, which may quote a statement without running it."""
    tokens = [
        t for t in tokenize.generate_tokens(io.StringIO(source).readline)
        if t.type not in (tokenize.NL, tokenize.COMMENT)
    ]
    outside_an_expression = (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
    lines: set[int] = set()
    for at, token in enumerate(tokens):
        if tokenize.tok_name[token.type] not in ("STRING", "FSTRING_MIDDLE"):
            continue
        before_is_clear = at == 0 or tokens[at - 1].type in outside_an_expression
        if token.type == tokenize.STRING and before_is_clear and tokens[at + 1].type == tokenize.NEWLINE:
            continue
        lines.update(
            token.start[0] + token.string.count("\n", 0, found.start())
            for found in _WRITE_IN_A_STRING.finditer(token.string)
        )
    return lines


def spelled_outside_a_constant(module: ModuleType) -> list[str]:
    """Where a labelled write is spelled in ``module`` anywhere but a module-level string."""
    covered = {
        line for constant in _constants_of(module)
        for line in range(constant.first_line, constant.last_line + 1)
    }
    short = module.__name__.rsplit(".", 1)[-1]
    return [f"{short}:{line}" for line in sorted(_writing_lines(_source_of(module)) - covered)]


#: Where the primitive lives: what its generic writers declare is their own ``label`` parameter.
_THE_PRIMITIVE_S_MODULE = "repository.py"
#: And the templates those writers fill with that one parameter.
_THE_PRIMITIVE_S_TEMPLATES = "queries"


def _domain_modules() -> list[ModuleType]:
    """Every module of the domain, its subpackages' included: a module moved into a package
    (``domain/knowledge/``) is still the domain."""
    return [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(domain.__path__, prefix=f"{domain.__name__}.")
    ]


def _toy(tmp_path: Path, name: str, source: str) -> ModuleType:
    path = tmp_path / f"{name}.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class TestTheProduct:
    def test_every_label_a_block_writes_is_declared_to_its_transaction(self) -> None:
        offences = [o for m in _domain_modules() for v in verdicts_of(m) for o in v.offences()]
        assert offences == [], (
            "a block writes a label its write_transaction does not name, so that label reaches Neo4j "
            "with no fqn index:\n" + "\n".join(offences)
        )

    def test_every_site_can_be_read(self) -> None:
        unread = sorted({
            f"{v.site}: {reason}" for m in _domain_modules() for v in verdicts_of(m) for reason in v.unread
        })
        assert unread == [], "the gate could not read these sites:\n" + "\n".join(unread)

    def test_no_call_escapes_the_reading(self) -> None:
        """Two derivations of one set: a floor would catch an empty walk and stay green on five sites
        of seven. Over the whole package, so a block opened outside ``graph_service.domain`` is named."""
        package = Path(inspect.getfile(domain)).parents[1]
        by_tokens = {
            (path.relative_to(package).as_posix(), line)
            for path in package.rglob("*.py") if path.name != _THE_PRIMITIVE_S_MODULE
            for line in _calls_by_tokens(path.read_text(encoding="utf-8"))
        }
        read = {
            (Path(inspect.getfile(module)).relative_to(package).as_posix(), line)
            for module in _domain_modules()
            for line in _read_module(module)[1]
        }
        assert by_tokens == read, f"not read: {sorted(by_tokens - read)}; not in the source: {sorted(read - by_tokens)}"
        assert len(read) >= 30, f"the walk found only {sorted(read)}"

    def test_the_gate_reads_what_a_known_site_writes(self) -> None:
        """A known answer: without it, a reader that finds nothing would pass every test above."""
        queue = importlib.import_module(f"{domain.__name__}.claim_review_queue")
        record = [v for v in verdicts_of(queue) if ".record_claim_review_outcomes:" in v.site]
        assert {v.world for v in record} == {" [probes=True]", " [probes=False]"}
        for verdict in record:
            assert "ClaimReviewComparison" in verdict.written
            assert "ClaimReviewHold" in verdict.written
        calibration = importlib.import_module(f"{domain.__name__}.claim_review_calibration")
        assert any("KnowledgeReviewCalibration" in v.written for v in verdicts_of(calibration))
        branches = importlib.import_module(f"{domain.__name__}.branches")
        assert any("Branch" in v.declared for v in verdicts_of(branches)), (
            "the blocks opened through _writing_branch_graph are not read"
        )

    def test_every_constant_that_writes_runs_in_a_block_or_says_why_not(self) -> None:
        modules = _domain_modules()
        run = run_by_blocks(modules)
        offences = [o for m in modules for o in bare_writes_of(m, run)]
        assert offences == [], (
            "a statement writes a label outside write_transaction, so nothing puts idx_fqn_<label> in "
            "place and its MERGE scans the label. Run it in a block naming the label, or say why not with "
            "`#: bare-write: <why>` directly above the constant:\n" + "\n".join(offences)
        )

    def test_no_statement_a_block_runs_is_also_run_bare(self) -> None:
        modules = _domain_modules()
        verdicts = [verdict for module in modules for verdict in verdicts_of(module)]
        run = frozenset(text for verdict in verdicts for text in verdict.runs)
        ran_nodes = frozenset(node for verdict in verdicts for node in verdict.ran_nodes)
        assert ran_nodes, "the blocks read run nothing"
        offences = [o for module in modules for o in run_bare_too(module, run, ran_nodes)]
        assert offences == [], "\n".join(offences)

    def test_no_write_is_spelled_outside_a_constant(self) -> None:
        spelled = [where for m in _domain_modules() for where in spelled_outside_a_constant(m)]
        assert spelled == [], (
            "a labelled write spelled inside a function has no definition to carry a declaration, and "
            "the second subject cannot read it. Make it a module-level constant:\n" + "\n".join(spelled)
        )

    def test_no_write_is_spelled_outside_the_domain(self) -> None:
        """The other half of the population: the walks above read ``graph_service.domain`` only."""
        package = Path(inspect.getfile(domain)).parents[1]
        domain_dir = Path(inspect.getfile(domain)).parent
        strays = {
            path.relative_to(package).as_posix(): sorted(_writing_lines(path.read_text(encoding="utf-8")))
            for path in package.rglob("*.py")
            if domain_dir not in path.parents
            and path.name != _THE_PRIMITIVE_S_MODULE
            and path.parent.name != _THE_PRIMITIVE_S_TEMPLATES
        }
        assert {path: lines for path, lines in strays.items() if lines} == {}
        assert len(strays) >= 5, f"the walk over the package found only {sorted(strays)}"

    def test_the_second_subject_reads_what_known_constants_write(self) -> None:
        """A known answer: a walk that finds nothing would pass every test above."""
        population = {
            constant.named: read_cypher(constant.text)
            for module in _domain_modules() for constant in _constants_of(module)
        }
        for constant, label in {
            "branches.PLACE_OVERLAY_DEMAND": "OverlayDemand",
            "conventions._SEED_CONVENTION_CYPHER": "Convention",
            "decision_options.WRITE_RATIONALE_CYPHER": "Option",
            "claims.WRITE_CLAIM_CYPHER": "KnowledgeClaim",
        }.items():
            assert label in population[constant][0], constant
        assert population["conventions._IMPORT_NODE_CYPHER"][1], "the import template's label reads as no label"
        writing = [name for name, (labels, unread) in population.items() if labels or unread]
        assert len(writing) >= 15, f"the walk found only {writing}"


@pytest.mark.parametrize(("cypher", "labels"), [
    ("CREATE (r:A:B:C {fqn: 1})", {"A", "B", "C"}),
    ("CREATE (n:A&B)", {"A", "B"}),
    ("MERGE (a)-[:R]->(b:T {x: 1})", {"T"}),
    ("MATCH (x:M) MERGE (y:N) ON CREATE SET y.a = 1 ON MATCH SET y.b = 2 RETURN y", {"N"}),
    ("CREATE (a:A), (b:B)", {"A", "B"}),
    ("MERGE p = (a:A)-[:R {w: 1}]->(b)", {"A"}),
    ("UNWIND $r AS row CALL (row) { MERGE (s:Sub {fqn: row.fqn}) } RETURN 1", {"Sub"}),
    ("CREATE (c:C {a: coalesce(x, 'y'), b: {d: toString(z)}})", {"C"}),
    ("CREATE (c:C {at: $now}) SET c.x = 1 WITH c MATCH (z:Z) RETURN z", {"C"}),
    ("CREATE (c:Entity:BaseEntity:Real)", {"Real"}),
    ("CREATE (c:Entity)", set()),
    ("// CREATE (x:Comment) it's a comment\nRETURN 'CREATE (y:Str)'", set()),
    ("MATCH (r:Read {fqn: 1}) SET r.at = 2 RETURN r", set()),
    ("CREATE INDEX idx IF NOT EXISTS FOR (n:Indexed) ON (n.fqn)", set()),
    ("CREATE (r)-[:COMPARED]->(c)", set()),
])
def test_a_statement_is_read_for_every_label_it_writes(cypher: str, labels: set[str]) -> None:
    found, unread = read_cypher(cypher)
    assert found == labels
    assert unread == ()


@pytest.mark.parametrize("cypher", [
    "CREATE (n:$(row.label) {fqn: 1})",
    "MERGE (n:$label)",
    "CALL apoc.merge.node([$label], {fqn: 1}) YIELD node RETURN node",
    "CALL apoc.create.node([$label], {}) YIELD node RETURN node",
    "MERGE (c:{label} {{fqn: 1}})",
])
def test_a_label_chosen_at_run_time_is_named_not_passed_over(cypher: str) -> None:
    assert read_cypher(cypher)[1] != ()


class TestOnAModuleWhoseAnswerIsKnown:
    """The gate on code written for it: each case is an offence or an unread site nobody typed into a list."""

    HEADER = (
        'A_LABEL = "ToyA"\nB_LABEL = "ToyB"\n'
        'WRITES_A = "MERGE (a:ToyA {fqn: 1})"\nWRITES_B = "CREATE (b:ToyB {fqn: 1})"\n'
        'WRITES_BOTH = "CREATE (r:ToyA:ToyB {fqn: 1})"\n'
    )

    def _verdicts(self, tmp_path: Path, name: str, body: str) -> list[Verdict]:
        return verdicts_of(_toy(tmp_path, name, self.HEADER + body))

    def test_two_written_and_one_declared_is_an_offence_naming_the_other(self, tmp_path: Path) -> None:
        verdicts = self._verdicts(tmp_path, "toy_two", (
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await tx.query(WRITES_A)\n"
            "        await tx.query(WRITES_B)\n"
        ))
        offences = [o for v in verdicts for o in v.offences()]
        assert len(offences) == 1
        assert "toy_two.writer:" in offences[0]
        assert "ToyB" in offences[0]
        assert "WRITES_B" in offences[0]

    def test_every_label_of_one_pattern_is_judged(self, tmp_path: Path) -> None:
        verdicts = self._verdicts(tmp_path, "toy_pattern", (
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await tx.query(WRITES_BOTH)\n"
        ))
        assert [o for v in verdicts for o in v.offences() if "ToyB" in o]

    def test_a_block_that_declares_what_it_writes_passes(self, tmp_path: Path) -> None:
        verdicts = self._verdicts(tmp_path, "toy_good", (
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL, B_LABEL) as tx:\n"
            "        await tx.query(WRITES_BOTH)\n"
        ))
        assert verdicts
        assert [o for v in verdicts for o in v.offences()] == []
        assert [r for v in verdicts for r in v.unread] == []

    def test_an_imported_constant_is_read_through_the_module_not_by_its_name(self, tmp_path: Path) -> None:
        _toy(tmp_path, "toy_constants", 'LABEL = "ToyA"\nWRITE = "CREATE (a:ToyImported)"\n')
        verdicts = verdicts_of(_toy(tmp_path, "toy_importer", (
            "from toy_constants import LABEL as ANOTHER_NAME, WRITE as OTHER\n"
            "async def writer(repo):\n"
            "    async with repo.write_transaction(ANOTHER_NAME) as tx:\n"
            "        await tx.query(OTHER)\n"
        )))
        assert [o for v in verdicts for o in v.offences() if "ToyImported" in o]

    def test_the_two_sides_of_one_condition_are_read_together(self, tmp_path: Path) -> None:
        together = self._verdicts(tmp_path, "toy_world_good", (
            "async def writer(repo, probes):\n"
            "    async with repo.write_transaction(A_LABEL if probes else B_LABEL) as tx:\n"
            "        await tx.query(WRITES_A if probes else WRITES_B)\n"
        ))
        assert len(together) == 2
        assert [o for v in together for o in v.offences()] == []
        crossed = self._verdicts(tmp_path, "toy_world_bad", (
            "async def writer(repo, probes):\n"
            "    async with repo.write_transaction(A_LABEL if probes else B_LABEL) as tx:\n"
            "        await tx.query(WRITES_B if probes else WRITES_A)\n"
        ))
        assert len([o for v in crossed for o in v.offences()]) == 2

    @pytest.mark.parametrize(("name", "statement", "world"), [
        ("toy_world_else", "WRITES_A if probes else WRITES_B", "[probes=False]"),
        ("toy_world_then", "WRITES_B if probes else WRITES_A", "[probes=True]"),
    ])
    def test_an_offence_on_one_side_of_a_condition_is_named_on_that_side(
        self, tmp_path: Path, name: str, statement: str, world: str,
    ) -> None:
        verdicts = self._verdicts(tmp_path, name, (
            "async def writer(repo, probes):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            f"        await tx.query({statement})\n"
        ))
        offences = [o for v in verdicts for o in v.offences()]
        assert len(offences) == 1
        assert world in offences[0]
        assert "ToyB" in offences[0]

    def test_a_helper_handed_the_transaction_is_followed(self, tmp_path: Path) -> None:
        verdicts = self._verdicts(tmp_path, "toy_helper", (
            "async def helper(transaction, *, other):\n"
            "    await transaction.query(WRITES_B)\n"
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await helper(tx, other=1)\n"
        ))
        assert [o for v in verdicts for o in v.offences() if "ToyB" in o]

    def test_a_helper_imported_inside_the_function_is_followed(self, tmp_path: Path) -> None:
        _toy(tmp_path, "toy_far", (
            'FAR = "CREATE (f:ToyFar)"\n'
            "async def far(store, *, other):\n"
            "    await store.query(FAR)\n"
        ))
        verdicts = self._verdicts(tmp_path, "toy_near", (
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        from toy_far import far\n"
            "        await far(tx, other=1)\n"
        ))
        assert [r for v in verdicts for r in v.unread] == []
        assert [o for v in verdicts for o in v.offences() if "ToyFar" in o]

    def test_a_function_that_forwards_its_labels_opens_the_block_at_its_caller(self, tmp_path: Path) -> None:
        verdicts = self._verdicts(tmp_path, "toy_opener", (
            "from contextlib import asynccontextmanager\n"
            "@asynccontextmanager\n"
            "async def opening(store, project, *labels):\n"
            "    async with store.write_transaction(*labels) as tx:\n"
            "        yield tx\n"
            "async def writer(store):\n"
            "    async with opening(store, 'p', A_LABEL) as tx:\n"
            "        await tx.query(WRITES_A)\n"
            "        await tx.query(WRITES_B)\n"
        ))
        assert [v.declared for v in verdicts] == [frozenset({"ToyA"})]
        assert [o for v in verdicts for o in v.offences() if "ToyB" in o]

    @pytest.mark.parametrize(("name", "body", "named"), [
        ("toy_unread_param", (
            "async def writer(repo, label):\n"
            "    async with repo.write_transaction(label) as tx:\n"
            "        await tx.query(WRITES_A)\n"
        ), "the label label"),
        ("toy_unread_fstring", (
            "async def writer(repo, kind):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            '        await tx.query(f"CREATE (n:{kind})")\n'
        ), "neither a constant nor a literal"),
        ("toy_unread_local", (
            "async def writer(repo):\n"
            "    WRITES_A = 'CREATE (x:Local)'\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await tx.query(WRITES_A)\n"
        ), "neither a constant nor a literal"),
        ("toy_unread_dynamic", (
            'DYNAMIC = "CREATE (n:$(row.label))"\n'
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await tx.query(DYNAMIC)\n"
        ), "chooses its label at run time"),
        ("toy_unread_star", (
            "async def writer(repo, labels):\n"
            "    async with repo.write_transaction(*labels) as tx:\n"
            "        await tx.query(WRITES_A)\n"
        ), "is not a constant"),
        ("toy_unread_alias", (
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        other = tx\n"
            "        await other.query(WRITES_B)\n"
        ), "cannot follow"),
        ("toy_unread_callback", (
            "async def writer(repo, callback):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await callback(tx)\n"
        ), "cannot follow"),
        ("toy_unread_method", (
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await tx.run(WRITES_B)\n"
        ), "not a query"),
        ("toy_unread_not_with", (
            "async def writer(repo):\n"
            "    held = repo.write_transaction(A_LABEL)\n"
            "    async with held as tx:\n"
            "        await tx.query(WRITES_B)\n"
        ), "not opened by `async with`"),
    ])
    def test_a_site_the_gate_cannot_read_is_named(
        self, tmp_path: Path, name: str, body: str, named: str,
    ) -> None:
        verdicts = self._verdicts(tmp_path, name, body)
        reasons = [r for v in verdicts for r in v.unread]
        assert [r for r in reasons if named in r], reasons

    @pytest.mark.parametrize(("name", "statement"), [
        ("toy_format_literal", 'TEMPLATE.format(label="ToyB")'),
        ("toy_format_constant", "TEMPLATE.format(label=B_LABEL)"),
    ])
    def test_a_template_formatted_in_the_call_is_judged_as_the_text_it_makes(
        self, tmp_path: Path, name: str, statement: str,
    ) -> None:
        verdicts = self._verdicts(tmp_path, name, (
            'TEMPLATE = "MERGE (c:{label} {{fqn: 1}})"\n'
            "async def writer(repo):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            f"        await tx.query({statement})\n"
        ))
        assert [r for v in verdicts for r in v.unread] == []
        assert [o for v in verdicts for o in v.offences() if "ToyB" in o]

    def test_a_template_imported_inside_the_function_is_read(self, tmp_path: Path) -> None:
        _toy(tmp_path, "toy_template_home", 'TEMPLATE = "MERGE (c:{label} {{fqn: 1}})"\n')
        verdicts = self._verdicts(tmp_path, "toy_template_user", (
            "async def writer(repo):\n"
            "    from toy_template_home import TEMPLATE\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            '        await tx.query(TEMPLATE.format(label="ToyA"))\n'
        ))
        assert [r for v in verdicts for r in v.unread] == []
        assert [o for v in verdicts for o in v.offences()] == []
        assert any("ToyA" in v.written for v in verdicts)

    def test_a_template_formatted_with_what_the_gate_cannot_read_is_named(self, tmp_path: Path) -> None:
        verdicts = self._verdicts(tmp_path, "toy_format_param", (
            'TEMPLATE = "MERGE (c:{label} {{fqn: 1}})"\n'
            "async def writer(repo, kind):\n"
            "    async with repo.write_transaction(A_LABEL) as tx:\n"
            "        await tx.query(TEMPLATE.format(label=kind))\n"
        ))
        assert [r for v in verdicts for r in v.unread if "neither a constant nor a literal" in r]


class TestAWriteOutsideAnyBlockOnAModuleWhoseAnswerIsKnown:
    """The second subject on code written for it (KR-29): each case is an answer nobody typed into a list."""

    QUERY = "async def writer(repo):\n    await repo.query(BARE)\n"

    def _offences(self, tmp_path: Path, name: str, source: str) -> list[str]:
        module = _toy(tmp_path, name, source)
        return bare_writes_of(module, run_by_blocks([module]))

    def test_a_bare_constant_is_an_offence_by_module_constant_and_label(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_bare", 'BARE = "MERGE (x:Toy {fqn: 1})"\n' + self.QUERY)
        assert len(offences) == 1
        assert "toy_bare.BARE" in offences[0]
        assert "Toy" in offences[0]

    def test_a_declared_reason_clears_it(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_declared", (
            "#: Some other note about the constant.\n"
            "#: bare-write: no fqn, looked up by name, a handful of nodes.\n"
            "#: One more line of the same block.\n"
            'BARE = "MERGE (x:Toy {name: 1})"\n' + self.QUERY
        ))
        assert offences == []

    def test_a_declaration_with_no_reason_is_an_offence(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_no_reason", (
            "#: bare-write:   \n"
            'BARE = "MERGE (x:Toy {name: 1})"\n' + self.QUERY
        ))
        assert len(offences) == 1
        assert "gives no reason" in offences[0]

    def test_a_declaration_not_directly_above_is_no_declaration(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_apart", (
            "#: bare-write: this is about something else.\n"
            "\n"
            'BARE = "MERGE (x:Toy {name: 1})"\n' + self.QUERY
        ))
        assert len(offences) == 1
        assert "declares no reason" in offences[0]

    def test_a_constant_a_block_runs_needs_no_declaration(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_run", (
            'RUN = "MERGE (x:Toy {fqn: 1})"\n'
            "async def writer(repo):\n"
            '    async with repo.write_transaction("Toy") as tx:\n'
            "        await tx.query(RUN)\n"
        ))
        assert offences == []

    def test_a_declaration_on_a_constant_a_block_runs_is_an_offence(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_stale", (
            "#: bare-write: it used to be.\n"
            'RUN = "MERGE (x:Toy {fqn: 1})"\n'
            "async def writer(repo):\n"
            '    async with repo.write_transaction("Toy") as tx:\n'
            "        await tx.query(RUN)\n"
        ))
        assert len(offences) == 1
        assert "a write_transaction runs it" in offences[0]

    def test_a_declaration_on_a_constant_that_writes_nothing_is_an_offence(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_reader", (
            "#: bare-write: nothing to say.\n"
            'READER = "MATCH (x:Toy) RETURN x"\n'
        ))
        assert len(offences) == 1
        assert "writes no labelled node" in offences[0]

    def test_a_template_no_block_runs_is_an_offence(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_template", (
            'TEMPLATE = "MERGE (c:{label} {{fqn: 1}})"\n'
            "async def writer(repo):\n"
            '    await repo.query(TEMPLATE.format(label="Toy"))\n'
        ))
        assert len(offences) == 1
        assert "toy_template.TEMPLATE" in offences[0]
        assert "str.format" in offences[0]

    def test_a_template_a_block_formats_counts_as_run(self, tmp_path: Path) -> None:
        offences = self._offences(tmp_path, "toy_template_run", (
            'TEMPLATE = "MERGE (c:{label} {{fqn: 1}})"\n'
            "async def writer(repo):\n"
            '    async with repo.write_transaction("Toy") as tx:\n'
            '        await tx.query(TEMPLATE.format(label="Toy"))\n'
        ))
        assert offences == []

    def _run_bare_too(self, tmp_path: Path, name: str, source: str) -> list[str]:
        module = _toy(tmp_path, name, source)
        verdicts = verdicts_of(module)
        return run_bare_too(
            module,
            frozenset(text for verdict in verdicts for text in verdict.runs),
            frozenset(node for verdict in verdicts for node in verdict.ran_nodes),
        )

    def test_a_statement_a_block_runs_and_a_bare_query_too_is_named_by_its_site(self, tmp_path: Path) -> None:
        offences = self._run_bare_too(tmp_path, "toy_both", (
            'TEMPLATE = "MERGE (c:{label} {{fqn: 1}})"\n'
            "async def inside(repo):\n"
            '    async with repo.write_transaction("Toy") as tx:\n'
            '        await tx.query(TEMPLATE.format(label="Toy"))\n'
            "async def beside(repo):\n"
            '    await repo.query(TEMPLATE.format(label="Other"))\n'
        ))
        assert len(offences) == 1
        assert "toy_both.beside:6" in offences[0]

    def test_a_helper_handed_the_transaction_is_not_a_bare_query(self, tmp_path: Path) -> None:
        offences = self._run_bare_too(tmp_path, "toy_handed", (
            'RUN = "MERGE (x:Toy {fqn: 1})"\n'
            "async def helper(runner):\n"
            "    await runner.query(RUN)\n"
            "async def writer(repo):\n"
            '    async with repo.write_transaction("Toy") as tx:\n'
            "        await helper(tx)\n"
        ))
        assert offences == []

    def test_a_bare_query_of_a_reader_a_block_also_runs_is_nobody_s_business(self, tmp_path: Path) -> None:
        offences = self._run_bare_too(tmp_path, "toy_reader_both", (
            'READ = "MATCH (x:Toy) RETURN x"\n'
            "async def inside(repo):\n"
            '    async with repo.write_transaction("Toy") as tx:\n'
            "        await tx.query(READ)\n"
            "async def beside(repo):\n"
            "    await repo.query(READ)\n"
        ))
        assert offences == []

    def test_an_imported_constant_is_judged_where_it_is_defined(self, tmp_path: Path) -> None:
        home = _toy(tmp_path, "toy_home", 'WRITE = "MERGE (x:Toy {fqn: 1})"\n')
        user = _toy(tmp_path, "toy_user", (
            "from toy_home import WRITE as OTHER\n"
            "async def writer(repo):\n"
            '    async with repo.write_transaction("Toy") as tx:\n'
            "        await tx.query(OTHER)\n"
        ))
        assert bare_writes_of(home, run_by_blocks([home, user])) == []
        assert bare_writes_of(user, run_by_blocks([home, user])) == []

    @pytest.mark.parametrize(("name", "body", "expected"), [
        ("toy_inline_plain", 'async def f(repo):\n    await repo.query("MERGE (x:Toy {fqn: 1})")\n', [2]),
        ("toy_inline_fstring", (
            'L = "Toy"\nasync def f(repo):\n    await repo.query(f"MERGE (x:{L} {{name: 1}}) RETURN x")\n'
        ), [3]),
        ("toy_inline_second_line", (
            'async def f(repo):\n    await repo.query("""\nMATCH (a)\nCREATE (x:Toy)\n""")\n'
        ), [4]),
        ("toy_docstring", 'async def f(repo):\n    """The MERGE (x:Toy) of the past."""\n', []),
        ("toy_module_docstring", '"""The MERGE (x:Toy) of the past."""\n', []),
        ("toy_comment", 'async def f(repo):\n    # MERGE (x:Toy)\n    return 1\n', []),
        ("toy_constant", 'WRITE = "MERGE (x:Toy {fqn: 1})"\n', []),
        ("toy_relation_only", 'async def f(repo):\n    await repo.query("MERGE (a)-[:R]->(b)")\n', []),
    ])
    def test_a_write_spelled_outside_a_constant_is_named_by_its_line(
        self, tmp_path: Path, name: str, body: str, expected: list[int],
    ) -> None:
        assert spelled_outside_a_constant(_toy(tmp_path, name, body)) == [f"{name}:{line}" for line in expected]
