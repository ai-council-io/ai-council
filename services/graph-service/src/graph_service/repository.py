from __future__ import annotations

import functools
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import (
    TYPE_CHECKING,
    Any,
    LiteralString,
    ParamSpec,
    Protocol,
    TypeVar,
    cast,
)

from ai_council_shared.blind_reading import BLIND_READING_PARAM, is_blind_reading
from ai_council_shared.graph_labels import BASE_ENTITY_MARKER
from ai_council_shared.metrics import neo4j_query_duration_seconds
from neo4j import (
    READ_ACCESS,
    WRITE_ACCESS,
    AsyncDriver,
    AsyncGraphDatabase,
    AsyncSession,
    NotificationDisabledClassification,
)

from graph_service import mark_base, queries
from graph_service.config import settings
from graph_service.domain import project_purge
from graph_service.domain.project_read_cache import ProjectReadCache
from graph_service.labels import marker_for
from graph_service.observed_session import ObservedSession, ObservedTransaction

if TYPE_CHECKING:
    from graph_service.domain.purge import PurgeOrphansStats

logger = logging.getLogger(__name__)

_P = ParamSpec("_P")
_R = TypeVar("_R")

#: A node label must be a bare Cypher identifier: it is interpolated into the
#: query text (a label cannot be a query parameter), so anything else is either
#: a bug at the call site or an injection attempt.
_LABEL_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: The index name out of a bootstrap DDL statement: the start issues a statement only when the
#: store holds no index of that name, and reports the named ones that are not ONLINE.
_INDEX_NAME_PATTERN = re.compile(r"^CREATE\s+(?:TEXT\s+)?INDEX\s+(\w+)\s")

#: The loser of a concurrent `CREATE INDEX` gets this. It means the index exists and this
#: caller did not make it — an outcome, not a fault, and nothing to act on.
_RACE_LOST_DDL_CODES = frozenset({
    "Neo.ClientError.Schema.EquivalentSchemaRuleAlreadyExists",
})

#: Concurrent schema writes can deadlock. Transient by definition: the DDL is idempotent,
#: so one retry settles it and reporting it would only teach operators to ignore the log.
_TRANSIENT_DDL_CODES = frozenset({
    "Neo.TransientError.Transaction.DeadlockDetected",
})


