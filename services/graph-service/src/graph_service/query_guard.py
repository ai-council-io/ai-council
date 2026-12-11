"""The guard in front of the generic ``Query`` RPC: a statement may not address the governed half
of the graph (conventions and knowledge) by its text, nor reach it through a broad scan its
plan shows, and it must be bound to a project. Functions of the module, called by
``GraphPrimitiveRpcs.query``.
"""

from __future__ import annotations

import json
import logging
import re
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from ai_council_shared.graph_labels import GOVERNED_LABELS, UNIVERSAL_MARKERS
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

logger = logging.getLogger(__name__)


def _parse_query_params(raw: dict[str, str]) -> dict[str, Any]:
    """Parse gRPC string parameters back to native types for Neo4j.

    gRPC ``map<string, string>`` forces all values to strings.
    JSON arrays/objects (e.g. ``'["fqn1","fqn2"]'``) are parsed back
    to native lists/dicts so that Neo4j ``UNWIND $fqns`` works correctly.
    Plain strings are left as-is.
    """
    parsed: dict[str, Any] = {}
    for k, v in raw.items():
        if v and v[0] in ("[", "{"):
            try:
                parsed[k] = json.loads(v)
                continue
            except (json.JSONDecodeError, ValueError):
                pass
        parsed[k] = v
    return parsed


#: Labels a `Query` may not name, and where each one is read instead (ADR-078).
#:
#: The static gate (`tests/unit/test_architecture/test_graph_boundary.py`) refuses
#: this Cypher at commit time; this refuses it in a deployed binary. Two halves of
#: one rule, reading one registry: the gate protects the repository, and this
#: protects the graph from a caller nobody scanned — another deployment, an
#: operator with a channel, a service written after the gate.
#:
#: Textual, and kept as the FIRST of two lines rather than the only one (AF-240).
#: It costs no round-trip and it names the label the author actually wrote, which
#: is the better message for the honest mistake. What it cannot see — a pattern
#: naming no label at all, and a label the planner resolves out of a `WHERE`
#: clause — is caught by `_refuse_by_plan` below, which asks the planner.
_GOVERNED_LABEL_IN_CYPHER = re.compile(
    r"[(\[]\s*\w*\s*:(" + "|".join(sorted(GOVERNED_LABELS)) + r")\b"
    r"|\b\w+:(" + "|".join(sorted(GOVERNED_LABELS)) + r")\b",
)


#: The one way a Query may name a governed label: to say it will NOT touch one. The plan guard
#: below asks every broad scan for exactly this clause (`governed_exclusion`), so this half has to
#: read it as the opposite of a reference. It did not — it refused `NOT n:KnowledgeEntry` like any
#: other mention, which made the plan guard's own advice unusable through the RPC, and no test ran
#: the two halves on one query until 2026-09-14.
_GOVERNED_EXCLUSION_IN_CYPHER = re.compile(
    r"\bNOT\s+\w+:(?:" + "|".join(sorted(GOVERNED_LABELS)) + r")\b",
)


def _refuse_governed_cypher(cypher: str) -> None:
    """Refuse a generic `Query` that reads or writes a governed label.

    The caller gets told WHICH label and what to use instead, because the
    alternative to a usable refusal is a caller who works around it. A stated
    exclusion (`NOT n:KnowledgeEntry`) is not a reference and is read past; any
    other mention beside it still refuses.
    """
    found = _GOVERNED_LABEL_IN_CYPHER.search(_GOVERNED_EXCLUSION_IN_CYPHER.sub(" ", cypher))
    if found is None:
        return
    label = found.group(1) or found.group(2)
    msg = (
        f"the generic Query RPC may not touch :{label} — whether a reader may "
        f"see one is decided by a predicate that lives in this service (draft "
        f"ownership, provisional expiry, soft-delete, archive, branch scope), "
        f"so a query written elsewhere returns a wrong answer rather than a "
        f"smaller one. Use a graph-service domain RPC (ADR-078)."
    )
    raise GRPCError(GRPCStatus.INVALID_ARGUMENT, msg)


#: Plans already judged, by query text. `EXPLAIN` costs a round-trip and the answer
#: depends only on the query, never on the parameter VALUES — the same text always
#: plans over the same labels. Bounded so a caller sending generated Cypher cannot
#: grow this without limit.
_PLAN_VERDICTS: OrderedDict[str, str] = OrderedDict()
_PLAN_CACHE_MAX = 512


