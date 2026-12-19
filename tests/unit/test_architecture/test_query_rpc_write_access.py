"""The generic ``Query`` RPC's write access is declared, and the declaration is checked.

Audit AF-241: any holder of a graph-service channel could send ``DETACH DELETE``
through ``Query``. There is no caller identity on these channels — no mTLS, no
metadata, no interceptor — so "fewer callers" cannot be an authorisation rule
here. What it CAN be is this: reading is the default, writing is a declaration in
the request, and Neo4j itself refuses a write from a query that did not declare
one (``repository.query_readonly`` runs it in a READ transaction).

This gate is the build-time half. It asks two INDEPENDENT questions of every call
site and requires the answers to agree:

    declaration   does the site pass ``write=True``?
    query         does its Cypher contain a write clause?

They are independent because one reads Python and the other reads Cypher, and a
disagreement is a defect either way round: a writer that forgot to declare (it
would fail at run time, and this names it at build time instead), or a reader
that declared write access it does not need.

The population is DERIVED by walking the AST, not listed — a list would be
correct until the next call site is added.
"""

from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path
from types import ModuleType

import pytest

_ROOT = Path(__file__).resolve().parents[3]

# Services whose call sites may declare write access. This IS a hand-written set,
# and it is load-bearing for nothing: the gate below decides what a site NEEDS
# from the Cypher. The set exists so that a NEW service starting to write through
# the generic RPC has to say so here, in a diff a reviewer sees.
#
# review-service writes three statements this way, none of which a typed RPC
# carries: retiring the model findings no current verdict stands behind
# (`RETIRE_SUPERSEDED_FINDINGS`, ADR-156 — a conditional delete over its own
# overlay), and writing and removing a person's "not an issue" mark
# (`DISMISS_FINDING` / `RESTORE_FINDING`, ADR-162 — a check-and-write that must be
# one statement). It was writing here since ADR-156 without being named, and this
# gate was red for it until ADR-162 added the entry.
_MAY_WRITE = {"analysis-worker", "review-service"}

# Cypher's writing clauses. The look-behind excludes `x.set` and `$set`, which
# also — and this was a defect, found by a peer executing this predicate rather
# than reading it — excluded everything written with a dot: `apoc.create.node`,
# `apoc.merge.node`, `db.createIndex`. Hence the CALL rule below; this pattern is
# now only about bare clauses.
_WRITE_CLAUSE = re.compile(
    r"(?<![\w$.])(CREATE|MERGE|DELETE|SET|REMOVE|DROP|FOREACH)(?![\w$])", re.IGNORECASE,
)

# A `CALL` of a stored PROCEDURE counts as writing unless the procedure is known
# to be read-only. Inverted on purpose: unknown is not safe. `apoc.refactor.
# rename.label` writes and contains none of the clause words above, so no
# enumeration of write procedures could ever be complete — while the set of
# read-only ones a caller actually uses is small, visible, and refuses to grow
# silently.
#
# This repository already answered this question once, in another place:
# `claude_bridge/chat_permission.py` denies CALL wholesale because "apoc.*
# procedures can write / reach the network". A gate contradicting a decision
# already taken in the same tree is worse than one that is merely incomplete.
#
# Empty today, and that is measured, not assumed: no Cypher reaching this RPC
# calls a procedure at all. Adding a name here means asserting the VENDOR
# guarantees it cannot write.
_READ_ONLY_PROCEDURES: frozenset[str] = frozenset()

# `CALL {` opens a subquery, not a procedure — its body is ordinary Cypher and is
# already read by the clause pattern above. Only a name is a procedure.
_CALL_PROCEDURE = re.compile(r"(?<![\w$.])CALL\s+([A-Za-z_][\w.]*)", re.IGNORECASE)


def _strip_prose(cypher: str) -> str:
    """Cypher without its comments.

    Not decoration. The first version of this walk read the comments too and
    reported a pure ``RETURN`` query as a writer, because a comment beside it
    said "the label **set** arrives as a parameter". A text instrument reading
    prose ABOUT the code is the defect class this whole audit item lives in.
    """
    return "\n".join(line.split("//")[0] for line in cypher.splitlines())