class GraphTransaction(Protocol):
    """What a caller inside :meth:`Neo4jRepository.write_transaction` may do.

    Deliberately only ``query``. A domain function must not be able to commit, roll back or
    open a nested transaction from inside the block — the whole value of the primitive is that
    the boundary belongs to one place.

    The verb is ``query`` rather than ``run`` so that a domain function written against the
    repository runs unchanged inside a transaction. A second verb for the same act would mean
    every such function needed a transactional twin, and the twins would drift.
    """

    def query(
        self, cypher: str, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> Awaitable[list[dict[str, Any]]]: ...


def with_reading_posture(params: dict[str, Any]) -> dict[str, Any]:
    """``params`` with the reading posture of the request being served (``blind_reading``).

    Every query this repository runs carries it, whether it reads the posture or not, so a read
    that hides something from a blind reader (the contradictions projection, ADR-195, R-KR-20)
    cannot be reached by a path that forgot to say who is reading. Neo4j ignores a parameter a
    query does not use; a query that uses it and ran without it would be refused, not answered.
    """
    return {**params, BLIND_READING_PARAM: is_blind_reading()}


class _Neo4jTransaction:
    """The driver's transaction, narrowed to :class:`GraphTransaction`."""

    def __init__(self, tx: ObservedTransaction) -> None:
        self._tx = tx

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params are dynamic
        result = await self._tx.run(cast("LiteralString", cypher), with_reading_posture(params))
        return await result.data()


def _ddl_code(exc: BaseException) -> str:
    """The Neo4j status code of *exc*, or ``""`` for anything that has none."""
    code = getattr(exc, "code", "")
    return code if isinstance(code, str) else ""


async def _ensure_one_index(session: ObservedSession, stmt: str) -> bool:
    """Run one index statement; whether the index is now there (a lost race counts — it is)."""
    try:
        await _run_ddl_retrying_deadlock(session, stmt)
    except Exception as exc:
        # This used to be a bare `pass`, and the reason it existed is real: a
        # CONCURRENT creator — another replica, or (until it was fixed) this
        # process's own second bootstrap — makes the loser raise
        # `EquivalentSchemaRuleAlreadyExists`. `IF NOT EXISTS` covers "it is
        # already there", not "someone is creating it right now".
        #
        # But swallowing everything hid the failures that matter: no schema
        # privileges, disk, an incompatible rule. That is worst for the TEXT
        # index — without it, knowledge rebinding goes from under a minute back
        # to 26 with every match count still correct, so nothing else in the
        # system could report it. So: name the code, and only be quiet about a
        # lost race, which is not an outcome anyone needs to act on.
        if _ddl_code(exc) in _RACE_LOST_DDL_CODES:
            logger.debug("Neo4j index DDL lost a race (benign): %s", stmt)
            return True
        logger.exception("Neo4j index DDL failed: %s", stmt)
        return False
    return True


async def _run_ddl_retrying_deadlock(session: ObservedSession, stmt: str) -> None:
    """Run one DDL statement, retrying once past a deadlock."""
    for attempt in (1, 2):
        try:
            # Safe ``cast``: every statement reaching here is built from a hard-coded
            # literal. The driver demands ``LiteralString`` to refuse user-input
            # concatenation, which we do not do.
            await session.run(cast("LiteralString", stmt))
            return
        except Exception as exc:
            if attempt == 1 and _ddl_code(exc) in _TRANSIENT_DDL_CODES:
                logger.debug("Neo4j index DDL deadlocked, retrying: %s", stmt)
                continue
            raise


def _index_name(stmt: str) -> str | None:
    """The name of the index ``stmt`` creates, or ``None`` when none can be read from it."""
    named = _INDEX_NAME_PATTERN.match(stmt)
    return named.group(1) if named else None


async def _index_states(session: ObservedSession, unread: str) -> dict[str, str] | None:
    """The store's indexes by name, each with its state — or ``None``, logging ``unread``, when it will not say."""
    try:
        result = await session.run("SHOW INDEXES YIELD name, state RETURN name, state")
        rows = await result.data()
    except Exception:
        # A Neo4j that will not answer the schema read must not take the service down over it:
        # the caller goes on without the answer.
        logger.warning(unread, exc_info=True)
        return None
    return {str(row.get("name")): str(row.get("state")) for row in rows or []}


def _absent(statements: Sequence[str], states: Mapping[str, str] | None) -> list[str]:
    """The statements whose index ``states`` does not hold — every one when there is no answer.

    A statement no name can be read from is among them: nothing says its index is there.
    """
    if states is None:
        return list(statements)
    return [stmt for stmt in statements if _index_name(stmt) not in states]


def _report_index_state(statements: Sequence[str], states: Mapping[str, str] | None) -> None:
    """Name the indexes of ``statements`` that ``states`` does not hold ONLINE; nothing without an answer."""
    if states is None:
        return
    named = {_index_name(stmt) for stmt in statements}
    missing = sorted(name for name in named if name is not None and states.get(name) != "ONLINE")
    if missing:
        logger.warning(
            "Neo4j indexes NOT online: %s — queries that depend on them fall back "
            "to full scans and will still return correct results",
            ", ".join(missing),
        )


#: How many nodes carry the base mark. A bare label count: Neo4j answers it from its count store
#: (`NodeCountFromCountStore`, one database access whatever the size), no node is read.
_BASE_MARKS_HELD = f"MATCH (n:{BASE_ENTITY_MARKER}) RETURN count(n) AS held"


async def _base_marks_held(session: ObservedSession) -> int | None:
    """How many nodes carry the base mark — or ``None`` when the store will not say (a refusal is logged)."""
    try:
        record = await (await session.run(_BASE_MARKS_HELD)).single()
        return None if record is None else int(record["held"])
    except Exception:
        logger.warning(
            "Could not count the :BaseEntity marks — the BaseEntity pass runs before the gRPC server", exc_info=True,
        )
        return None


async def _base_pass_before_serving(repo: Neo4jRepository, session: ObservedSession) -> None:
    """Run `Neo4jRepository.migrate_base_entity_label` now, before any server, only where no node carries the mark.

    A store with no mark at all is a first start after an upgrade from a version before it (or an empty store):
    the readers of the mark — the knowledge count and link — would answer over zero marked base nodes and bind
    patterns to nothing, so the start waits for the pass. On any other store no start runs it — it reads every
    overlay node for nothing (~55 s on the stand, 2026-12-03); an operator runs it on request
    (`python -m graph_service.mark_base`). An unreadable counter is answered the safe way: the pass runs here.
    """
    held = await _base_marks_held(session)
    if held is not None and held > 0:
        return
    marked = await repo.migrate_base_entity_label()
    if marked:
        logger.info("Marked %d existing base-graph nodes :BaseEntity", marked)


def _label_fqn_index(label: str) -> tuple[str, str]:
    """The name of ``label``'s fqn index and the statement that creates it."""
    name = f"idx_fqn_{label.lower()}"
    return name, f"CREATE INDEX {name} IF NOT EXISTS FOR (n:{label}) ON (n.fqn)"


def _validate_label(label: str) -> str:
    """Return *label* if it is a bare identifier; raise otherwise."""
    if not _LABEL_PATTERN.match(label):
        raise ValueError(f"invalid Neo4j node label {label!r}")
    return label


def _marker_clause(label: str) -> str:
    """Cypher fragment appended to ``SET n:Entity`` for grouping-node markers.

    Returns e.g. ``":CodePackage"`` so ``SET n:Entity{marker_clause}`` becomes
    ``SET n:Entity:CodePackage`` for package-level labels, or ``""`` otherwise.
    """
    marker = marker_for(label)
    return f":{marker}" if marker else ""


#: Rows per Cypher statement of one bulk write (ADR-190). The async driver packs a statement's
#: parameters in pure Python on graph-service's only event loop — 86 ms for the 2 000 rows an
#: analysis batch holds, measured 2026-09-30 in the graph-service container — so a batch goes to
#: Neo4j as several statements of ONE transaction, and no single pack holds every other caller
#: for longer than ~20 ms. The transaction is the same size either way: what one batch may cost
#: Neo4j's memory pool is still decided by the sender (`send_in_batches`).
WRITE_STATEMENT_ROWS = 500


def _node_row_key(row: dict[str, Any]) -> object:
    return row["fqn"]


def _edge_row_key(row: dict[str, Any]) -> object:
    return (row["source_fqn"], row["target_fqn"])


def statement_slices(
    rows: Sequence[dict[str, Any]],
    *,
    key: Callable[[dict[str, Any]], object],
    size: int = WRITE_STATEMENT_ROWS,
) -> list[list[dict[str, Any]]]:
    """The rows in slices of at most `size`, never splitting the rows that share one `key`.

    Both write queries return `count(DISTINCT …)`, and that count is what reveals two rows
    carrying one address — they MERGE onto one node and the second SET overwrites the first. The
    count only sees a collision inside one statement, so rows with one address stay together and
    in their order: the later one still wins, and `written < requested` still says so. A group
    larger than `size` is one slice of its own.
    """
    groups: dict[object, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    slices: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for group in groups.values():
        if current and len(current) + len(group) > size:
            slices.append(current)
            current = []
        current.extend(group)
    if current:
        slices.append(current)
    return slices


def _timed_query(
    operation: str,
) -> Callable[[Callable[_P, Awaitable[_R]]], Callable[_P, Awaitable[_R]]]:
    """Observe ``neo4j_query_duration_seconds{operation=...}`` around a repo method.

    Wraps the whole method body — so the timing spans the full run **and**
    result consumption, i.e. the complete client-observed Neo4j latency (RED
    "Duration"), not just query submission. See the metric's docstring.
    """

    def decorator(fn: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
        @functools.wraps(fn)
        async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            with neo4j_query_duration_seconds.labels(operation=operation).time():
                return await fn(*args, **kwargs)

        return wrapper

    return decorator


@_timed_query("batch_create_absent")
async def create_absent_nodes(repo: Neo4jRepository, label: str, nodes: list[dict[str, Any]]) -> int:
    """Create the nodes no node stands for yet; leave every existing one as it is (create-only, KR-17).

    The write for a row kept only so an edge has an end — an overlay's stub: a MERGE that sets
    properties would write the stub's mark onto a real node an earlier recompute wrote. The answer
    counts the distinct nodes present after the write, created or found. Same transaction, slicing and
    fqn index as `Neo4jRepository.batch_upsert`; a function beside that class rather than a method of
    it, because the class stands past the size limits (`tests/size_ratchet_baseline.json`).
    """
    query = queries.BATCH_CREATE_ABSENT_NODES.format(label=label, marker_clause=_marker_clause(label))
    present = 0
    async with repo.write_transaction(label) as tx:
        for piece in statement_slices(nodes, key=_node_row_key):
            rows = await tx.query(query, nodes=piece)
            present += rows[0]["present"] if rows else 0
    return present


class GraphQuery(Protocol):
    """The read surface a Cypher-only domain function actually needs.

    Most of ``domain/`` does nothing but run Cypher and shape the rows.
    Annotating those functions with the concrete :class:`Neo4jRepository`
    over-constrains them: a caller — a test, or a future caching//read-replica
    wrapper — that can answer ``query`` is a perfectly valid argument, but the
    type says otherwise, and the only way out is a mock typed ``Any`` (which
    also silences real mistakes). Same narrow-Protocol idiom the agent-gateway
    watchdog and the prompt persister use for their one-RPC clients.
    """

    # Declared as returning an Awaitable rather than as ``async def``: the
    # concrete implementation is wrapped by ``@_timed_query``, whose ParamSpec
    # signature narrows to Awaitable — an ``async def`` here would demand a
    # literal coroutine and the real repository would not satisfy its own
    # protocol.  Plain ``async def`` implementations still match.
    def query(
        self, cypher: str, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> Awaitable[list[dict[str, Any]]]: ...


#: The indexes of the knowledge review's own nodes — requests, probes, calibrations, comparisons and the journal —
#: each for the question named above it. `Neo4jRepository._ensure_indexes` creates them with the rest.
_KNOWLEDGE_REVIEW_INDEXES: tuple[str, ...] = (
    # A knowledge-review request is MERGEd by its key, and raising one obsoletes the pending
    # request of an older state of the same entry and line (ADR-195, KC-2.3): looked up by
    # entry, once per raised row of every hourly sweep.
    "CREATE INDEX idx_claim_review_request_entry IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.entry_fqn)",
    # The review queue (ADR-195, KC-2.4) asks for a project's due requests — pending, or
    # leased with the lease run out — at every lease.
    "CREATE INDEX idx_claim_review_request_status IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.status)",
    # …and the dispatch asks which projects hold any, across projects, every few minutes. A
    # composite index leading with the project serves no question without one; answered and
    # closed requests stay as the record, so without this the question reads all of them.
    "CREATE INDEX idx_claim_review_request_queue IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.status)",
    # The review's health read (panel 07, and /metrics once a minute) counts windows of time: what was raised,
    # set aside and answered in the last week, what was taken today, a project's newest answered holdouts, the
    # journal's week. Requests and deltas are never deleted, so a window found by status or project and cut by a
    # filter reads the installation's whole history; each window is sought by its own time (KR-40).
    "CREATE INDEX idx_claim_review_request_raised IF NOT EXISTS FOR (n:ClaimReviewRequest) ON (n.raised_at)",
    # The sweep counts a project's entries longer than one review reads (KR-49) on every pass: by the length the
    # writers store, the long ones alone are read; a filter over the project's entries would read every entry.
    "CREATE INDEX idx_knowledge_entry_content_chars IF NOT EXISTS "
    "FOR (n:KnowledgeEntry) ON (n.project_id, n.content_chars)",
    "CREATE INDEX idx_claim_review_request_obsoleted IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.obsoleted_at)",
    "CREATE INDEX idx_claim_review_request_answered IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.answered_at)",
    "CREATE INDEX idx_claim_review_request_taken IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.taken_at)",
    "CREATE INDEX idx_claim_review_probe_taken IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.project_id, n.taken_at)",
    "CREATE INDEX idx_claim_review_request_holdouts IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.carry, n.answered_at)",
    "CREATE INDEX idx_claim_delta_applied IF NOT EXISTS FOR (n:ClaimDelta) ON (n.applied_at)",
    # What became of a project's answers: the applier's queue and the health read find the open ones — not judged
    # yet ("", which the writer of every answer leaves), held, mismatched — by their state, and the health read the
    # ones applied inside its week by the time of the application. Found by status, both read every answer (KR-45).
    "CREATE INDEX idx_claim_review_request_application IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.application)",
    "CREATE INDEX idx_claim_review_request_applied IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.application, n.application_at)",
    # The panel reads every project's second opinions of the last week (KC-2.6, R-KR-19) in one
    # statement across projects, by when each was recorded — on every System Health refresh.
    "CREATE INDEX idx_claim_review_comparison_at IF NOT EXISTS "
    "FOR (n:ClaimReviewComparison) ON (n.at)",
    # The probes of a calibration (R-KR-20) are leased and recorded by the queue's own statements
    # over their label — the same two questions as the requests above — and a calibration is
    # scored by reading its probes back, which is a lookup by calibration.
    "CREATE INDEX idx_claim_review_probe_status IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.project_id, n.status)",
    "CREATE INDEX idx_claim_review_probe_queue IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.status)",
    "CREATE INDEX idx_claim_review_probe_calibration IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.calibration_fqn)",
    "CREATE INDEX idx_knowledge_review_calibration_project IF NOT EXISTS "
    "FOR (n:KnowledgeReviewCalibration) ON (n.project_id)",
    # The journal of what verdicts did to positions (ADR-195 §6, KC-2.7) is read newest first
    # per project, per line beside a branch's review (R-KR-44) and per entry for a position's
    # history — a page at a time from the UI.
    "CREATE INDEX idx_claim_delta_project_at IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.project_id, n.applied_at)",
    "CREATE INDEX idx_claim_delta_line IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.line_fqn)",
    "CREATE INDEX idx_claim_delta_entry IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.entry_fqn)",
    "CREATE INDEX idx_claim_delta_claim IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.claim_fqn)",
)


#: Every index the start ensures (`Neo4jRepository._ensure_indexes`), each under the question it serves.
#: A label's own fqn index is NOT listed: the write path ensures it (`Neo4jRepository._ensure_label_index`),
#: so a label invented later is indexed without anyone editing a list.
_BOOTSTRAP_INDEXES: tuple[str, ...] = (
    # Every node carries the universal :Entity label; its fqn index serves the cross-label lookups
    # (edge creation, traversals) that no label's own index can.
    "CREATE INDEX idx_fqn_entity IF NOT EXISTS FOR (n:Entity) ON (n.fqn)",
    # project_id index — critical for tree/stats/domain queries
    # that filter by project_id without a specific label
    "CREATE INDEX idx_project_id_entity IF NOT EXISTS "
    "FOR (n:Entity) ON (n.project_id)",
    # (project_id, fqn) on :Entity — a layer's nodes, and the sources of its edges, are read back a
    # page at a time in fqn order (ADR-220): equality on the project, a range on fqn, the order taken
    # from the index. Neither index above serves it: one leaves every page sorting the whole project,
    # the other walks the fqns of every project.
    "CREATE INDEX idx_entity_project_fqn IF NOT EXISTS "
    "FOR (n:Entity) ON (n.project_id, n.fqn)",
    # (project_id, path) on :File — resolving a file path to its node is
    # the hottest read in the product: every PostToolUse(Read) hook and
    # every check_conventions_before_editing call does it. The lookup is by
    # PATH, not by FQN (callers spell the path differently: repo-prefixed,
    # repo-blind, absolute), so the fqn index above cannot serve it and the
    # query would otherwise scan every :File node in the database.
    "CREATE INDEX idx_file_project_path IF NOT EXISTS "
    "FOR (n:File) ON (n.project_id, n.path)",
    # Body-hash lookup for the knowledge import path: a knowledge FQN is a
    # random UUID, so an entry re-created in the source project can only be
    # recognised as a duplicate by its body hash (the "twin" probe in
    # _IMPORT_NODE_CYPHER).  Conventions need no such index — their FQN is
    # derived from the name, which is itself part of the hash, so an
    # identical body always collides at the target FQN.
    "CREATE INDEX idx_content_hash_knowledgeentry IF NOT EXISTS "
    "FOR (n:KnowledgeEntry) ON (n.project_id, n.content_hash)",
    # A revision of an entry (ADR-233, BR-D4) is reached from the entry by REVISION_OF, and from a vector
    # hit or a bundle by the entry's address, which no fqn index serves (the revision's fqn is `<entry>@<n>`).
    "CREATE INDEX idx_knowledge_revision_entry IF NOT EXISTS "
    "FOR (n:KnowledgeRevision) ON (n.entry_fqn)",
    # The review calibration draws one project's acquitted pairs per set (KC-2.21): read by
    # project, which no fqn index serves.
    "CREATE INDEX idx_knowledge_review_acquittal_project IF NOT EXISTS "
    "FOR (n:KnowledgeReviewAcquittal) ON (n.project_id)",
    # A name in a knowledge claim's text is resolved to the symbol it names on a line (ADR-195):
    # by `name` within the line's layers, which no fqn index serves. Without these the read is
    # every node of the project and its overlays, filtered — once per reviewed claim.
    # A branch is asked for by its name too, and for the same reason: a reader names the line it stands
    # on, and with no repository named no fqn can be built (it carries the repository). `branches:visible`
    # read every branch of every project to find one — 13 170 of 26 445 store accesses a call on the
    # stand, for a project holding 86 of those 13 169 branches (2026-10-29, KR-26). It is a shape of one
    # lookup, not a list of the labels the product writes: those index themselves on the write path.
    *(
        f"CREATE INDEX idx_{label.lower()}_project_name IF NOT EXISTS "
        f"FOR (n:{label}) ON (n.project_id, n.name)"
        for label in ("Function", "Class", "Branch")
    ),
    # The knowledge review's requests, probes and journal, each index under the question it serves.
    *_KNOWLEDGE_REVIEW_INDEXES,
    # "Not an issue" marks (ADR-162) are written by review-service through `Query`,
    # which — unlike `batch_upsert` — ensures no index, and they are joined by line
    # on every review-state read and on every model finding a feed query reads.
    # Without the index each join is a label scan over every mark of every project.
    "CREATE INDEX idx_review_dismissal_line IF NOT EXISTS "
    "FOR (n:ReviewDismissal) ON (n.line_scope)",
    # Edge history (AM-9.2, ADR-064) is a RELATIONSHIP index, the only one here.
    # "State as of a date" filters `VERSIONED_EDGE` by its interval, and history is the one
    # structure in this graph that only ever grows: every analysis that changes an edge
    # leaves another version behind, so a scan that is instant on an empty history degrades
    # steadily and invisibly. The reconciler reads the open set on EVERY run, which makes
    # this the hot path of the write side as well as the read side.
    "CREATE INDEX idx_versioned_edge_interval IF NOT EXISTS "
    "FOR ()-[r:VERSIONED_EDGE]-() ON (r.valid_from)",
    # A TEXT index — the only one here — because knowledge rebinding matches
    # `n.fqn =~ pair.regex`, and a regex predicate can use NO index at all: not one of the
    # RANGE indexes above, which serve `=`, ranges and STARTS WITH but never CONTAINS.
    # That is why the rebind was 26 minutes of pure NodeByLabelScan, and why adding a
    # text index to the regex itself changes nothing — the predicate, not the index, is
    # the problem. The fix pairs every pattern with its REQUIRED literal (the substring
    # that must occur in anything the pattern can match) and lets that literal seek here
    # first, leaving the regex to confirm the survivors. Measured on 55 610 entities,
    # three samples of 120 patterns with the order alternated so the cache warmed the
    # losing side: 247 ms -> 4.9 ms per pattern, match counts identical pair-for-pair,
    # plan confirmed as NodeIndexContainsScan. Over the 6 395 pattern occurrences of a
    # full rebind that is 26.3 min -> 31 s.
    "CREATE TEXT INDEX idx_fqn_text_entity IF NOT EXISTS "
    "FOR (n:Entity) ON (n.fqn)",
    # The same TEXT index over the BASE graphs only — what the knowledge pattern count and
    # link read (`knowledge.counting.TEXT_INDEX_HINT`). The one above also holds every branch overlay
    # copy, and those came to dominate it: measured 2026-09-29 on the stand, 2.95 of 3.51
    # million entities were overlays, `CONTAINS 'mcp'` walked 217 157 index entries to find
    # 3 487 base ones, and a knowledge rebind covered 184 of 1 949 entries in its budget.
    # A count scoped to a base project_id never had an overlay in its answer, only in its cost.
    f"CREATE TEXT INDEX idx_fqn_text_base IF NOT EXISTS "
    f"FOR (n:{BASE_ENTITY_MARKER}) ON (n.fqn)",
)


class Neo4jRepository:
    """Repository for Neo4j knowledge graph operations.

    Provides CRUD operations on nodes and edges,
    batch operations, and graph traversal queries.
    Uses the async Neo4j driver.
    """

    def __init__(self, driver: AsyncDriver | None = None) -> None:
        self._driver = driver
        # Labels whose fqn index this process has already ensured. Purely a
        # round-trip cache: ``CREATE INDEX IF NOT EXISTS`` is idempotent and
        # safe to race with another replica.
        self._indexed_labels: set[str] = set()
        # The index names the store held when `_ensure_indexes` read its schema; empty before that
        # read and when the store would not answer it.
        self._indexes_at_start: frozenset[str] = frozenset()
        # Every write session reports to it (`_get_session`), and the summary RPCs read from it.
        self.read_cache = ProjectReadCache()

    async def connect(self) -> None:
        """Establish a connection to Neo4j and ensure indexes exist."""
        if self._driver is None:
            self._driver = AsyncGraphDatabase.driver(
                settings.neo4j_uri,
                auth=(settings.neo4j_user, settings.neo4j_password),
                max_connection_pool_size=settings.neo4j_max_connection_pool_size,
                connection_timeout=settings.neo4j_connection_timeout,
                # Every `CREATE INDEX IF NOT EXISTS` that finds its index already there
                # makes the server return an INFORMATION notification, which the driver
                # logs at INFO — a ~700-character record per index, on every start, all of
                # them saying nothing happened. The one line that matters here is the
                # warning naming an index that is NOT online, and it would sit in the
                # middle of that. Filtering at the DRIVER rather than at a service's
                # logging config keeps it filtered for every entrypoint, including the
                # scripts and tests that never call `basicConfig`. WARNING-severity
                # notifications — deprecated syntax, cartesian products, a query no index
                # can serve — still arrive; those are worth reading.
                notifications_min_severity="WARNING",
                # …and of the WARNINGs, not the UNRECOGNIZED ones. Neo4j raises
                # `UnknownLabelWarning` / `UnknownPropertyKeyWarning` for every statement that
                # names a label or property the store has not seen yet — which for this graph
                # is ordinary, not a defect: a project analysed before a layer existed has no
                # `:Measure` nodes, and a MATCH that finds none is the correct answer.
                # Measured on production: ~3 000 such records a day in graph-service's log, and
                # the WARNINGs worth reading — a deprecated clause, a cartesian product, a
                # query no index can serve — sit among them.
                #
                # `notifications_disabled_classifications` is the neo4j 6.x spelling; the 5.x
                # `…_categories` is deprecated. Verified by CONSTRUCTING a driver with each,
                # with a nonsense keyword as the control that the constructor validates at all
                # (neo4j 6.1.0, 2026-09-18) — the deprecation is not visible from the name.
                notifications_disabled_classifications=[
                    NotificationDisabledClassification.UNRECOGNIZED,
                ],
            )
        # Verify connectivity
        await self._driver.verify_connectivity()
        logger.info("Connected to Neo4j: %s", settings.neo4j_uri)

        # Ensure indexes for fast MERGE/MATCH lookups
        await self._ensure_indexes()

    async def _ensure_indexes(self) -> None:
        """Create the indexes of `_BOOTSTRAP_INDEXES` the store does not hold.

        The schema is read once, and only a statement whose index name is absent from the answer is
        issued; when the store will not answer, every statement is. An index that is there and not
        ONLINE is not created again — the report names it.

        What this does NOT do: ensure a label's own fqn index (the write path does,
        :meth:`_ensure_label_index`), or notice an index dropped after it ran — that one is back at
        the next start.
        """
        async with self._get_session() as session:
            unread = "Could not read the Neo4j index schema — every index statement is issued"
            at_start = await _index_states(session, unread)
            absent = _absent(_BOOTSTRAP_INDEXES, at_start)
            ensured = len(_BOOTSTRAP_INDEXES) - len(absent)
            for stmt in absent:
                ensured += await _ensure_one_index(session, stmt)

            # Migrate existing nodes: add Entity label if missing
            try:
                result = await session.run(
                    "MATCH (n) WHERE NOT n:Entity SET n:Entity RETURN count(n) AS migrated"
                )
                record = await result.single()
                migrated = record["migrated"] if record else 0
                if migrated:
                    logger.info("Migrated %d existing nodes to Entity label", migrated)
            except Exception:
                logger.warning("Entity label migration skipped (non-critical)")

            # After the :Entity migration: a node it just labelled may be a base node too. Here only on a store
            # where nothing carries the mark yet (KR-63); on any other store an operator runs it on request.
            await _base_pass_before_serving(self, session)

            # Report by FACT, not by attempt: a statement that returned says nothing about an index
            # still POPULATING. The answer read above is that fact unless something was issued since.
            held = at_start
            if absent:
                held = await _index_states(session, "Could not verify Neo4j index state")
            _report_index_state(_BOOTSTRAP_INDEXES, held)

        self._indexes_at_start = frozenset(held or at_start or ())
        listed = len(_BOOTSTRAP_INDEXES)
        logger.info("Neo4j indexes ensured (%d/%d); index statements issued: %d", ensured, listed, len(absent))

    async def migrate_base_entity_label(self) -> int:
        """`mark_base.mark_base_entity_label` for `connect()`: a failure is logged with its cause and answers 0.

        The start goes on without the mark rather than not at all. The operator command
        (`python -m graph_service.mark_base`) calls the pass itself, where a failure is the answer.
        """
        try:
            return await mark_base.mark_base_entity_label(self)
        except Exception:
            # Without the mark the knowledge count reads fewer nodes than exist and says so only
            # through its own answers — so say it here, with the cause.
            logger.exception(
                "BaseEntity migration failed — knowledge pattern counts will miss base nodes "
                "written before the label existed until it succeeds",
            )
            return 0

    async def _ensure_label_index(self, label: str) -> None:
        """Ensure ``:{label}(fqn)`` is indexed before writing that label.

        Called by every write entry point, so a label reaches Neo4j indexed on
        its very first node — no registry to keep in sync, no way for a new
        plugin's label to regress into a full label scan (the incident this
        replaces: knowledge/decision/25e2c4cb3dbe461fac4343a2bac8b5be).

        A label whose index the start's schema read already held issues no
        statement. Otherwise the DDL is idempotent, issued once per label per
        process (memoised) and non-blocking: Neo4j populates a new index in the
        background, so the batch that triggered it may still scan while later
        batches seek. A failure is deliberately non-fatal — an operator whose
        Neo4j user lacks schema privileges gets slow writes, not lost data.

        What this does NOT do: notice an index dropped after the start read the
        schema — the label is written unindexed until the next start.
        """
        _validate_label(label)
        if label in self._indexed_labels:
            return
        name, stmt = _label_fqn_index(label)
        if name not in self._indexes_at_start:
            try:
                async with self._get_session() as session:
                    # Safe ``cast``: ``_validate_label`` has just proven the label
                    # is a bare identifier, and the rest of the statement is a
                    # literal. The driver demands ``LiteralString`` to refuse
                    # user-input concatenation, which this is not.
                    await session.run(cast("LiteralString", stmt))
            except Exception:
                logger.warning(
                    "Could not ensure the fqn index for :%s — writes of this label "
                    "will fall back to a label scan", label, exc_info=True,
                )
        # Cached even on failure: a per-batch retry of a DDL the server keeps
        # refusing would just add a round-trip to every write.
        self._indexed_labels.add(label)

    async def close(self) -> None:
        """Close the Neo4j connection."""
        if self._driver:
            await self._driver.close()
            self._driver = None
            logger.info("Neo4j connection closed")

    def _get_session(self) -> ObservedSession:
        """Get an async session. Writes allowed, and each one the store confirms reaches ``read_cache``."""
        return ObservedSession(self._driver_session(read_only=False), self.read_cache)

    @asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[GraphTransaction]:
        """One explicit transaction: every statement inside it commits together, or none does.

        **What it does NOT do: it is not a retry.** A transaction that fails is rolled back and
        the exception reaches the caller. Replaying a whole reconciliation is a decision for
        whoever owns the budget, not a courtesy this primitive can make on their behalf.

        ``labels`` are the node labels the block will write, and they are ensured INDEXED
        before the transaction opens — two reasons, and the second is not optional:

        * ``:Branch(fqn)`` must be indexed on its very first node (ADR-060 §1); a write path
          that skipped it regressed a whole label into a full scan once already, and the fix
          was to put the guarantee in the write path rather than in a list somebody maintains.
        * Neo4j refuses to mix schema and data operations in ONE transaction, so an index
          created lazily by the first ``MERGE`` inside the block would fail the whole block.

        A caller that opens this with no labels is declaring it writes no new labelled node —
        edges between nodes that already exist, or a read.
        """
        for label in labels:
            await self._ensure_label_index(label)
        async with self._get_session() as session:
            tx = await session.begin_transaction()
            try:
                yield _Neo4jTransaction(tx)
            except BaseException:
                # Explicit, although the driver also rolls back on an unclosed transaction:
                # the rollback is the property this primitive exists for, and a reader who
                # cannot see it here will look for it in the caller and not find it either.
                # `close`, not `rollback`: it rolls back an open transaction and leaves alone one a
                # cancelled statement has already closed, where `rollback` raises "Transaction closed"
                # and that replaces the cancellation the caller is waiting to see (KR-29).
                await tx.close()
                raise
            await tx.commit()

    def _driver_session(self, *, read_only: bool) -> AsyncSession:
        """A session whose access mode the driver reports to the server.

        In READ mode the server itself rejects writes; see ``query_readonly``.
        """
        if self._driver is None:
            raise RuntimeError("Neo4j driver not initialized. Call connect() first.")
        return self._driver.session(
            database=settings.neo4j_database,
            default_access_mode=READ_ACCESS if read_only else WRITE_ACCESS,
        )

    async def ping(self) -> None:
        """Run the connectivity query; raise with what Neo4j answered when it does not answer.

        The one check of "does Neo4j answer": readiness asks it through `check_connectivity`,
        the datastore probe on /metrics (`ai_council_shared.datastore_probe`) directly, so the
        cause reaches its log. The query starts a transaction, which is what a Neo4j in
        "critical error, needs to be restarted" refuses (2026-10-06).
        """
        async with self._get_session() as session:
            result = await session.run(queries.CHECK_CONNECTIVITY)
            if await result.single() is None:
                raise RuntimeError("Neo4j answered the connectivity query with no row")

    async def check_connectivity(self) -> bool:
        """Check Neo4j availability."""
        try:
            await self.ping()
        except Exception:
            logger.exception("Failed to check Neo4j connectivity")
            return False
        return True

    @_timed_query("upsert_node")
    async def upsert_node(
        self,
        label: str,
        fqn: str,
        properties: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Create or update a node by FQN.

        Args:
            label: Node label (Module, Class, Function, etc.)
            fqn: Fully Qualified Name — unique identifier
            properties: Node properties

        Returns:
            Dictionary of created/updated node properties
        """
        await self._ensure_label_index(label)
        query = cast("LiteralString", queries.UPSERT_NODE.format(
            label=label, marker_clause=_marker_clause(label),
        ))
        async with self._get_session() as session:
            result = await session.run(
                query,
                fqn=fqn,
                properties=properties,
            )
            record = await result.single()
            if record:
                return dict(record["n"])
            return None

    @_timed_query("create_node_if_absent")
    async def create_node_if_absent(
        self,
        label: str,
        fqn: str,
        properties: dict[str, Any],
    ) -> bool:
        """Create a node by FQN, and never touch one that already holds it (ADR-141).

        What it does NOT do, first: it is not a lock. The store carries no uniqueness constraint,
        so two of these committed at the same instant can both find the FQN free. It narrows the
        window of `upsert_node`'s silent overwrite to that instant; it does not close it.

        The counterpart of `upsert_node` for an identity derived from what a person typed: there a
        MERGE onto an FQN somebody else already holds REPLACES their node, and conventions lost
        eight rules in one production project that way. Returns False, having written nothing,
        when a node of any label holds the FQN.
        """
        await self._ensure_label_index(label)
        query = cast("LiteralString", queries.CREATE_NODE_IF_ABSENT.format(
            label=label, marker_clause=_marker_clause(label),
        ))
        async with self._get_session() as session:
            result = await session.run(query, fqn=fqn, properties=properties)
            return await result.single() is not None

    @_timed_query("create_edge")
    async def create_edge(
        self,
        source_fqn: str,
        target_fqn: str,
        rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Create an edge between two nodes.

        Args:
            source_fqn: FQN of the source node
            target_fqn: FQN of the target node
            rel_type: Relationship type (DEPENDS_ON, IMPORTS, CALLS, etc.)
            properties: Edge properties

        Returns:
            Dictionary of created edge properties
        """
        query = cast("LiteralString", queries.CREATE_EDGE.format(rel_type=rel_type))
        async with self._get_session() as session:
            result = await session.run(
                query,
                source_fqn=source_fqn,
                target_fqn=target_fqn,
                properties=properties or {},
            )
            record = await result.single()
            if record:
                return dict(record["r"])
            return None

    @_timed_query("batch_upsert")
    async def batch_upsert(
        self,
        label: str,
        nodes: list[dict[str, Any]],
    ) -> int:
        """Batch create/update nodes, in one transaction of short statements (ADR-190).

        Args:
            label: Node label
            nodes: List of dicts with fqn and properties keys

        Returns:
            Number of distinct nodes written
        """
        query = queries.BATCH_UPSERT_NODES.format(label=label, marker_clause=_marker_clause(label))
        written = 0
        async with self.write_transaction(label) as tx:
            for piece in statement_slices(nodes, key=_node_row_key):
                rows = await tx.query(query, nodes=piece)
                written += rows[0]["upserted"] if rows else 0
        return written

    @_timed_query("batch_update_existing")
    async def batch_update_existing(
        self,
        label: str,
        nodes: list[dict[str, Any]],
    ) -> int:
        """Set properties on the nodes that already exist; create none (a stamp, ADR-190).

        The write for a row that only annotates a node another writer projects. A row whose
        node is absent is skipped and not counted, so the answer is the number of distinct nodes
        found and stamped — fewer than the rows tells the caller what it stamped is not there.
        Same transaction and slicing as `batch_upsert`, and the label's fqn index is ensured the
        same way, so the MATCH seeks rather than scans.
        """
        query = queries.BATCH_UPDATE_EXISTING_NODES.format(label=label)
        written = 0
        async with self.write_transaction(label) as tx:
            for piece in statement_slices(nodes, key=_node_row_key):
                rows = await tx.query(query, nodes=piece)
                written += rows[0]["updated"] if rows else 0
        return written

    @_timed_query("batch_create_edges")
    async def batch_create_edges(
        self,
        rel_type: str,
        edges: list[dict[str, Any]],
    ) -> int:
        """Batch create/update edges of the same type.

        Args:
            rel_type: Relationship type (DEPENDS_ON, IMPORTS, etc.)
            edges: List of dicts with source_fqn, target_fqn, properties keys

        Returns:
            Number of distinct edges written
        """
        query = queries.BATCH_CREATE_EDGES.format(rel_type=rel_type)
        written = 0
        # No label to index: an edge joins nodes that already exist.
        async with self.write_transaction() as tx:
            for piece in statement_slices(edges, key=_edge_row_key):
                rows = await tx.query(query, edges=piece)
                written += rows[0]["created"] if rows else 0
        return written

    @_timed_query("query_readonly")
    async def query_readonly(
        self, cypher: str, params: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Execute Cypher in a READ transaction, where NEO4J refuses any write.

        This is the enforcement behind the generic ``Query`` RPC's read path
        (audit AF-241). It deliberately does not inspect the query: recognising
        destructive clauses by name means maintaining a list of them, and the
        list is wrong the day Cypher grows a clause. The server instead declares
        what the query is allowed to do and lets the database judge.

        Measured against Neo4j 5.26.29 rather than assumed: a write in this mode
        comes back as ``Neo.ClientError.Statement.AccessMode`` — "Writing in read
        access mode not allowed" — and nothing is written on the way to the
        refusal.

        ``params`` is a dict rather than ``**kwargs`` so that a Cypher parameter
        may be called anything at all, this method's own arguments included.
        """
        async with self._driver_session(read_only=True) as session:
            result = await session.run(cast("LiteralString", cypher), with_reading_posture(params))
            return await result.data()

    @_timed_query("query")
    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher parameter types are dynamic by protocol
        """Execute an arbitrary Cypher query, with writes allowed.

        Args:
            cypher: Cypher query string
            **params: Query parameters

        Returns:
            List of records as dictionaries
        """
        async with self._get_session() as session:
            # ``cypher`` is operator-supplied; the caller is responsible
            # for not concatenating user input into the query string.
            # The driver enforces ``LiteralString`` to push the call site
            # to make this guarantee explicit.
            result = await session.run(cast("LiteralString", cypher), with_reading_posture(params))
            records = await result.data()
            return records

    async def explain(self, cypher: str, params: dict[str, Any]) -> dict[str, Any]:
        """The PLANNER's account of a query: what it will touch, not what it says.

        The generic ``Query`` guard used to read labels out of the query TEXT, which
        cannot see two things (audit AF-240): a pattern that names no label at all
        (``MATCH (n {fqn: $fqn})`` reaches a governed node without spelling one), and a
        label the planner resolves from a ``WHERE`` clause rather than the pattern.
        Measured on this database: ``MATCH (n {project_id: $pid}) WHERE n:CodePackage``
        plans as ``NodeByLabelScan n:CodePackage`` — the plan knows what the string does
        not.

        Returns the plan tree as the driver reports it. ``EXPLAIN`` never executes the
        query, so this costs a round-trip and nothing else.
        """
        async with self._get_session() as session:
            result = await session.run(
                cast("LiteralString", f"EXPLAIN {cypher}"), with_reading_posture(params),
            )
            summary = await result.consume()
        return summary.plan or {}

    async def purge_orphaned_nodes(
        self,
        project_id: str,
        existing_file_paths: list[str],
        existing_dir_paths: list[str] | None = None,
    ) -> PurgeOrphansStats:
        """Delete nodes whose ``file_path``/``path`` property is not in the
        authoritative list, plus orphaned Directory/Package/ArchGroup nodes.

        Delegates to the domain-level purge orchestration in
        :mod:`graph_service.domain.purge`. Kept as a thin pass-through so
        the gRPC servicer has a single entry point on the repository.
        """
        # Local import avoids a circular module graph: the domain module
        # imports ``Neo4jRepository`` via type hints indirectly.
        from graph_service.domain.purge import PurgeOrphansStats, purge_orphaned_nodes

        stats = await purge_orphaned_nodes(
            self, project_id, existing_file_paths, existing_dir_paths,
        )
        # Ensure the caller gets back the concrete dataclass even though
        # the domain function's ``repo`` type is Any.
        assert isinstance(stats, PurgeOrphansStats)
        return stats

    @_timed_query("delete_project_data")
    async def delete_project_data(
        self, project_id: str, batch_size: int = 0,
    ) -> int:
        """Tear down ONE overlay scope, batch by batch through the index; returns nodes removed.

        A project's base id is refused (``ValueError``): a project's own data goes through the
        purge workflow's bounded batches (``PurgeProjectDataBatch``, ADR-180), because one call
        cannot finish a large project inside any deadline — 45 000 of 123 204 nodes on
        2026-09-28, then the 120 s transport deadline, and a teardown reported as done.
        """
        total = await project_purge.delete_overlay_scope(self, project_id, batch_size)
        logger.info(
            "Finished deleting overlay scope: project=%s, total_deleted=%d", project_id, total,
        )
        return total