#: How a query says "and not the governed ones" in a way the planner keeps.
#: `NOT n:KnowledgeEntry` survives into the plan's filter text verbatim — measured, not
#: assumed — so a caller that must scan broadly can DECLARE what it will not touch.
_EXCLUDED = "NOT {alias}:{label}"


#: A label expression as the planner prints it in `args.Details`, with the variable it binds:
#: `n:Class`, `n:Class|KnowledgeEntry` (a UnionNodeByLabelsScan), `n:Entity(fqn)` (an index
#: seek — the parenthesis ends the expression). Read WHOLE. The first reader took `:(\w+)`, saw
#: only `Class` in `n:Class|KnowledgeEntry`, and a disjunction reached a governed label past both
#: halves of this guard — measured on the live planner, 2026-09-14.
_LABEL_EXPRESSION = re.compile(r"\b(\w+):(!?(?:\w+|%)(?:[|&]!?(?:\w+|%))*)")


#: `NOT n:KnowledgeEntry` as the planner prints it inside a Filter — the caller's own exclusion,
#: which must not be read as a reference to the label. Cut out of the text before the POSITIVE
#: labels are read from it, so `Filter d:Class|KnowledgeEntry` standing next to an exclusion is
#: still caught (measured: that Filter is what `WHERE d:Class|KnowledgeEntry` becomes).
_NEGATED_LABEL = re.compile(r"\bNOT\s+\w+:!?(?:\w+|%)(?:[|&]!?(?:\w+|%))*")


#: The boolean operators the planner prints between two predicates of one Filter.
_BOOLEAN_KEYWORD = re.compile(r"\s+(AND|OR|XOR)\s+")


#: Operators a plan STARTS from — node scans and seeks. Only these can walk every node: an
#: `Expand` prints `(a)-[r:TYPE]->(d)`, which names a relationship type, and a `Filter d:Entity`
#: above it reads the nodes an edge reached, not the store.
_NODE_LEAF = re.compile(
    r"^(?:Asserting)?(?:Partitioned)?(?:Union|Intersection|Subtraction|Multi)?Node"
    r"(?:ByLabel|Index|UniqueIndex)",
)


#: Operators that hand their input rows upward having written nothing, so an exclusion stated
#: above one of them still holds for every row a scan below it produced.
#:
#: Named rather than guessed, because this guard fails closed: an operator missing from this set
#: ends the walk and the scan is refused — loud, and answered by the population gate
#: (`tests/integration/test_every_query_rpc_site_plans_past_the_guard_neo4j.py`), which asks a
#: real planner about every call site in the tree, so a shape this set does not cover fails there
#: rather than in production.
#:
#: A WRITE is deliberately absent. `MATCH (n:Entity {project_id: $pid}) SET n.touched = 1 WITH n
#: WHERE NOT n:KnowledgeEntry AND NOT n:Convention` plans as `Filter → SetProperty → NodeIndexSeek
#: n:Entity(project_id)` (measured): the property has landed on every governed node the scan
#: reached by the time the Filter above decides what comes BACK. Nor is `ProcedureCall`, which
#: has already been handed the rows for the same reason.
_ROW_PASSING = frozenset({
    "ProduceResults", "Projection", "CacheProperties", "Filter", "Distinct", "OrderedDistinct",
    "Union", "OrderedUnion", "Apply", "Optional", "Argument", "Sort", "PartialSort", "Top",
    "PartialTop", "Limit", "ExhaustiveLimit", "Skip", "Eager", "Aggregation", "EagerAggregation",
    "OrderedAggregation", "Unwind", "CartesianProduct", "NodeHashJoin", "ValueHashJoin",
    "LeftOuterHashJoin", "RightOuterHashJoin", "SemiApply", "AntiSemiApply", "LetSemiApply",
    "LetAntiSemiApply", "SelectOrSemiApply", "SelectOrAntiSemiApply", "LetSelectOrSemiApply",
    "LetSelectOrAntiSemiApply", "ConditionalApply", "AntiConditionalApply", "RollUpApply",
    "ProjectEndpoints", "Anti", "AssertSameNode", "TriadicSelection", "TriadicBuild",
    "TriadicFilter", "Expand", "OptionalExpand", "VarLengthExpand", "PruningVarLengthExpand",
    "BFSPruningVarLengthExpand", "Repeat", "StatefulShortestPath", "ShortestPath",
    "FindShortestPaths",
})