class _Site:
    def __init__(
        self, path: Path, lineno: int, declares_write: bool, cypher: str | None,
        *, supplied: frozenset[str] | None = None, sent: str | None = None,
    ) -> None:
        self.path, self.lineno = path, lineno
        self.declares_write = declares_write
        self.cypher = cypher
        #: The keys of the site's `parameters=` dict literal; None when it is not one.
        self.supplied = supplied
        #: The Cypher as the server receives it, interpolations included, when the site names a
        #: module constant; else the statically read text.
        self.sent = sent if sent is not None else cypher

    @property
    def service(self) -> str:
        rel = self.path.relative_to(_ROOT).parts
        return rel[1] if rel[0] == "services" else rel[0]

    @property
    def cypher_writes(self) -> bool | None:
        if self.cypher is None:
            return None
        body = _strip_prose(self.cypher)
        if _WRITE_CLAUSE.search(body):
            return True
        return any(m.group(1).lower() not in _READ_ONLY_PROCEDURES
                   for m in _CALL_PROCEDURE.finditer(body))

    def __repr__(self) -> str:
        where = self.path.relative_to(_ROOT) if self.path.is_relative_to(_ROOT) else self.path
        return f"{where}:{self.lineno}"


def _supplied_keys(node: ast.expr | None) -> frozenset[str] | None:
    """The parameter names a site sends, read off its `parameters=` dict literal."""
    if node is None:
        return frozenset()
    if isinstance(node, ast.Dict) and all(
        isinstance(key, ast.Constant) and isinstance(key.value, str) for key in node.keys
    ):
        return frozenset(
            key.value for key in node.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        )
    return None


def _module_of(path: Path) -> ModuleType | None:
    """The imported module a service source file is, or None when it is not under a `src`."""
    parts = path.with_suffix("").parts
    if "src" not in parts:
        return None
    return importlib.import_module(".".join(parts[parts.index("src") + 1:]))


def _module_level_names(tree: ast.Module) -> set[str]:
    """Names a module assigns at its top level — the only names its imported object answers for."""
    names: set[str] = set()
    for statement in tree.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else (
            [statement.target] if isinstance(statement, ast.AnnAssign) else []
        )
        names.update(target.id for target in targets if isinstance(target, ast.Name))
    return names


def _sent_text(node: ast.expr, top_level: set[str], module: ModuleType | None) -> str | None:
    """The whole text of a module constant the site names, interpolations included.

    The static reader keeps only an f-string's literal parts, which is enough to see a clause and
    not enough to see a parameter: `project_scope_match(...)` interpolates `$pid`.
    """
    if module is None or not isinstance(node, ast.Name) or node.id not in top_level:
        return None
    value = getattr(module, node.id, None)
    return value if isinstance(value, str) else None


def _resolve(node: ast.expr, module_consts: dict[str, str], local: dict[str, str]) -> str | None:
    """The Cypher text behind an argument, when it can be read statically.

    Handles the three spellings this repository uses: a literal, a name bound to
    a literal (module constant or local), and an f-string (its literal parts —
    enough to see a clause, since no clause is interpolated).
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return local.get(node.id) or module_consts.get(node.id)
    if isinstance(node, ast.JoinedStr):
        # The interpolated parts are DROPPED, and that is a decision, not an
        # oversight: what gets interpolated into the Cypher here is a label or an
        # fqn list, never a clause, so the literal halves carry every CREATE /
        # DELETE / SET this walk is looking for. If a call site ever interpolates
        # a clause, this returns a query that reads as harmless — so the runtime
        # READ transaction, which cannot be fooled this way, is the half that has
        # to hold. Said here rather than only in the module docstring, because a
        # silent drop is exactly what this gate exists to catch elsewhere.
        return "".join(part.value for part in node.values
                       if isinstance(part, ast.Constant) and isinstance(part.value, str))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve(node.left, module_consts, local)
        right = _resolve(node.right, module_consts, local)
        return None if left is None or right is None else left + right
    return None


def _string_bindings(scope: ast.AST) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in ast.walk(scope):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        text = _resolve(node.value, {}, out)
        if text is not None:
            out[target.id] = text
    return out


def _sites_in(path: Path, source: str, module: ModuleType | None) -> list[_Site]:
    """Every `QueryRequest(...)` in one source file, with what each sends."""
    sites: list[_Site] = []
    tree = ast.parse(source)
    module_consts = _string_bindings(tree)
    top_level = _module_level_names(tree)
    scopes = [tree, *[n for n in ast.walk(tree)
                      if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]]
    for scope in scopes:
        local = _string_bindings(scope)
        for node in ast.walk(scope):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "QueryRequest"):
                continue
            if any(s.lineno == node.lineno for s in sites):
                continue
            kwargs = {k.arg: k.value for k in node.keywords}
            write = kwargs.get("write")
            declares = isinstance(write, ast.Constant) and write.value is True
            cypher_node = kwargs.get("cypher")
            cypher = _resolve(cypher_node, module_consts, local) if cypher_node is not None else None
            sent = _sent_text(cypher_node, top_level, module) if cypher_node is not None else None
            # A module constant whose value is assembled from helpers (project_scope_match,
            # governed_exclusion, …) cannot be read statically; the imported module's own value is
            # the text the server receives, so the gate reads that instead of calling it unread.
            cypher = cypher if cypher is not None else sent
            sites.append(_Site(
                path, node.lineno, declares, cypher,
                supplied=_supplied_keys(kwargs.get("parameters")), sent=sent,
            ))
    return sites


def _call_sites() -> list[_Site]:
    sites: list[_Site] = []
    for path in sorted((_ROOT / "services").glob("*/src/**/*.py")):
        source = path.read_text()
        if "QueryRequest(" not in source:
            continue
        sites += _sites_in(path, source, _module_of(path))
    return sites


@pytest.fixture(scope="module")
def sites() -> list[_Site]:
    found = _call_sites()
    # A walk that found nothing passes every assertion below. The floor is set
    # under the count measured when this gate was written (39) with room for the
    # surface to shrink, not at it.
    assert len(found) >= 25, (
        f"only {len(found)} QueryRequest call sites found — the walk is broken, "
        f"not the code"
    )
    return found


class TestWriteAccessIsDeclaredAndNeeded:
    def test_only_declared_services_write_through_the_generic_rpc(
        self, sites: list[_Site],
    ) -> None:
        writers = {s.service for s in sites if s.declares_write}
        assert writers <= _MAY_WRITE, (
            f"{sorted(writers - _MAY_WRITE)} declare write access on the generic Query "
            f"RPC. Writing there is meant to be the narrow case; if this service really "
            f"needs it, add it to _MAY_WRITE with a reason"
        )

    def test_every_writing_query_declares_that_it_writes(self, sites: list[_Site]) -> None:
        undeclared = [s for s in sites if s.cypher_writes and not s.declares_write]
        assert not undeclared, (
            f"these queries contain a write clause but ask for a READ transaction, "
            f"so Neo4j will refuse them at run time: {undeclared}"
        )

    def test_no_site_asks_for_write_access_it_does_not_use(self, sites: list[_Site]) -> None:
        over = [s for s in sites if s.declares_write and s.cypher_writes is False]
        assert not over, (
            f"these declare write access but their Cypher only reads — drop write=True "
            f"so the database enforces the restriction: {over}"
        )

    def test_both_derivations_actually_saw_the_writers(self, sites: list[_Site]) -> None:
        """A control: neither half may be vacuously empty.

        With no writers found, the three assertions above hold trivially and the
        gate reads as green while checking nothing.
        """
        declared = [s for s in sites if s.declares_write]
        by_cypher = [s for s in sites if s.cypher_writes]
        assert declared, "no call site declares write access — the AST walk sees no `write=`"
        assert by_cypher, "no call site's Cypher parses as a write — the clause walk is broken"

    def test_every_site_s_cypher_can_be_read(self, sites: list[_Site]) -> None:
        """A site this walk cannot read would pass both checks above in silence.

        Its Cypher resolves to ``None`` — neither a writer nor a reader — and every assertion
        here filters it out. `_resolve` reads a literal, a name bound to one in the same module,
        an f-string's literal parts and `+` over those; a constant IMPORTED from another module
        and joined with `+` is none of them. ADR-170 met exactly that spelling: `FINDING_UNITS`
        is shared by a read in `graph_reader` and a write in `graph_writer`. Measured when this
        was added: 52 sites, 0 unreadable.
        """
        unread = [s for s in sites if s.cypher is None]
        assert not unread, (
            f"the Cypher of these QueryRequest sites cannot be read statically, so nothing here "
            f"checks their access mode: {unread}. Spell the query as a literal, a same-module "
            f"constant, an f-string, or `+` over those"
        )


_PARAMETER = re.compile(r"\$(\w+)")


def _unsent_parameters(site: _Site) -> set[str]:
    """The parameters a site's Cypher names that the site does not send."""
    if site.sent is None or site.supplied is None:
        return set()
    return set(_PARAMETER.findall(_strip_prose(site.sent))) - site.supplied