def _passes_rows_unwritten(operator: str) -> bool:
    """Does this operator hand its input rows upward, having written nothing?

    The driver prints `Expand(All)@neo4j`, so the name is read up to the first `(` or `@`.
    """
    return operator.split("@", 1)[0].split("(", 1)[0] in _ROW_PASSING


def _top_level_conjuncts(predicate: str) -> list[str]:
    """The predicates a Filter applies to EVERY row it passes — none, when it applies a choice.

    The planner prints one Filter's whole predicate as one string, and `a AND b` is two promises
    where `a OR b` is neither. This is why the reading is structural rather than a search for the
    clause, and the difference is not academic — a missing pair of brackets, measured:

        WHERE n.fqn = $t OR n.path = $t AND NOT n:KnowledgeEntry AND NOT n:Convention
            Filter  (NOT n:KnowledgeEntry OR cache[n.fqn] = $t)
                AND (NOT n:Convention OR cache[n.fqn] = $t)

    Both exclusions are there verbatim, and neither holds for the rows the query returns: an
    entry whose `fqn` matches comes back. A search licenses that scan; splitting the conjunction
    refuses it, while the same query WITH the brackets still passes.

    Quotes are tracked so a string literal cannot contribute a conjunct, and depth so a
    parenthesised disjunction cannot: only the top level of the expression is read.
    """
    parts: list[str] = []
    depth = 0
    quote = ""
    start = index = 0
    while index < len(predicate):
        char = predicate[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth == 0 and (keyword := _BOOLEAN_KEYWORD.match(predicate, index)):
            if keyword.group(1) != "AND":
                return []
            parts.append(predicate[start:index])
            start = index = keyword.end()
            continue
        index += 1
    parts.append(predicate[start:])
    return [conjunct for part in parts for conjunct in _unwrapped(part.strip())]


def _wholly_bracketed(part: str) -> bool:
    """Is this predicate ONE bracketed group — `(a AND b)` rather than `(a) AND (b)`?"""
    if not (part.startswith("(") and part.endswith(")")):
        return False
    depth = 0
    quote = ""
    index = 0
    while index < len(part):
        char = part[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0 and index != len(part) - 1:
                return False
        index += 1
    return depth == 0


def _unwrapped(part: str) -> list[str]:
    """A conjunct that is one bracketed group is itself a conjunction, and is read as one.

    The planner writes the exclusion pair bracketed on some stores and flat on others — the SAME
    query, measured 2026-09-14: `cache[n.path] = $path AND NOT n:KnowledgeEntry AND NOT
    n:Convention` on the dev graph, `cache[n.path] = $path AND (NOT n:Convention AND NOT
    n:KnowledgeEntry)` on a freshly seeded one. Read without this, the caller's own exclusion
    goes unseen and a correct query is refused — which is how it was found: 7 of the 45 live call
    sites, on the store the population gate seeds, while every one of them passed on the graph
    the shapes were first measured against.
    """
    if not _wholly_bracketed(part):
        return [part]
    return _top_level_conjuncts(part[1:-1]) or [part]


def _stated_exclusions(details: str, variable: str) -> set[str]:
    """Labels a Filter promises about ``variable`` for every row it passes.

    Read per VARIABLE, because an exclusion belongs to the node it names: read without one, a
    clause about `d` licensed a scan of every node bound to `n`.
    """
    named = re.compile(r"NOT\s+" + re.escape(variable) + r":(\w+)")
    return {
        match.group(1)
        for conjunct in _top_level_conjuncts(details)
        if (match := named.fullmatch(conjunct))
    }


def _rebinds(variable: str, details: str) -> bool:
    """Does this operator bind ``variable`` to something else?

    `WITH m AS n` makes every later mention of `n` a statement about a different node, so an
    exclusion above it says nothing about the rows below. The planner's own projections read
    ``n.fqn AS `n.fqn` ``, which is not a rebinding of `n` — hence the anchored alias.
    """
    alias = r"\bAS\s+`?" + re.escape(variable) + r"`?\s*(?:,|$)"
    return re.search(alias, details) is not None


def _governed_reach(
    variable: str,
    in_scan: frozenset[str],
    ancestors: tuple[tuple[str, str], ...],
) -> tuple[str, ...]:
    """Governed labels a broad scan of ``variable`` has NOT been told to skip.

    A scan of every node can reach anything, so the only honest way to allow one is to make the
    caller SAY what it will not touch. That statement is the caller's own — unlike anything this
    guard could infer about their intent — and it reaches the plan in one of two measured shapes:
    inside the scan (`n:Entity&!KnowledgeEntry&!Convention`), or as a conjunct of a Filter the
    scan's rows pass through on their way to the root.

    ``ancestors`` is that path, nearest first, and the walk stops at the first operator that does
    not pass rows unwritten or that rebinds the variable. Which is what separates a promise from
    a coincidence: an exclusion in the RHS of an `Apply` (an OPTIONAL MATCH) or in the other
    branch of a `UNION` is not on this path, and both were measured licensing a scan they say
    nothing about.
    """
    excluded = set(in_scan)
    for operator, details in ancestors:
        if not _passes_rows_unwritten(operator):
            break
        if operator.startswith("Filter"):
            excluded |= _stated_exclusions(details, variable)
        elif _rebinds(variable, details):
            break
    return tuple(label for label in sorted(GOVERNED_LABELS) if label not in excluded)


@dataclass(frozen=True)
class _BroadScan:
    """A scan that walks every node, and what it can still reach when nothing excludes it."""

    variable: str
    how: str
    reaches: tuple[str, ...]


@dataclass(frozen=True)
class _PlanReading:
    """What a plan says it touches."""

    #: Every label an operator names POSITIVELY: a scan's, a seek's, a Filter's — and an
    #: expand's relationship types, which land here harmlessly because no governed label is
    #: also an edge type, and are not worth a second pattern to tell apart.
    labels: set[str]
    #: Broad scans that no exclusion on their own path covers.
    unguarded: tuple[_BroadScan, ...]


def _read_plan(plan: dict[str, Any]) -> _PlanReading:
    """Read the plan tree the driver returns, judging each scan where it stands.

    `NodeByLabelScan` prints its label in `args.Details` as `n:Label`, a union scan as `n:A|B`,
    an index seek as `RANGE INDEX n:Label(prop) WHERE …`. An `AllNodesScan` prints only its
    variable, because there is no label — it walks the whole store — and so does a scan of any
    universal marker in all but name: `:Entity` is on every node and `:BaseEntity` on every node of
    a base graph, governed ones included (`UNIVERSAL_MARKERS`). The second was added by ADR-185
    and passed this reader for a day as an ordinary label: measured 2026-09-30,
    `MATCH (n:BaseEntity {project_id: $pid}) RETURN n.content` planned as `NodeByLabelScan
    n:BaseEntity` and was allowed over 5 685 knowledge entries and 1 781 conventions.

    A scan is judged against the PATH it sits on, not against the plan as a whole. The first
    version joined every Filter's text and searched it, which read one branch's promise as every
    branch's — measured licensing three shapes the planner really produces.
    """
    labels: set[str] = set()
    unguarded: list[_BroadScan] = []
    stack: list[tuple[dict[str, Any], tuple[tuple[str, str], ...]]] = [(plan, ())]
    while stack:
        node, ancestors = stack.pop()
        operator = str(node.get("operatorType", ""))
        details = str((node.get("args") or {}).get("Details", ""))
        # Read by the END of the name: the parallel runtime prints `PartitionedAllNodesScan`, and
        # a prefix test would file that as an ordinary operator naming no label — a scan of every
        # node passing because of how it is spelled.
        if operator.split("@", 1)[0].endswith("AllNodesScan"):
            variable = details.strip("` ") or "n"
            if reaches := _governed_reach(variable, frozenset(), ancestors):
                unguarded.append(_BroadScan(variable, "an AllNodesScan", reaches))
        else:
            leaf = _NODE_LEAF.match(operator) is not None
            for variable, expression in _LABEL_EXPRESSION.findall(
                _NEGATED_LABEL.sub(" ", details),
            ):
                parts = [part for part in re.split(r"[|&]", expression) if part]
                named = {part for part in parts if not part.startswith("!") and part != "%"}
                labels |= named
                universal = named & set(UNIVERSAL_MARKERS)
                every_node = bool(universal) and ("|" in expression or named <= universal)
                if not (leaf and every_node):
                    continue
                # A negation inside a CONJUNCTION is the caller's own exclusion, which the planner
                # put in the scan instead of a Filter — measured: `MATCH (n:Entity) WHERE NOT
                # n:KnowledgeEntry AND NOT n:Convention` plans as one
                # `SubtractionNodeByLabelsScan n:Entity&!KnowledgeEntry&!Convention`. Inside a
                # disjunction a negation is a branch of the scan, not a promise about its rows.
                in_scan = frozenset(
                    part[1:] for part in parts
                    if part.startswith("!") and "|" not in expression
                )
                if reaches := _governed_reach(variable, in_scan, ancestors):
                    unguarded.append(_BroadScan(
                        variable,
                        f"a scan of :{'|'.join(sorted(universal))}, which nodes of every type carry",
                        reaches,
                    ))
        stack.extend(
            (child, ((operator, details), *ancestors)) for child in node.get("children") or []
        )
    return _PlanReading(labels=labels, unguarded=tuple(unguarded))


class _Planner(Protocol):
    """The one thing the plan guard needs from a repository.

    Named rather than typed as `Any` so a test double is a declared contract instead of
    whatever the author happened to write — a Protocol satisfiable only by fakes is not a
    contract, and this one has a production implementation (`Neo4jRepository.explain`).
    """

    async def explain(
        self, cypher: str, params: dict[str, Any],
    ) -> dict[str, Any]: ...  # pragma: no cover - structural


def _project_is_bound(project_id: str, params: dict[str, Any]) -> bool:
    """Does the project id actually REACH the query as a parameter?

    A query cannot be constrained by a project it never receives. This is a
    NECESSARY condition, not a sufficient one, and saying so is the point: a
    query may bind `$pid` and then not mention it in a `WHERE`, and nothing here
    would notice. What it does catch is the shape that removed `Traverse` from
    this service (audit AF-242) — `MATCH (start:Entity {fqn: $fqn})`, which went
    to whichever project Neo4j reached first — because such a query has no
    project parameter to bind.

    Matched by PREFIX, because a scope is legitimately an overlay of the project
    rather than the project itself: `overlay_project_id` builds
    `{project_id}::overlay/{task_id}`, and the branch-aware readers in
    analysis-worker pass a LIST of those under `$pids`. Requiring equality would
    refuse those correct queries, and a gate that refuses correct work gets
    edited until it refuses nothing.
    """
    scoped = f"{project_id}::"

    def matches(value: object, depth: int = 0) -> bool:
        # Walked by PROTOCOL, not by a list of container types. The first version
        # named `list`, `tuple` and `dict.values()`, and a peer executing it found
        # three FALSE NEGATIVES — a dict KEY, a set, and bytes. False negatives are
        # the worse direction: a correctly scoped query is refused, and whoever
        # believes the refusal rewrites working code.
        if depth > 8:  # params come from JSON, which cannot cycle; a bound, not a design
            return False
        if isinstance(value, str):
            return value == project_id or value.startswith(scoped)
        if isinstance(value, (bytes, bytearray)):
            try:
                return matches(value.decode(), depth + 1)
            except UnicodeDecodeError:
                return False
        if isinstance(value, Mapping):
            # Keys as well as values: `{"proj-1": [...]}` scopes by the key, and
            # `_parse_query_params` really can produce it — JSON object keys arrive
            # here as dict keys. Measured, not assumed.
            return any(matches(k, depth + 1) or matches(v, depth + 1)
                       for k, v in value.items())
        if isinstance(value, Iterable):
            # list, tuple, set, frozenset, generator — anything a future parameter
            # encoder produces. `set` and `bytes` are unreachable through
            # `_parse_query_params` today (JSON has neither literal); they are
            # handled because a predicate should be right about its own domain, not
            # because the shape has ever arrived.
            return any(matches(v, depth + 1) for v in value)
        return False

    return any(matches(v) for v in params.values())


async def _refuse_by_plan(repo: _Planner, cypher: str, params: dict[str, Any]) -> None:
    """Refuse what the PLANNER says the query will touch (audit AF-240).

    The text check above reads what the author wrote. This reads what Neo4j resolved,
    and the two differ in exactly the cases that matter. Measured on this database:

        MATCH (n {fqn: $fqn}) RETURN n.content        -> AllNodesScan, no label at all
        MATCH (n {pid: $p}) WHERE n:CodePackage ...   -> NodeByLabelScan n:CodePackage

    The first is the hole this closes: a governed node reached without naming it. The
    second is why the plan is the right thing to read — a legitimate query whose label
    lives in a `WHERE` clause is recognised rather than guessed at.

    A query that walks every node — an `AllNodesScan`, or a scan of a universal marker
    (`:Entity`, `:BaseEntity`), which nodes of every type carry — reaches governed ones by
    definition, and no property filter in the plan
    can promise otherwise. It is refused unless it states, for the variable it scans, which
    governed labels it will not touch (`ai_council_shared.graph_labels.governed_exclusion`) —
    as a conjunct, on that scan's own path to the root, which is what `_governed_reach` reads
    and why it reads a tree rather than searching a text.
    When the AllNodesScan rule shipped, the blast radius was counted once — 2 of 11 live
    label-less queries, both migrated — and the count missed `_get_file_entity_fqns`, which
    production then refused on every per-file reanalysis. So the population is no longer
    counted: `tests/integration/test_every_query_rpc_site_plans_past_the_guard_neo4j.py`
    asks a real planner about every call site in the tree.

    **What this does NOT do.** Stated here rather than in a report, because "reads the plan"
    sounds like more than it is. Measured on the same planner, both returning a governed node's
    content and neither refused:

        MATCH (c:Class {fqn: $f})<-[:DOCUMENTS]-(k) RETURN k.content
            Projection -> Expand(All) (c)<-[anon_0:DOCUMENTS]-(k) -> NodeIndexSeek c:Class(fqn)
        MATCH (n) WHERE elementId(n) = $id RETURN n.content
            Projection -> NodeByElementIdSeek n WHERE elementId(n) = $id

    Neither names a label and neither scans, and those are the two things this guard judges: the
    labels a plan resolves, and the breadth of its scans. A node an EDGE reached, or an id
    reached, is outside that — and refusing it needs a schema saying which labels an edge type
    can end on, which the plan does not carry. The text half is the only thing standing in front
    of these two shapes today (AF-240 follow-up).

    **Fails CLOSED.** If the plan cannot be obtained — Neo4j unreachable, the query
    unparseable — the query is refused. A guard that opens when it cannot see is not a
    guard, and this one stands between a caller and a predicate it cannot apply itself.
    """
    verdict = _PLAN_VERDICTS.get(cypher)
    if verdict is None:
        try:
            plan = await repo.explain(cypher, params)
        except GRPCError:
            raise
        except Exception as exc:  # noqa: BLE001 — see the fail-closed note above
            logger.warning("query: EXPLAIN failed, refusing", exc_info=True)
            verdict = (
                "the query could not be planned, so what it would touch is unknown: "
                f"{exc}. This RPC refuses what it cannot see."
            )
        else:
            reading = _read_plan(plan)
            governed = sorted(reading.labels & set(GOVERNED_LABELS))
            if governed:
                verdict = (
                    f"the planner resolves this query onto :{governed[0]}, which the "
                    "generic Query RPC may not touch — whether a reader may see one is "
                    "decided by a predicate that lives in this service. Use a "
                    "graph-service domain RPC (ADR-078)."
                )
            elif reading.unguarded:
                scan = reading.unguarded[0]
                excluded = " AND ".join(
                    _EXCLUDED.format(alias=scan.variable, label=label) for label in scan.reaches
                )
                verdict = (
                    f"the planner turns this into {scan.how}, so the query walks every node "
                    f"and can reach {', '.join(':' + label for label in scan.reaches)} — which "
                    "this RPC may not touch. Either name the labels the query means, or say what "
                    f"it will NOT touch about `{scan.variable}`: `WHERE {excluded}`, joined to "
                    "the rest of the clause with AND and not inside an OR — the planner keeps a "
                    "conjunction, and only a conjunction holds for every row the scan returns."
                )
            else:
                verdict = ""
        _PLAN_VERDICTS[cypher] = verdict
        if len(_PLAN_VERDICTS) > _PLAN_CACHE_MAX:
            _PLAN_VERDICTS.popitem(last=False)
    if verdict:
        raise GRPCError(GRPCStatus.INVALID_ARGUMENT, verdict)


async def _refuse_governed_reach(repo: _Planner, cypher: str, params: dict[str, Any]) -> None:
    """Both halves of the label boundary, text then plan — the order `query` applies them in.

    One function, so nothing that vets a query can run one half without the other: the RPC, and
    the gate that asks a real planner about every call site in the tree. Called separately they
    disagreed, and for as long as they existed: the plan half told a broad scan to write
    `WHERE NOT n:KnowledgeEntry …`, the text half refused exactly that, and no test ever put one
    query through both.
    """
    _refuse_governed_cypher(cypher)
    await _refuse_by_plan(repo, cypher, params)