class TestEveryNamedParameterIsSent:
    """A parameter the Cypher names and the site does not send fails only at run time.

    The graph-service `Query` handler adds no parameters of its own, so every `$name` in the text
    must be a key of the site's `parameters=`. Found 2026-11-19 by comparing answers on the stand:
    a new module constant took the name of an older one in `analysis_worker/scope.py`, the later
    assignment won, and the L4 input hash would have sent `{pid}` to a query naming `$fqns` and
    `$pids` — `ParameterMissing` on the first run, with every test green.

    What it does not see: a site whose `parameters=` is not a dict literal is skipped (and the
    floor below counts the ones judged); a parameter named only inside an f-string of a LOCAL
    variable is not read, which can hide a missing one but never invent one.
    """

    def test_every_parameter_a_site_names_is_sent(self, sites: list[_Site]) -> None:
        judged = [s for s in sites if s.sent is not None and s.supplied is not None]
        assert len(judged) >= 25, f"only {len(judged)} sites were judged — the reading is broken"
        unsent = {repr(s): sorted(_unsent_parameters(s)) for s in judged if _unsent_parameters(s)}
        assert not unsent, (
            "these Query sites name parameters they do not send; Neo4j refuses the query at run "
            f"time with ParameterMissing: {unsent}"
        )

    def test_it_reads_the_whole_text_and_both_directions(self, tmp_path: Path) -> None:
        source = (
            "from ai_council_proto.ai_council.graph.v1 import QueryRequest\n"
            "PREFIX = 'MATCH (n:Entity) WHERE n.project_id = $pid '\n"
            "Q = f'{PREFIX}AND n.path IN $paths RETURN n'\n"
            "async def ok(stub):\n"
            "    await stub.query(QueryRequest(cypher=Q, parameters={'pid': 1, 'paths': 2}))\n"
            "async def short(stub):\n"
            "    await stub.query(QueryRequest(cypher=Q, parameters={'paths': 2}))\n"
        )
        module = ModuleType("probe")
        module.__dict__["Q"] = "MATCH (n:Entity) WHERE n.project_id = $pid AND n.path IN $paths RETURN n"
        found = {s.lineno: _unsent_parameters(s) for s in _sites_in(tmp_path / "probe.py", source, module)}
        # `$pid` lives only in the interpolated part: the static text alone would have missed it.
        assert found == {5: set(), 7: {"pid"}}
    """The walk decides which sites are writers, so its own judgement is pinned.

    Every case below was produced by a peer EXECUTING the predicate instead of
    reading it, and six of them passed the first version as read-only. The one
    that matters most is `apoc.refactor.rename.label`: it writes and contains
    none of the clause words at all, which is why the CALL rule inverts the
    default rather than enumerating write procedures.
    """

    @staticmethod
    def _writes(cypher: str) -> bool:
        return _Site(_ROOT / "x.py", 1, False, cypher).cypher_writes is True

    @pytest.mark.parametrize(
        ("cypher", "writes"),
        [
            ("MATCH (n:C {project_id: $pid}) SET n.x = 1", True),
            ("CREATE (n:Label)", True),
            ("MATCH (n:C) DETACH DELETE n", True),
            ("CALL apoc.create.node(['L'], {k:1})", True),
            ("CALL apoc.merge.node(['L'], {id:1})", True),
            ("CALL apoc.refactor.rename.label('A','B',[])", True),
            ("MATCH (n) CALL apoc.atomic.add(n,'c',1)", True),
            ("CALL db.createIndex('i')", True),
            # A CALL SUBQUERY is not a procedure: its body is ordinary Cypher,
            # and a read-only body stays read-only.
            ("MATCH (n:C) CALL { WITH n MATCH (n)-->(m) RETURN m } RETURN m", False),
            ("MATCH (n:C {project_id: $pid}) RETURN n.fqn", False),
            # The false positive that started this: an English word in a comment.
            ("MATCH (n:C) // the label set arrives as a parameter\nRETURN n.fqn", False),
        ],
    )
    def test_the_shapes_it_must_get_right(self, cypher: str, writes: bool) -> None:
        assert self._writes(cypher) is writes
